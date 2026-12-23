"""Measuring how each compression does on the user's own run and drive (``zip_benchmark``).

A sample of the run, files evenly spaced through it so that early and late shots and each kind of file count as they do
in the run, is read into memory and shuffled (``mixed``), so that a choice that stops early still measured every kind. Each choice then packs it, on as many cores as a real pack uses, into one zip on the
drive the zips would go to, and reads it back on one core, as loading a run does. Times are the wall clock's,
with the zip sent to the disk (``fsync``) and read past the OS's file cache (``diskio``), which would otherwise make every
drive as quick as memory. A slow choice stops after ``PACK_SECONDS``, with fewer files.

The run is only read. The drive gets one folder, ``.helab-bench-<id>``, with one zip at a time, never larger than the
sample; it is deleted at the end, and by ``clean`` after a helper that was killed.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
import io
import os
import re
import shutil
import time
from typing import Any, Mapping, Sequence
import zlib

from helab.archive import diskio, methods, zip_write
from helab.archive.methods import Compression
from helab.archive.presets import Measured
from helab.archive.zip_read import ZipArchive
from helab.archive.zip_write import Entry
from helab.io_ops import archives, packing, transfer
from helab.io_ops.events import ZipBenchmarkSampleEvent
from helab.io_ops.infra import Emit, Heartbeat, _guard, _trace, emit
from helab.io_ops.transfer import BLOCK, Found, TransferError
from helab.utils.number_format import byte_size

PACK_SECONDS, READ_SECONDS = 8.0, 4.0
# The most of one file in the sample: a run may hold a file larger than the sample.
ONE_FILE = 16 * 1024 * 1024
MARK, ZIP = ".helab-bench", "sample.zip"
_ID = re.compile(r"[0-9a-f]{32}")


def scratch_path(place: str, task: str) -> str:
    if not _ID.fullmatch(task):
        raise ValueError(f"Not a measurement's id: {task!r}")
    return os.path.join(place, f".helab-bench-{task}")


def clean(place: str, task: str) -> bool:
    """Delete this measurement's own folder: only the two files HeLab makes there, never anything else. Whether it
    is gone, which nobody can say while its drive isn't connected."""
    folder = scratch_path(place, task)
    _guard(folder)
    if not os.path.isdir(place):
        return False
    if not os.path.isfile(os.path.join(folder, MARK)) or os.path.islink(folder):
        try:
            os.rmdir(folder)  # (Killed before its mark: empty.)
        except OSError:
            pass
        return not os.path.lexists(folder)
    for name in (ZIP, MARK):
        try:
            os.remove(os.path.join(folder, name))
        except FileNotFoundError:
            pass
        except OSError:  # (Held open, as by a virus scanner on Windows. The mark stays for the next try.)
            return False
    try:
        os.rmdir(folder)
    except OSError:
        return False
    return True


def sample_of(files: Sequence[Found], limit: int) -> list[Found]:
    """Files evenly spaced through the run (which lists each kind in shot order), about ``limit`` bytes of them."""
    whole = [file for file in files if file.size]
    total = sum(min(file.size, ONE_FILE) for file in whole)
    if total <= limit:
        return whole
    count = max(1, int(len(whole) * limit / total))
    picked = [whole[int((index + 0.5) * len(whole) / count)] for index in range(count)]
    found: list[Found] = []
    left = limit
    for file in picked:  # (Files of uneven size: never more than asked for, but always one.)
        if min(file.size, ONE_FILE) <= left or not found:
            found.append(file)
            left -= min(file.size, ONE_FILE)
    return found


def mixed(count: int) -> list[int]:
    """The order to pack ``count`` files in: any first part of it is spread evenly over the whole (steps of the golden
    ratio)."""
    return sorted(range(count), key=lambda index: (index + 1) * 0.6180339887498949 % 1)


def _read_sample(source: str, files: Sequence[Found], beat: Heartbeat) -> tuple[list[tuple[Found, bytes]], float]:
    """The sample's bytes, and the seconds the source's drive took."""
    sample: list[tuple[Found, bytes]] = []
    seconds = 0.0
    for file in files:
        beat(0)
        path = transfer._join(source, file.name)
        _guard(path)
        start = time.perf_counter()
        with diskio.DiskFile(path) as stream:
            blocks, left = [], ONE_FILE
            while left and (block := stream.read(min(BLOCK, left))):
                blocks.append(block)
                left -= len(block)
        seconds += time.perf_counter() - start
        data = b"".join(blocks)
        _trace("read", path, "zip benchmark: sample", bytes=len(data))
        sample.append((file, data))
    return sample, seconds


def _packed(data: bytes, choice: Compression) -> tuple[int, bytes, int]:
    method, packed = methods.compress(data, choice)
    return method, packed, zlib.crc32(data)


def pack_sample(path: str, sample: Sequence[tuple[Found, bytes]], choice: Compression) -> tuple[int, int, int, float]:
    """Pack as a real pack does: compressed on its cores, written in order, sent to the disk. Files, their bytes, the
    zip's size and the seconds."""
    workers = packing.threads()
    entries: list[Entry] = []
    size = 0
    waiting: deque[tuple[Found, int, Future[tuple[int, bytes, int]]]] = deque()
    start = time.perf_counter()
    with open(path, "xb", buffering=BLOCK) as stream, ThreadPoolExecutor(workers) as pool:
        diskio.no_cache(stream.fileno())

        def write() -> None:
            nonlocal size
            file, length, future = waiting.popleft()
            method, packed, crc = future.result()
            entry = Entry(file.name, file.mtime_ns, method, crc, len(packed), length, stream.tell())
            stream.write(zip_write.header(entry) + packed)
            entries.append(entry)
            size += length
        for file, data in sample:
            if time.perf_counter() - start > PACK_SECONDS and entries:
                break
            while len(waiting) >= 2 * workers:
                write()
            waiting.append((file, len(data), pool.submit(_packed, data, choice)))
        while waiting:
            write()
        zip_write.finish(stream, entries)
        diskio.written(stream)
        end = stream.tell()
    return len(entries), size, end, max(time.perf_counter() - start, 1e-9)


def read_sample(path: str) -> tuple[int, float, bool]:
    """Read the zip's files in order, on one core, from its disk: their bytes, the seconds, and whether the disk
    itself was asked. Twice, the quicker one counting: the first may wait for a drive to wake."""
    best: tuple[int, float] = (0, 0.0)
    uncached = True
    for _ in range(2):
        with diskio.DiskFile(path) as disk:
            uncached = uncached and disk.uncached
            archive = ZipArchive(path, io.BufferedReader(disk, BLOCK))
            try:
                size, start = 0, time.perf_counter()
                for name in archive.files:
                    with archive.open(name) as member:
                        size += len(member.read())
                    if time.perf_counter() - start > READ_SECONDS:
                        break
                seconds = time.perf_counter() - start
            finally:
                archive.close()
        seconds = max(seconds, 1e-9)  # (A coarse clock can say 0.)
        if not best[1] or size / seconds > best[0] / best[1]:
            best = (size, seconds)
    return best[0], best[1], uncached


def _checked(source: str, place: str, sample_bytes: int, beat: Heartbeat) -> tuple[transfer.Listing, list[Found]]:
    """The run and its sample; raises what stops a measurement. Nothing is made yet."""
    if archives.find(source) is not None:
        raise TransferError(f"{source} is in a zip file already.")
    listing = transfer.list_run(source, beat, "zip benchmark: listing")
    if (busy := transfer.still_written(listing.files, time.time())) is not None:
        raise TransferError(f"{busy.name} is still being written. Try again once nothing writes to the folder.")
    chosen = sample_of(listing.files, sample_bytes)
    if not chosen:
        raise TransferError("The folder has no files to measure with.")
    _guard(place)
    if not os.path.isdir(place):
        raise TransferError(f"{place} isn't there. Choose a folder that exists.")
    if transfer._inside(place, source):
        raise TransferError("The test zips can't go inside the run's own folder.")
    needed = 2 * sum(min(file.size, ONE_FILE) for file in chosen)
    try:
        free = shutil.disk_usage(place).free
    except OSError:
        free = needed
    if free < needed:
        raise TransferError(f"Not enough space there: {byte_size(needed, 'disk')} needed for the test zips, "
                            f"{byte_size(free, 'disk')} free.")
    return listing, chosen


def measure(source: str, place: str, task: str, choices: Sequence[str], sample_bytes: int, send: Emit = emit) -> None:
    """Send the numbers, and at the end, failed or not, whether the test zips' folder is gone."""
    beat = Heartbeat(send, "zip benchmark")
    gone = True  # (Nothing made yet.)
    try:
        listing, chosen = _checked(source, place, sample_bytes, beat)
        sample, seconds = _read_sample(source, chosen, beat)
        gone = False
        try:
            _measure(listing, sample, seconds, scratch_path(place, task), choices, beat, send)
        finally:
            gone = clean(place, task)
    finally:
        send({"kind": "zip_benchmark_cleaned", "place": place, "id": task, "gone": gone})


def _measure(listing: transfer.Listing, sample: list[tuple[Found, bytes]], seconds: float, scratch: str,
             choices: Sequence[str], beat: Heartbeat, send: Emit) -> None:
    size = sum(len(data) for _, data in sample)
    told: ZipBenchmarkSampleEvent = {
        "kind": "zip_benchmark_sample", "files": len(sample), "bytes": size, "run_files": len(listing.files),
        "run_bytes": listing.bytes, "source_speed": size / seconds if seconds > 0 else 0.0,
        "cores": packing.threads()}
    send(told)
    sample = [sample[index] for index in mixed(len(sample))]  # (Read in the run's order, as a pack reads it.)
    path = os.path.join(scratch, ZIP)
    try:
        os.mkdir(scratch)
        with open(os.path.join(scratch, MARK), "x", encoding="ascii"):
            pass
        for text in choices:
            beat(0)  # (A pause for other folder work waits here, never inside a timed part.)
            choice = Compression.parse(text)
            if not methods.available(choice.method):
                continue
            send({"kind": "zip_benchmark_started", "compression": text})
            files, packed_from, packed, pack_seconds = pack_sample(path, sample, choice)
            read_bytes, read_seconds, from_disk = read_sample(path)
            os.remove(path)
            found = Measured(text, files, packed_from, packed, pack_seconds, read_bytes, read_seconds, from_disk)
            send({"kind": "zip_benchmark_result", "measured": dict(found.__dict__)})
    except OSError as exc:
        transfer._failed("The test zip couldn't be written or read there", exc)


def zip_benchmark(request: Mapping[str, Any], send: Emit = emit) -> None:
    """The ``zip_benchmark`` operation: ``action`` is run, or clean (after a run that was killed)."""
    place, task = str(request["place"]), str(request["id"])
    if request["action"] == "clean":
        send({"kind": "zip_benchmark_cleaned", "place": place, "id": task, "gone": clean(place, task)})
    elif request["action"] == "run":
        measure(str(request["path"]), place, task, [str(choice) for choice in request["choices"]],
                int(request["sample_bytes"]), send)
    else:
        raise ValueError(f"Unknown action: {request['action']}")


__all__ = ["clean", "measure", "mixed", "pack_sample", "read_sample", "sample_of", "scratch_path", "zip_benchmark"]

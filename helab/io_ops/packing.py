"""Packing a run folder into a zip, checked file by file (``archive_copy`` with a record of kind ``pack``;
``roadmaps/archives.md`` §2).

As a copy is (``transfer``): safe to stop at any moment, resumed or discarded by the user, the source only read,
nothing overwritten, and the zip has its name only once every file in it was read back from the disk and
matches the SHA-256 of what was read from the folder. What differs:

1. The zip is made as ``run.zip`` inside ``.run.zip.helab-moving``, this task's own marked folder, beside where it goes.
2. The main thread reads files in shot order, hashes them and hands them to threads that compress (the zip's
   order never depends on them); it writes each as it is ready and then notes it in the mark. A resumed pack cuts the
   zip after the last file noted that the folder still has unchanged, and goes on from there.
3. HeLab's index goes in last, just before the zip's own list, so opening the zip reads both at once.
4. The finished zip takes its name without ever replacing a file (``take_name``).
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
import errno
import hashlib
import io
import json
import os
import stat
import time
from typing import Any, BinaryIO
import zlib

from helab.archive import diskio, methods, records, zip_write
from helab.archive.manifest import MANIFEST_NAME, FileEntry, Manifest, ManifestError
from helab.archive.methods import Compression
from helab.archive.records import Record
from helab.archive.zip_read import MANIFEST_MAX, ArchiveError, ZipArchive
from helab.archive.zip_write import Entry
from helab.io_ops import transfer
from helab.io_ops.infra import Emit, Heartbeat, _guard
from helab.io_ops.transfer import BLOCK, Crash, Found, Listing, Progress, TransferError, kind_of

# A larger file is packed as it is read, on one core; smaller ones whole, several at once.
WHOLE = 64 * 1024 * 1024
# Read but not yet written, at most: memory stays flat whatever the run's size.
WAITING = 256 * 1024 * 1024
KINDS = ("raw", "txy", "helab_txy", "other")


def threads() -> int:
    """Half the computer's cores compress, so that acquisition or an analysis beside it still has some."""
    return max(1, (os.cpu_count() or 2) // 2)


def chosen(listing: Listing, kinds: list[str]) -> Listing:
    """The files of ``listing`` a pack takes."""
    if set(kinds) >= set(KINDS):
        return listing
    return Listing(tuple(file for file in listing.files if kind_of(file.name) in kinds), listing.folders,
                   listing.skipped, listing.mtime_ns)


def name_problem(listing: Listing) -> str:
    """A name in the folder that a zip can't give back as it is ("" if none), found before anything is packed: reading back
    would only blame the drive for it, at the end."""
    for name in (*(folder for folder, _ in listing.folders), *(file.name for file in listing.files)):
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            return f"{name!r} has a character no zip can hold. Rename it first."
        if "\\" in name:
            return f"{name} has a backslash in its name, which a zip's readers take for a folder. Rename it first."
    if any(folder == MANIFEST_NAME for folder, _ in listing.folders):
        return f"The folder has a subfolder named {MANIFEST_NAME}, the name of HeLab's index in a zip. Rename it first."
    return ""


def _without_old_index(source: str, listing: Listing) -> Listing:
    """Leave out the index of a zip this folder was unpacked from: the new zip gets its own."""
    old = next((file for file in listing.files if file.name == MANIFEST_NAME), None)
    if old is None:
        return listing
    if transfer.still_written((old,), now := time.time()) is not None:
        raise TransferError(transfer._writing(old, now, "Resume"))
    try:
        if old.size > MANIFEST_MAX:
            raise ManifestError("it is too large")
        Manifest.from_json(b"".join(transfer.source_blocks(source, old, "pack: old index")))
    except ManifestError as exc:
        raise TransferError(f"The folder has a file named {MANIFEST_NAME}, the name of HeLab's index in a zip, that "
                            f"isn't one ({exc}). Rename it, then Resume.") from exc
    return Listing(tuple(file for file in listing.files if file is not old), listing.folders, listing.skipped,
                   listing.mtime_ns)


class Journal:
    """The mark's lines: each file written, in the zip's order."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.done: list[tuple[FileEntry | None, Entry]] = []  # (None: a folder.)
        end = 0
        with open(path, "rb") as stream:
            for line in stream:
                try:
                    values, sha256 = json.loads(line)
                    entry = Entry(*values)
                    if not line.endswith(b"\n") or entry.offset != end:
                        break
                except (ValueError, TypeError):
                    break  # (Cut short by a crash: that file is packed again, and all after it.)
                end = entry.end
                self.done.append((None if sha256 is None else FileEntry(entry.name, entry.size, entry.mtime_ns, sha256),
                                  entry))

    def start(self, keep: int) -> int:
        """Keep the first ``keep`` files and write on after them; where the zip goes on."""
        del self.done[keep:]
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="ascii", newline="\n") as stream:
            for file, entry in self.done:
                stream.write(self._line(file, entry))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)
        self._stream = open(self.path, "a", encoding="ascii", newline="\n")
        return self.done[-1][1].end if self.done else 0

    @staticmethod
    def _line(file: FileEntry | None, entry: Entry) -> str:
        return json.dumps([entry.values(), None if file is None else file.sha256]) + "\n"

    def add(self, file: FileEntry | None, entry: Entry) -> None:
        self.done.append((file, entry))
        self._stream.write(self._line(file, entry))
        self._stream.flush()

    def close(self) -> None:
        if hasattr(self, "_stream"):
            self._stream.close()


def _kept(journal: Journal, order: list[Found], zip_size: int) -> int:
    """How many of the journal's files the folder still has, in the same order and unchanged, and the zip holds."""
    count = 0
    for (_, entry), file in zip(journal.done, order):
        if (entry.name, entry.size, entry.mtime_ns) != (file.name, file.size, file.mtime_ns) or entry.end > zip_size:
            break
        count += 1
    return count


Packed = tuple[int, bytes, int, str]  # Method, bytes, CRC-32, SHA-256.


def _pack(data: bytes, choice: Compression) -> Packed:
    method, packed = methods.compress(data, choice)
    return method, packed, zlib.crc32(data), hashlib.sha256(data).hexdigest()


class Packer:
    """Writes files into the zip in order, compressing several at once."""

    def __init__(self, stream: BinaryIO, source: str, choice: Compression, journal: Journal, progress: Progress,
                 crash: Crash) -> None:
        self.stream, self.source, self.choice, self.journal = stream, source, choice, journal
        self.progress, self.crash = progress, crash
        self.waiting: deque[tuple[Found, Future[Packed]]] = deque()
        self.held = 0

    def _write(self, data: bytes) -> None:
        try:
            self.stream.write(data)
        except OSError as exc:
            transfer._failed("The zip couldn't be written", exc)

    def folder(self, folder: Found) -> None:
        entry = Entry(folder.name, folder.mtime_ns, methods.STORE, 0, 0, 0, self.stream.tell())
        self._write(zip_write.header(entry))
        self.stream.flush()
        self.journal.add(None, entry)

    def files(self, files: list[Found]) -> None:
        workers = threads()
        with ThreadPoolExecutor(workers, thread_name_prefix="helab-pack") as pool:
            try:
                for file in files:
                    if file.size > WHOLE:
                        self._empty(0)
                        self._large(file)
                        continue
                    while self.waiting and (self.held + file.size > WAITING or len(self.waiting) >= 4 * workers):
                        self._next()
                    data = b"".join(transfer.source_blocks(self.source, file, "pack: file"))
                    self.waiting.append((file, pool.submit(_pack, data, self.choice)))
                    self.held += file.size
                    while self.waiting and self.waiting[0][1].done():
                        self._next()
                self._empty(0)
            finally:
                for _, future in self.waiting:
                    future.cancel()

    def _empty(self, left: int) -> None:
        while len(self.waiting) > left:
            self._next()

    def _next(self) -> None:
        file, future = self.waiting.popleft()
        while True:
            try:
                method, packed, crc, sha256 = future.result(timeout=0.5)
                break
            except TimeoutError:
                self.progress.beat(0)
        self.held -= file.size
        entry = Entry(file.name, file.mtime_ns, method, crc, len(packed), file.size, self.stream.tell())
        self._write(zip_write.header(entry) + packed)
        self._noted(file, entry, sha256)
        self.progress.block(file.size)

    def _noted(self, file: Found, entry: Entry, sha256: str) -> None:
        self.stream.flush()  # (To the OS before its line: a killed helper then leaves both.)
        self.journal.add(FileEntry(file.name, file.size, file.mtime_ns, sha256), entry)
        self.progress.file(file.name)
        self.progress.finished()
        self.crash("file")

    def _large(self, file: Found) -> None:
        """One read in blocks: its header is written again once its sizes are known."""
        start = self.stream.tell()
        kind = self.choice.kind
        blank = Entry(file.name, file.mtime_ns, kind.code, 0, 0, file.size, start, wide=True)
        self._write(zip_write.header(blank))
        packer = methods.Stream(self.choice, file.size)
        digest, crc, packed = hashlib.sha256(), 0, 0
        for block in transfer.source_blocks(self.source, file, "pack: file"):
            digest.update(block)
            crc = zlib.crc32(block, crc)
            data = packer.compress(block)
            packed += len(data)
            self._write(data)
            self.progress.block(len(block))
        data = packer.flush()
        packed += len(data)
        self._write(data)
        entry = Entry(file.name, file.mtime_ns, kind.code, crc, packed, file.size, start, wide=True)
        end = self.stream.tell()
        self.stream.seek(start)
        self._write(zip_write.header(entry))
        self.stream.seek(end)
        self._noted(file, entry, digest.hexdigest())


def verify(path: str, manifest: Manifest, progress: Progress) -> tuple[list[str], bool]:
    """Read every file of the zip at ``path`` from its disk; the names that don't match ``manifest`` (one the zip
    lacks or has besides included), and whether the disk itself was asked."""
    _guard(path)
    with diskio.DiskFile(path) as disk:
        uncached = disk.uncached
        archive = ZipArchive(path, io.BufferedReader(disk, BLOCK))
        try:
            wanted = {file.name for file in manifest.files}
            bad = sorted(wanted.symmetric_difference(set(archive.files) - {MANIFEST_NAME}))
            bad += [name for name in manifest.folders if name not in archive.folders]
            if archive.manifest != manifest:
                bad.append(MANIFEST_NAME)
            for file in manifest.files:
                progress.file(file.name)
                member = archive.files.get(file.name)
                if member is not None:
                    digest, size = hashlib.sha256(), 0
                    try:
                        with archive.open(file.name) as stream:
                            while block := stream.read(BLOCK):
                                digest.update(block)
                                size += len(block)
                                progress.block(len(block))
                    except ArchiveError:
                        size = -1
                    if (size, digest.hexdigest(), member.mtime_ns) != (file.size, file.sha256, file.mtime_ns):
                        bad.append(file.name)
                progress.finished()
        finally:
            archive.close()
    return bad, uncached


_CANT = (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EINVAL, errno.EACCES)


def _claim(made: str) -> str:
    """The note, in this task's own folder, that an empty file at the zip's place is HeLab's (``take_name``)."""
    return os.path.join(os.path.dirname(made), "claimed")


def take_name(made: str, target: str, crash: Crash = lambda point: None) -> None:
    """Give the file ``made`` the name ``target`` on the same disk, which no file may have: a plain rename would replace
    one there on macOS and Linux."""
    try:
        diskio.rename_new(made, target)  # (In one step, where the disk can.)
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _CANT:
            raise
    try:
        os.link(made, target)  # (Refuses too, and both names are the one file until the next line.)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _CANT:
            raise
        # A disk without either (some shares): claim the name with an empty file of our own, noted first so that a
        # stop before the next line is recognised (``unclaim``), then put the zip in its place.
        with open(_claim(made), "w", encoding="ascii"):
            pass
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
        except OSError:
            os.remove(_claim(made))
            raise
        crash("claimed")
        os.replace(made, target)
        os.remove(_claim(made))
        return
    os.remove(made)


def unclaim(record: Record) -> None:
    """Take back a name that ``take_name`` claimed and never filled: only an empty file, and only with its note."""
    target = record.target
    made = os.path.join(transfer.staging_path(target), os.path.basename(target))
    if not os.path.lexists(_claim(made)):
        return
    try:
        there = os.lstat(target)
    except FileNotFoundError:
        there = None
    if there is not None and stat.S_ISREG(there.st_mode) and not there.st_size and os.path.lexists(made):
        os.remove(target)
    os.remove(_claim(made))


def _took_name(record: Record, made: str) -> bool:
    """Whether an earlier run stopped after the zip took its name: the name is this very file, or our staging folder
    no longer has the finished zip and one of its size stands there."""
    try:
        there = os.lstat(record.target)
    except OSError:
        return False
    if not stat.S_ISREG(there.st_mode):
        return False
    try:
        here = os.lstat(made)
    except FileNotFoundError:
        return there.st_size == record.packed_bytes
    return bool(here.st_ino) and (here.st_ino, here.st_dev) == (there.st_ino, there.st_dev)


def _clear(staging: str, task: str) -> None:
    """Remove the staging folder once the zip has left it."""
    for name in ("claimed", transfer.mark_name(task) + ".tmp", transfer.mark_name(task)):
        try:
            os.remove(os.path.join(staging, name))
        except FileNotFoundError:
            pass
    os.rmdir(staging)


def pack(record: Record, app_dir: str, send: Emit, crash: Crash) -> Record:
    from helab._version import __version__
    source, target = record.source, record.target
    staging = transfer.staging_path(target)
    made = os.path.join(staging, os.path.basename(target))
    choice = Compression.known(str(record.options.get("compression")))
    kinds = [str(kind) for kind in record.options["kinds"]]

    def step(**changes: Any) -> None:
        nonlocal record
        record = records.save(app_dir, record, **changes)
        transfer._send_state(record, send)

    def placed() -> Record:
        step(step="placed", error="")
        if transfer.owned(staging, record.id):
            if os.path.lexists(made):
                os.remove(made)  # (The other name of the same file: ``_took_name``.)
            _clear(staging, record.id)
        return record

    if record.step == "verified" and transfer.owned(staging, record.id) and _took_name(record, made):
        return placed()
    if transfer.owned(staging, record.id):
        unclaim(record)
    if choice is None:  # (A newer HeLab's, or a changed record.)
        raise TransferError(f"This HeLab doesn't know the compression {record.options.get('compression')!r}. Discard this pack and "
                            "choose another method.")
    if not methods.available(choice.method):
        raise TransferError(f"{choice.label} isn't available in this HeLab. Discard this pack and choose another method.")
    beat = Heartbeat(send, "pack: listing")
    whole = transfer.list_run(source, beat, "pack: listing")
    run = _without_old_index(source, whole)
    listing = chosen(run, kinds)
    if not listing.files:
        raise TransferError("The folder has no files to pack.")
    if problem := name_problem(listing):
        raise TransferError(problem)
    if (busy := transfer.still_written(listing.files, now := time.time())) is not None:
        raise TransferError(transfer._writing(busy, now, "Resume"))
    if problem := transfer.place_problem(source, target):
        raise TransferError(problem)
    if not os.path.lexists(staging):
        transfer._make_staging(staging, record.id, crash)
    elif not transfer.owned(staging, record.id):
        raise TransferError(f"Another unfinished pack is in the way ({staging}). Finish or discard it first.")
    if choice.method == "store":
        _, problem = transfer._space_problem(os.path.dirname(staging), listing.bytes - _size(made))
        if problem:
            raise TransferError(problem)
    crash("staging")
    journal = Journal(os.path.join(staging, transfer.mark_name(record.id)))
    try:
        folders = [Found(name + "/", 0, mtime_ns) for name, mtime_ns in listing.folders]
        order = [*folders, *listing.files]
        stream = open(made, "r+b" if os.path.lexists(made) else "x+b", buffering=BLOCK)
        with stream:
            diskio.no_cache(stream.fileno())
            keep = _kept(journal, order, stream.seek(0, os.SEEK_END))
            start = journal.start(keep)
            stream.truncate(start)
            stream.seek(start)
            held = order[:keep]
            step(step="started", files=len(listing.files), bytes=listing.bytes, skipped=len(listing.skipped),
                 left_out=len(run.files) - len(listing.files))
            progress = Progress(record, send, len(listing.files), listing.bytes)
            progress.start("pack", sum(1 for file in held if not file.name.endswith("/")),
                           sum(file.size for file in held))
            packer = Packer(stream, source, choice, journal, progress, crash)
            for folder in folders[keep:]:
                packer.folder(folder)
            packer.files(order[max(keep, len(folders)):])
            manifest = Manifest(record.id, record_time(record), __version__,
                                os.path.basename(os.path.normpath(source)),
                                tuple(sorted((file for file, _ in journal.done if file is not None),
                                             key=lambda file: file.name)),
                                tuple(name for name, _ in listing.folders), record.left_out)
            _finish(stream, manifest, journal, int(time.time()) * 1_000_000_000)
            size = stream.tell()
        step(step="copied", packed_bytes=size)
        crash("copied")

        progress.start("verify")
        try:
            bad, from_disk = verify(made, manifest, progress)
        except (ArchiveError, zlib.error) as exc:
            bad, from_disk = [str(exc.strerror if isinstance(exc, ArchiveError) else exc)], False
        if bad:
            first = next((index for index, (file, _) in enumerate(journal.done) if file is not None and file.name in bad),
                         0)
            journal.close()
            journal.start(first)
            raise TransferError(f"{bad[0]} read back from the zip isn't what the folder has. The original is untouched. "
                                "Resume packs it again; if it happens again, don't trust that drive.")
        crash("read back")
        if transfer.list_run(source, beat, "pack: listing again").contents() != whole.contents():
            raise TransferError("The folder changed while it was packed. Resume packs what changed.")
    finally:
        journal.close()
    records.save_manifest(app_dir, record.id, manifest)
    step(step="verified", content_id=manifest.content_id, verified_at=time.time(), from_disk=from_disk, dates_exact=True)
    crash("verified")
    try:
        take_name(made, target, crash)
    except FileExistsError:
        raise TransferError(f"“{os.path.basename(target)}” was made there meanwhile. The zip is complete and checked, and "
                            "takes that name once it is free (Resume).") from None
    except OSError as exc:
        transfer._failed("The finished zip couldn't take its name", exc)
    crash("renamed")
    return placed()


def _size(path: str) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def record_time(record: Record) -> str:
    """When the pack was asked for, so that a resumed one writes the same index."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created_at))


def _finish(stream: BinaryIO, manifest: Manifest, journal: Journal, now_ns: int) -> None:
    """HeLab's index, then the zip's list: not noted in the journal, so a resumed pack writes both again."""
    data = manifest.to_json().encode("ascii")
    method, packed = methods.compress(data, methods.DEFAULT)
    entry = Entry(MANIFEST_NAME, now_ns, method, zlib.crc32(data), len(packed), len(data), stream.tell())
    try:
        stream.write(zip_write.header(entry) + packed)
        zip_write.finish(stream, [*(entry for _, entry in journal.done), entry])
        diskio.written(stream)
    except OSError as exc:
        transfer._failed("The zip couldn't be written", exc)


def recheck(record: Record, app_dir: str, send: Emit) -> Record:
    """Read a finished zip again and compare it with its index (a drive can go bad later)."""
    manifest = records.load_manifest(app_dir, record.id)
    if not os.path.isfile(record.target):
        raise TransferError(f"{record.target} isn't there. If it is on another drive, connect it and check again.")
    progress = Progress(record, send, len(manifest.files), manifest.size)
    progress.start("verify")
    try:
        bad, from_disk = verify(record.target, manifest, progress)
        error = "" if not bad else (f"{len(bad):,} of {len(manifest.files):,} files no longer match what was packed: "
                                    + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))
    except ArchiveError as exc:
        error, from_disk = f"The zip can't be read any more: {exc.strerror}", True
    record = (records.save(app_dir, record, error=error) if error else
              records.save(app_dir, record, error="", verified_at=time.time(), from_disk=from_disk))
    transfer._send_state(record, send)
    return record


def gone_from(record: Record) -> bool:
    """Whether the finished zip already left the unfinished one's folder (a discard would then lose nothing, but the
    pack is complete: Resume finishes its record)."""
    made = os.path.join(transfer.staging_path(record.target), os.path.basename(record.target))
    return record.step == "verified" and _took_name(record, made)


__all__ = ["KINDS", "chosen", "gone_from", "name_problem", "pack", "recheck", "take_name", "threads", "unclaim", "verify"]

"""Packing a run into a zip (``helab.io_ops.packing``, ``helab.archive.zip_write``): every file checked, safe to stop
anywhere, the source never changed, nothing overwritten, and a zip other programs read (each system's own:
``tests/test_zip_tools.py``). Everything is in the tests' temp folder."""
from __future__ import annotations

from dataclasses import replace
import errno
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any, Callable
import zipfile
import zlib

import pytest

from helab.archive import diskio, methods, records, zip_write
from helab.archive.manifest import MANIFEST_NAME
from helab.archive.methods import METHODS, Compression
from helab.archive.records import Record
from helab.archive.zip_read import ZipArchive
from helab.io_ops import fingerprints, packing, transfer
from helab.io_ops.transfer import TransferError
from helab.views.CopiesWindow import details_text

from test_transfer import Crash, RAW_NS, contents, crash_at, everything, make_run

ALL = [Compression.parse(name) for name in ("store", "deflate:1", "deflate", "deflate:9", "zstd", "zstd:19", "bzip2:1",
                                            "bzip2", "lzma:0", "lzma", "lzma:9")]


class Pack:
    """A run, a drive for its zip, and the app folder."""

    def __init__(self, tmp: Path, compression: str = "deflate:6", kinds: tuple[str, ...] = packing.KINDS) -> None:
        self.source = make_run(tmp / "acquisition" / "run_042")
        for shot in (1, 2, 3):  # (Text, which packs; the others are random, which doesn't.)
            file = self.source / f"d{shot}.txt"
            file.write_text("".join(f"{row % 5},{shot * row * 997}\n" for row in range(3000)))
            os.utime(file, ns=(RAW_NS + shot, RAW_NS + shot * 100))
        self.drive = tmp / "archive drive"
        self.drive.mkdir()
        self.target = self.drive / "run_042.zip"
        self.app = str(tmp / "app")
        self.record = records.new("pack", str(self.source), str(self.target),
                                  {"compression": compression, "kinds": list(kinds)})
        self.before, self.names = contents(self.source), everything(self.source)
        self.events: list[dict[str, Any]] = []
        self.staging = Path(transfer.staging_path(str(self.target)))
        self.made = self.staging / "run_042.zip"

    def saved(self) -> Record:
        return records.load(self.app, self.record.id)

    def run(self, crash: Callable[[str], None] = lambda point: None) -> Record:
        try:
            record = self.saved()
        except FileNotFoundError:
            record = self.record
        return transfer.run(record, self.app, self.events.append, crash)  # type: ignore[arg-type]

    def check_source(self) -> None:
        assert contents(self.source) == self.before and everything(self.source) == self.names

    def check_packed(self) -> None:
        self.check_source()
        assert os.listdir(self.drive) == ["run_042.zip"]
        record = self.saved()
        assert record.step == "placed" and not record.error and record.packed_bytes == self.target.stat().st_size
        archive = ZipArchive(str(self.target))
        assert archive.manifest == records.load_manifest(self.app, record.id)
        assert archive.manifest is not None and archive.manifest.content_id == record.content_id
        found = {name: (file.sha256, member.mtime_ns) for file in archive.manifest.files
                 if (member := archive.files[file.name]) is not None for name in [file.name]}
        assert found == self.before and set(archive.files) == {*self.before, MANIFEST_NAME}
        assert {"notes", "empty"} < set(archive.folders)
        archive.close()
        with zipfile.ZipFile(self.target) as made:  # (Python's own reader agrees, and checks each CRC-32.)
            for name in self.before:
                if made.getinfo(name).compress_type != methods.ZSTD:
                    assert made.read(name) == (self.source / name).read_bytes()


@pytest.fixture
def job(tmp_path: Path) -> Pack:
    return Pack(tmp_path)


@pytest.mark.parametrize("choice", ALL, ids=str)
def test_every_method_packs_the_whole_run(tmp_path: Path, choice: Compression) -> None:
    job = Pack(tmp_path, str(choice))
    record = job.run()
    job.check_packed()
    assert (record.files, record.skipped, record.left_out) == (len(job.before), 1, 0)
    archive = ZipArchive(str(job.target))
    assert archive.files["d1.txt"].info.compress_type == choice.kind.code
    assert archive.files["d6.txt"].info.compress_type == methods.STORE  # (Random bytes: packing would only grow them.)
    archive.close()
    phases = {event["phase"] for event in job.events if event["kind"] == "transfer_progress"}
    assert phases == {"pack", "verify"}


@pytest.mark.parametrize("choice", ALL, ids=str)
def test_a_large_file_is_packed_in_blocks(tmp_path: Path, choice: Compression, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(packing, "WHOLE", 1000)  # (Nearly every file, header rewritten after it.)
    monkeypatch.setattr(transfer, "BLOCK", 700)
    job = Pack(tmp_path, str(choice))
    job.run()
    job.check_packed()


def test_little_memory_for_files_waiting(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(packing, "WAITING", 1)
    monkeypatch.setattr(packing, "threads", lambda: 1)
    job.run()
    job.check_packed()


@pytest.mark.parametrize("point", ["started", "staging", "file", "copied", "read back", "verified", "renamed"])
def test_a_pack_killed_at_any_step_is_finished_by_resume(job: Pack, point: str) -> None:
    with pytest.raises(Crash):
        job.run(crash_at(point, 5 if point == "file" else 1))
    job.check_source()
    assert job.target.exists() == (point == "renamed") and job.saved().unfinished
    job.run()
    job.check_packed()


def test_resume_keeps_the_files_already_packed(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("file", 5))
    read: list[str] = []
    real = transfer.source_blocks

    def noted(source: str, file: transfer.Found, reason: str) -> Any:
        read.append(file.name)
        return real(source, file, reason)
    monkeypatch.setattr(transfer, "source_blocks", noted)
    job.run()
    job.check_packed()
    assert len(read) == len(job.before) - 5


def test_a_journal_and_a_zip_cut_short_by_a_crash(job: Pack) -> None:
    for damage in ("journal", "zip", "both"):
        with pytest.raises(Crash):
            job.run(crash_at("file", 6))
        mark = job.staging / transfer.mark_name(job.record.id)
        if damage in ("journal", "both"):
            mark.write_bytes(mark.read_bytes()[:-20])
        if damage in ("zip", "both"):
            with open(job.made, "r+b") as made:
                made.truncate(job.made.stat().st_size * 2 // 3)
    job.run()
    job.check_packed()


def test_bytes_the_disk_lost_are_found_and_packed_again(job: Pack) -> None:
    def rot(point: str) -> None:
        if point == "copied":
            data = bytearray(job.made.read_bytes())
            data[len(data) // 2] ^= 1
            job.made.write_bytes(data)
    with pytest.raises(TransferError, match="isn't what the folder has. The original is untouched"):
        job.run(rot)
    assert not job.target.exists() and "isn't what" in job.saved().error
    job.run()
    job.check_packed()


def test_a_source_that_changes_stops_the_pack_and_resume_takes_the_change(job: Pack) -> None:
    def change(point: str) -> None:
        if point == "read back":
            (job.source / "d2.txt").write_text("0,1\n")
            (job.source / "d9.txt").write_text("0,1\n")
            for name in ("d2.txt", "d9.txt"):
                os.utime(job.source / name, ns=(RAW_NS, RAW_NS))
    with pytest.raises(TransferError, match="changed while it was packed"):
        job.run(change)
    assert not job.target.exists()
    job.before, job.names = contents(job.source), everything(job.source)
    job.run()
    job.check_packed()


def a_plainer_disk(monkeypatch: pytest.MonkeyPatch, links: bool) -> None:
    """A disk (a share, say) that has no rename which refuses a taken name for files, and maybe no hard links either."""
    real = diskio.rename_new

    def rename_new(old: str, new: str) -> None:
        if os.path.isfile(old):
            raise OSError(errno.ENOTSUP, "no such rename here")
        real(old, new)

    def refuse(*_: Any) -> None:
        raise OSError(errno.ENOTSUP, "no hard links here")
    monkeypatch.setattr(diskio, "rename_new", rename_new)
    if not links:
        monkeypatch.setattr(os, "link", refuse)


@pytest.mark.parametrize("disk", ["renames", "links", "neither"])
def test_a_name_taken_meanwhile_is_never_replaced(job: Pack, monkeypatch: pytest.MonkeyPatch, disk: str) -> None:
    if disk != "renames":
        a_plainer_disk(monkeypatch, disk == "links")

    def taken(point: str) -> None:
        if point == "verified":
            job.target.write_bytes(b"someone else's")
    with pytest.raises(TransferError, match="was made there meanwhile"):
        job.run(taken)
    assert job.target.read_bytes() == b"someone else's" and job.made.exists()
    with pytest.raises(TransferError, match="already exists there"):
        job.run()
    job.target.unlink()
    job.run()
    job.check_packed()


@pytest.mark.parametrize("then", ["resume", "discard", "someone else's file"])
def test_a_stop_after_the_name_is_claimed_leaves_nothing_in_the_way(job: Pack, monkeypatch: pytest.MonkeyPatch,
                                                                    then: str) -> None:
    a_plainer_disk(monkeypatch, links=False)
    with pytest.raises(Crash):
        job.run(crash_at("claimed"))
    assert job.target.stat().st_size == 0 and job.made.exists()
    if then == "discard":
        transfer.discard(job.saved(), job.app, lambda event: None)
        assert os.listdir(job.drive) == []
        return
    if then != "resume":
        job.target.write_bytes(b"mine")  # (The empty file was replaced meanwhile: not HeLab's any more.)
        with pytest.raises(TransferError, match="already exists there"):
            job.run()
        assert job.target.read_bytes() == b"mine"
        job.target.unlink()
    job.run()
    job.check_packed()


def test_an_empty_file_that_isnt_helabs_stays(job: Pack) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("verified"))
    job.target.touch()
    with pytest.raises(TransferError, match="already exists there"):
        job.run()
    transfer.discard(job.saved(), job.app, lambda event: None)
    assert os.listdir(job.drive) == ["run_042.zip"]


def test_only_the_files_a_zip_takes_need_room_and_rest(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = sum(path.stat().st_size for path in job.source.rglob("*.txt"))
    txy = sum(path.stat().st_size for path in job.source.glob("d_txy_forc*.txt"))
    monkeypatch.setattr(shutil, "disk_usage", lambda path: type("Usage", (), {"free": txy + 10})())

    def problem(**choice: Any) -> str:
        found: list[Any] = []
        transfer.check(str(job.source), str(job.target), found.append, **choice)
        [event] = [event for event in found if event["kind"] == "transfer_checked"]
        assert event["bytes"] == whole  # (The dialog's numbers are the folder's.)
        return str(event["problem"])
    assert "Not enough space" in problem(compression="store") and "Not enough space" in problem()
    assert problem(compression="store", kinds=["txy"]) == "" == problem(compression="deflate", kinds=["raw"])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows' rename refuses a taken name by itself")
def test_a_stop_between_a_zips_two_names_ends_with_one(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    a_plainer_disk(monkeypatch, links=True)
    remove = os.remove

    def stop(path: Any) -> None:
        if str(path) == str(job.made):
            raise Crash("linked")
        remove(path)
    with monkeypatch.context() as patch:
        patch.setattr(os, "remove", stop)
        with pytest.raises(Crash):
            job.run()
    assert job.target.exists() and job.made.exists()
    with pytest.raises(TransferError, match="already complete"):
        transfer.discard(job.saved(), job.app, lambda event: None)
    job.run()
    job.check_packed()


@pytest.mark.parametrize("code, words", [(errno.ENOSPC, "destination is full"), (errno.EFBIG, "FAT32"),
                                         (errno.EIO, "drive or share went away")])
def test_a_full_disk_or_a_lost_drive_keeps_what_is_done(job: Pack, monkeypatch: pytest.MonkeyPatch, code: int,
                                                        words: str) -> None:
    left = 6

    class Failing:
        """The zip's file, whose sixth write fails."""

        def __init__(self, stream: Any) -> None:
            self.stream = stream

        def write(self, data: bytes) -> int:
            nonlocal left
            left -= 1
            if not left:
                raise OSError(code, os.strerror(code))
            return int(self.stream.write(data))

        def __getattr__(self, name: str) -> Any:
            return getattr(self.stream, name)
    with monkeypatch.context() as patch:
        real = packing.Packer.__init__
        patch.setattr(packing.Packer, "__init__",
                      lambda self, stream, *rest: real(self, Failing(stream), *rest))  # type: ignore[arg-type]
        with pytest.raises(TransferError, match=words):
            job.run()
    assert not job.target.exists() and job.saved().unfinished
    job.run()
    job.check_packed()


def test_discard_deletes_only_the_unfinished_zip(job: Pack) -> None:
    (job.drive / "other.zip").write_bytes(b"mine")
    with pytest.raises(Crash):
        job.run(crash_at("file", 4))
    transfer.discard(job.saved(), job.app, lambda event: None)
    assert os.listdir(job.drive) == ["other.zip"] and job.saved().step == "discarded"
    job.check_source()


def test_only_the_kinds_chosen_and_it_says_it_isnt_the_whole_run(tmp_path: Path) -> None:
    job = Pack(tmp_path, kinds=("raw",))
    record = job.run()
    archive = ZipArchive(str(job.target))
    assert set(archive.files) == {*(f"d{shot}.txt" for shot in range(1, 7)), MANIFEST_NAME}
    assert archive.manifest is not None and archive.manifest.left_out == record.left_out == 8
    archive.close()
    nothing = Pack(tmp_path / "2", kinds=("helab_txy",))
    with pytest.raises(TransferError, match="no files to pack"):
        nothing.run()


def test_check_again_finds_a_zip_gone_bad(job: Pack) -> None:
    job.run()
    again = transfer.recheck(job.saved(), job.app, lambda event: None)
    assert not again.error and again.verified_at >= job.saved().created_at
    data = bytearray(job.target.read_bytes())
    data[len(data) // 2] ^= 1
    job.target.write_bytes(data)
    assert "no longer match" in transfer.recheck(job.saved(), job.app, lambda event: None).error
    job.target.write_bytes(data[:len(data) // 2])
    assert "can't be read any more" in transfer.recheck(job.saved(), job.app, lambda event: None).error


def test_a_folder_unpacked_from_a_zip_packs_with_a_new_index(job: Pack, tmp_path: Path) -> None:
    job.run()
    with zipfile.ZipFile(job.target) as made:
        index = made.read(MANIFEST_NAME)
    (job.source / MANIFEST_NAME).write_bytes(index)
    os.utime(job.source / MANIFEST_NAME, ns=(RAW_NS, RAW_NS))
    second = replace(records.new("pack", str(job.source), str(job.drive / "again.zip"), job.record.options))
    done = transfer.run(second, job.app, lambda event: None)
    assert done.content_id == job.saved().content_id and done.left_out == 0
    (job.source / MANIFEST_NAME).write_text("my own notes")
    third = records.new("pack", str(job.source), str(job.drive / "third.zip"), job.record.options)
    with pytest.raises(TransferError, match="Rename it"):
        transfer.run(third, job.app, lambda event: None)


def test_an_old_index_still_being_written_is_never_read(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    index = job.source / MANIFEST_NAME
    index.write_text('{"half": ')
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 60.0)
    monkeypatch.setattr(transfer, "source_blocks", lambda source, file, reason: pytest.fail(f"{file.name} was read"))
    with pytest.raises(TransferError, match=f"{MANIFEST_NAME} is still being written"):
        job.run()
    os.utime(index, ns=(RAW_NS, RAW_NS))
    monkeypatch.setattr(packing, "MANIFEST_MAX", 3)
    with pytest.raises(TransferError, match="too large.*Rename it"):
        job.run()


def unpackable(job: Pack, name: str) -> str:
    """Make ``name`` in the run; what a check says of it, which a pack must say too, having written nothing."""
    made = job.source / name
    made.mkdir() if name == MANIFEST_NAME else made.write_text("x")
    events: list[Any] = []
    transfer.check(str(job.source), str(job.target), events.append, "deflate:6")
    problem = str(events[-1]["problem"])
    with pytest.raises(TransferError) as raised:
        job.run()
    assert problem and str(raised.value) == problem and os.listdir(job.drive) == []
    transfer.check(str(job.source), str(job.target), events.append)  # (A plain copy keeps any name.)
    assert not events[-1]["problem"]
    return problem


def test_a_subfolder_with_the_indexs_name_is_said_before_anything_is_packed(job: Pack) -> None:
    assert "the name of HeLab's index" in unpackable(job, MANIFEST_NAME)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
@pytest.mark.parametrize("name, words", [("a\\b.txt", "backslash"), pytest.param(
    "bad\udcff.txt", "no zip can hold", marks=pytest.mark.skipif(sys.platform == "darwin", reason="nor macOS"))],
                         ids=["backslash", "not text"])
def test_names_a_zip_cant_give_back_are_said_before_anything_is_packed(job: Pack, name: str, words: str) -> None:
    assert words in unpackable(job, name)


def test_a_runs_own_macosx_folder_is_packed_like_any_other(job: Pack) -> None:
    (job.source / "__MACOSX").mkdir()
    (job.source / "__MACOSX" / "d1.txt").write_text("5,1\n")
    record = job.run()
    archive = ZipArchive(str(job.target))
    assert record.step == "placed" and "__MACOSX/d1.txt" in archive.files
    archive.close()


def test_a_compression_a_newer_helab_wrote_is_said(job: Pack) -> None:
    job.record = replace(job.record, options={**job.record.options, "compression": "brotli:5"})
    with pytest.raises(TransferError, match="doesn't know the compression 'brotli:5'. Discard"):
        job.run()
    assert os.listdir(job.drive) == [] and Compression.known("deflate:77") is None
    assert "brotli:5 (not known to this HeLab)" in details_text(SimpleNamespace(jobs={}, said={}), job.saved())  # type: ignore[arg-type]


def test_a_helper_killed_while_it_packs_leaves_a_pack_to_resume(job: Pack, tmp_path: Path) -> None:
    gate = tmp_path / "gate"  # (Holds the helper at one file: ``infra._read_gate``.)
    gate.mkdir()
    for name in job.before:
        (gate / (name.rpartition("/")[2] + ".go")).touch()
    held = gate / "d4.txt.go"
    held.unlink()
    request = json.dumps({"operation": "archive_copy", "action": "run", "path": str(job.source), "app_dir": job.app,
                          "record": job.record.__dict__}) + "\n"
    command = [sys.executable, "-m", "helab.io_helper"]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "HELAB_TEST_READ_GATE": str(gate)}
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, env=env)
    assert process.stdin is not None
    process.stdin.write(request)
    process.stdin.close()
    end = time.monotonic() + 60
    while not (job.made.exists() and job.made.stat().st_size):
        assert process.poll() is None and time.monotonic() < end
        time.sleep(0.02)
    process.kill()
    process.wait()
    job.check_source()
    assert not job.target.exists()
    held.touch()
    done = subprocess.run(command, input=request, capture_output=True, text=True, env=env, timeout=120)
    assert json.loads(done.stdout.splitlines()[-1]) == {"kind": "done"}, done.stdout[-2000:]
    job.check_packed()


# The format

def test_more_files_and_larger_ones_than_the_old_format_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zip64, with the limits brought down to a size a test can write."""
    monkeypatch.setattr(zip_write, "LIMIT", 0xFFFFFFFF)
    stream = io.BytesIO()
    entries = []
    for index in range(70_000):
        entry = zip_write.Entry(f"d{index}.txt", RAW_NS, 0, zlib.crc32(b"x"), 1, 1, stream.tell())
        stream.write(zip_write.header(entry) + b"x")
        entries.append(entry)
    zip_write.finish(stream, entries)
    with zipfile.ZipFile(stream) as made:
        assert len(made.infolist()) == 70_000 and made.read("d69999.txt") == b"x"


def test_a_zip_above_4_gb(tmp_path: Path) -> None:
    """Sparse: the zip is 5 GB long and takes a few kB (skipped where the disk has no sparse files)."""
    if sys.platform != "linux":
        pytest.skip("only where a file with a hole is quick to make")
    path = tmp_path / "large.zip"
    large = 5 * 1024**3
    with open(path, "w+b") as stream:
        first = zip_write.Entry("hole.txt", RAW_NS, 0, 0, large, large, 0, wide=True)
        stream.write(zip_write.header(first))
        stream.seek(large, os.SEEK_CUR)
        last = zip_write.Entry("d1.txt", RAW_NS, 0, zlib.crc32(b"5,1\n"), 4, 4, stream.tell())
        assert last.offset == first.end
        stream.write(zip_write.header(last) + b"5,1\n")
        zip_write.finish(stream, [first, last])
    archive = ZipArchive(str(path))
    assert archive.files["hole.txt"].size == large and archive.files["d1.txt"].mtime_ns == RAW_NS
    with archive.open("d1.txt") as member:
        assert member.read() == b"5,1\n"
    archive.close()


def test_names_dates_and_folders_as_other_readers_see_them() -> None:
    stream = io.BytesIO()
    entries = [zip_write.Entry("naïve/", RAW_NS, 0, 0, 0, 0, 0)]
    stream.write(zip_write.header(entries[0]))
    for name, mtime_ns in (("naïve/δ.txt", RAW_NS), ("old.txt", -10**18), ("far.txt", 9 * 10**18)):
        entries.append(zip_write.Entry(name, mtime_ns, 0, 0, 0, 0, stream.tell()))
        stream.write(zip_write.header(entries[-1]))
    zip_write.finish(stream, entries)
    with zipfile.ZipFile(stream) as made:
        assert made.namelist() == ["naïve/", "naïve/δ.txt", "old.txt", "far.txt"] and made.testzip() is None
        assert made.infolist()[0].is_dir()
        local = time.localtime(RAW_NS // 10**9)
        assert made.getinfo("naïve/δ.txt").date_time == (*local[:5], local.tm_sec // 2 * 2)


def test_compression_as_settings_write_it() -> None:
    assert [str(Compression.parse(text)) for text in ("store", "deflate", "zstd:19")] == ["store", "deflate:6", "zstd:19"]
    for wrong in ("", "zip", "deflate:0", "deflate:10", "store:1", "zstd:20", "deflate:x"):
        with pytest.raises(ValueError):
            Compression.parse(wrong)
    assert all(METHODS[key].key == key for key in METHODS)
    assert struct.unpack("<BBHBI", methods.Stream(Compression("lzma", 9), 10**9).compress(b"")[:9]) == (
        9, 4, 5, 0x5D, 64 * 1024**2)


def test_the_journal_is_synced_and_the_zip_read_from_its_disk(job: Pack, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real = diskio.DiskFile.__init__

    def note(self: diskio.DiskFile, path: str) -> None:
        opened.append(path)
        real(self, path)
    monkeypatch.setattr(diskio.DiskFile, "__init__", note)
    job.run()
    assert opened == [str(job.made)]

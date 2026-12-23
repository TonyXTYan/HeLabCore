"""Copying a run folder (``helab.io_ops.transfer``): checked file by file, safe to stop anywhere, and the
source never changed. Every folder here is in the tests' temp folder."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

import pytest

from helab.archive import diskio, manifest, records
from helab.archive.records import Record
from helab.io_ops import fingerprints, infra, transfer
from helab.io_ops.transfer import TransferError

RAW_NS = 1_766_300_000_123_456_700  # A whole number of NTFS' 100 ns.


class Crash(BaseException):
    """The helper killed at a step (an ordinary exception is one it handles)."""


def crash_at(point: str, after: int = 1) -> Callable[[str], None]:
    left = after

    def crash(reached: str) -> None:
        nonlocal left
        if reached == point:
            left -= 1
            if not left:
                raise Crash(point)
    return crash


def make_run(folder: Path, shots: int = 6) -> Path:
    folder.mkdir(parents=True)
    for shot in range(1, shots + 1):
        for name, size in ((f"d{shot}.txt", 4000), (f"d_txy_forc{shot}.txt", 900)):
            file = folder / name
            file.write_bytes(os.urandom(size + shot))
            os.utime(file, ns=(RAW_NS + shot * 1000, RAW_NS + shot * 1000))
    (folder / "notes").mkdir()
    (folder / "notes" / "log é.txt").write_text("trap 3 V\n", encoding="utf-8")
    (folder / "empty").mkdir()
    (folder / "zero.txt").touch()
    (folder / ".DS_Store").write_bytes(b"finder")
    return folder


def contents(folder: Path) -> dict[str, tuple[str, int]]:
    """Every file's hash and date, system files left out."""
    return {path.relative_to(folder).as_posix(): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
            for path in sorted(folder.rglob("*")) if path.is_file() and path.name != ".DS_Store"}


def everything(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


class Job:
    """A run, a drive to copy it to, and the app folder."""

    def __init__(self, tmp: Path) -> None:
        self.source = make_run(tmp / "acquisition" / "run_042")
        self.drive = tmp / "archive drive"
        self.drive.mkdir()
        self.target = self.drive / "run_042"
        self.app = str(tmp / "app")
        self.record = records.new("copy", str(self.source), str(self.target))
        self.before = contents(self.source)
        self.source_names = everything(self.source)
        self.events: list[dict[str, Any]] = []
        self.staging = Path(transfer.staging_path(str(self.target)))

    def send(self, event: Any) -> None:
        self.events.append(event)

    def saved(self) -> Record:
        return records.load(self.app, self.record.id)

    def run(self, crash: Callable[[str], None] = lambda point: None) -> Record:
        try:
            record = self.saved()
        except FileNotFoundError:
            record = self.record
        return transfer.run(record, self.app, self.send, crash)

    def check_source(self) -> None:
        assert contents(self.source) == self.before
        assert everything(self.source) == self.source_names

    def check_copied(self) -> None:
        self.check_source()
        assert contents(self.target) == self.before
        assert everything(self.target) == [name for name in self.source_names if name != ".DS_Store"]
        assert os.listdir(self.drive) == ["run_042"]
        record = self.saved()
        assert record.step == "placed" and not record.error and record.verified_at and record.dates_exact
        index = records.load_manifest(self.app, record.id)
        assert index.content_id == record.content_id
        assert {file.name: (file.sha256, file.mtime_ns) for file in index.files} == self.before


@pytest.fixture
def job(tmp_path: Path) -> Job:
    return Job(tmp_path)


def test_a_copy_has_every_file_date_and_folder(job: Job) -> None:
    record = job.run()
    job.check_copied()
    assert (record.files, record.skipped) == (len(job.before), 1)
    assert record.bytes == sum(path.stat().st_size for path in job.source.rglob("*")
                               if path.is_file() and path.name != ".DS_Store")
    assert job.target.stat().st_mtime_ns // 10**9 == job.source.stat().st_mtime_ns // 10**9
    states = [event["record"]["step"] for event in job.events if event["kind"] == "transfer_state"]
    assert states == ["started", "started", "copied", "verified", "placed"]
    phases = {event["phase"] for event in job.events if event["kind"] == "transfer_progress"}
    assert phases == {"copy", "verify"}


@pytest.mark.parametrize("point", ["started", "staging", "file", "copied", "read back", "verified", "renamed"])
def test_a_copy_killed_at_any_step_is_finished_by_resume(job: Job, point: str) -> None:
    with pytest.raises(Crash):
        job.run(crash_at(point, 3 if point == "file" else 1))
    job.check_source()
    assert job.target.exists() == (point == "renamed")  # (Never a part of the copy under the run's name.)
    assert job.saved().unfinished
    job.run()
    job.check_copied()


def test_resume_copies_only_what_is_missing(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("file", 5))
    copied: list[str] = []
    real = transfer._copy_file

    def noted(source: str, staging: str, file: Any, progress: Any) -> Any:
        copied.append(file.name)
        return real(source, staging, file, progress)
    monkeypatch.setattr(transfer, "_copy_file", noted)
    job.run()
    assert len(copied) == len(job.before) - 5
    job.check_copied()


def test_a_file_cut_short_or_changed_in_the_unfinished_copy_is_copied_again(job: Job) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("file", 4))
    names = [path for path in sorted(job.staging.glob("d*.txt"))]
    names[0].write_bytes(names[0].read_bytes()[:10])
    (job.staging / "d9999.txt").write_text("not from the run")
    with open(job.staging / transfer.mark_name(job.record.id), "a", encoding="utf-8") as mark:
        mark.write('["d5.txt", 12')  # (A line a crash cut short.)
    job.run()
    job.check_copied()


def test_damage_the_copy_reads_back_stops_it_and_resume_repairs_it(job: Job) -> None:
    def flip(point: str) -> None:
        if point == "copied":
            file = job.staging / "d3.txt"
            stat = file.stat()
            data = bytearray(file.read_bytes())
            data[100] ^= 1
            file.write_bytes(data)
            os.utime(file, ns=(stat.st_mtime_ns, stat.st_mtime_ns))  # (As a bad disk: same size and date.)
    with pytest.raises(TransferError, match="d3.txt read back from the copy isn't what was written"):
        job.run(flip)
    assert not job.target.exists() and "d3.txt" in job.saved().error
    job.check_source()
    job.run()
    job.check_copied()


@pytest.mark.parametrize("change", ["added", "removed", "rewritten", "folder"])
def test_a_source_that_changes_meanwhile_stops_the_copy(job: Job, change: str) -> None:
    def alter(point: str) -> None:
        if point != "copied":
            return
        if change == "added":
            (job.source / "d7.txt").write_text("a new shot")
        elif change == "removed":
            (job.source / "d6.txt").unlink()
        elif change == "folder":
            (job.source / "new").mkdir()
        else:
            (job.source / "d2.txt").write_text("written again")
    with pytest.raises(TransferError, match="changed while it was copied"):
        job.run(alter)
    assert not job.target.exists()
    job.before, job.source_names = contents(job.source), everything(job.source)
    job.run()
    job.check_copied()


def test_a_file_that_grows_while_it_is_read_stops_the_copy(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    real = diskio.written

    def grow(stream: Any) -> None:
        real(stream)
    first = job.source / "d1.txt"
    blocks = transfer._blocks

    def slow(stream: Any, size: int = transfer.BLOCK) -> Any:
        for block in blocks(stream, size):
            if stream.name == str(first):
                with open(first, "ab") as more:
                    more.write(b"1,2\n")
            yield block
    monkeypatch.setattr(diskio, "written", grow)
    monkeypatch.setattr(transfer, "_blocks", slow)
    with pytest.raises(TransferError, match="d1.txt changed while it was copied"):
        job.run()
    assert not job.target.exists()


@pytest.mark.parametrize("code, words", [(errno.ENOSPC, "destination is full"), (errno.EIO, "drive or share went away")])
def test_a_full_disk_or_a_lost_drive_keeps_what_is_done(job: Job, monkeypatch: pytest.MonkeyPatch, code: int,
                                                        words: str) -> None:
    real, count = diskio.written, 0

    def fail(stream: Any) -> None:
        nonlocal count
        count += 1
        if count == 4:
            raise OSError(code, os.strerror(code))
        real(stream)
    monkeypatch.setattr(diskio, "written", fail)
    with pytest.raises(TransferError, match=words):
        job.run()
    assert words in job.saved().error and not job.target.exists()
    job.check_source()
    job.run()
    job.check_copied()


def test_an_unplugged_destination_is_said_and_resumed(job: Job) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("file", 3))
    away = job.drive.with_name("unplugged")
    job.drive.rename(away)
    with pytest.raises(TransferError, match="isn't there"):
        job.run()
    with pytest.raises(TransferError, match="Connect its drive first"):
        transfer.discard(job.saved(), job.app, job.send)
    away.rename(job.drive)
    job.run()
    job.check_copied()


def test_an_unplugged_source_is_said_and_resumed(job: Job) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("file", 3))
    away = job.source.with_name("unplugged")
    job.source.rename(away)
    with pytest.raises(TransferError, match="connect it again, then Resume"):
        job.run()
    assert job.staging.is_dir()
    away.rename(job.source)
    job.run()
    job.check_copied()


def test_nothing_there_is_ever_replaced(job: Job) -> None:
    job.target.mkdir()
    (job.target / "d1.txt").write_text("another run")
    with pytest.raises(TransferError, match="already exists there"):
        job.run()
    assert everything(job.target) == ["d1.txt"] and (job.target / "d1.txt").read_text() == "another run"
    assert not job.staging.exists()


def test_a_folder_made_there_meanwhile_is_left_alone(job: Job) -> None:
    def meanwhile(point: str) -> None:
        if point == "verified":
            job.target.mkdir()
            (job.target / "keep.txt").write_text("mine")
    with pytest.raises(TransferError, match="made there meanwhile"):
        job.run(meanwhile)
    assert everything(job.target) == ["keep.txt"]
    (job.target / "keep.txt").unlink()
    job.target.rmdir()
    job.run()
    job.check_copied()


def test_another_tasks_unfinished_copy_is_never_touched(job: Job) -> None:
    job.staging.mkdir()
    (job.staging / transfer.mark_name("0" * 32)).touch()
    (job.staging / "d1.txt").write_text("another task's")
    with pytest.raises(TransferError, match="Another unfinished copy is in the way"):
        job.run()
    transfer.discard(job.saved(), job.app, job.send)
    assert (job.staging / "d1.txt").read_text() == "another task's"


def test_discard_deletes_only_the_unfinished_copy(job: Job, tmp_path: Path) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("copied"))
    (job.drive / "neighbour.txt").write_text("stays")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("stays")
    if sys.platform != "win32":
        (job.staging / "link").symlink_to(outside)  # (Never followed.)
    transfer.discard(job.saved(), job.app, job.send)
    assert os.listdir(job.drive) == ["neighbour.txt"] and (outside / "precious.txt").exists()
    assert job.saved().step == "discarded"
    job.check_source()
    with pytest.raises(ValueError):
        transfer.discard(job.saved(), job.app, job.send)


def test_a_finished_copy_cant_be_discarded(job: Job) -> None:
    job.run()
    with pytest.raises(ValueError):
        transfer.discard(job.saved(), job.app, job.send)
    job.check_copied()
    # Killed between the rename and its record: still finished, never deleted.
    records.save(job.app, job.saved(), step="verified")
    (job.target / transfer.mark_name(job.record.id)).touch()
    with pytest.raises(TransferError, match="already complete"):
        transfer.discard(job.saved(), job.app, job.send)
    job.run()
    job.check_copied()


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_a_link_is_refused_not_dropped(job: Job) -> None:
    (job.source / "calibration.txt").symlink_to(job.source / "d1.txt")
    with pytest.raises(TransferError, match="calibration.txt is a link"):
        job.run()
    assert os.listdir(job.drive) == []


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="needs a file system that tells capitals apart")
def test_names_the_destination_takes_for_the_same_are_noticed(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    (job.source / "Run.txt").write_text("same")
    (job.source / "run.txt").write_text("same")
    real = transfer._copy_file

    def one_case(source: str, staging: str, file: Any, progress: Any) -> Any:
        copied = real(source, staging, file, progress)
        if file.name == "run.txt":  # (As a drive that ignores capitals: one file for both.)
            os.remove(os.path.join(staging, "Run.txt"))
        return copied
    read = transfer.read_back
    monkeypatch.setattr(transfer, "_copy_file", one_case)
    monkeypatch.setattr(transfer, "read_back", lambda folder, entry, progress: (True, True) if entry.name == "Run.txt"
                        else read(folder, entry, progress))
    with pytest.raises(TransferError, match="ignores capitals"):
        job.run()
    assert not job.target.exists()


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="needs a file system that tells capitals apart")
def test_names_that_differ_in_capitals_are_never_taken_for_a_bad_drive(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    """The destination ignores capitals: the second of the two stops the copy, and the first one's copy stays."""
    (job.source / "Run.txt").write_text("one")
    (job.source / "run.txt").write_text("two")
    there = os.path.lexists

    def ignores_capitals(path: Any) -> bool:
        folder, name = os.path.split(str(path))
        return there(path) or folder == str(job.staging) and any(
            name.lower() == other.lower() for other in os.listdir(folder))
    monkeypatch.setattr(os.path, "lexists", ignores_capitals)
    for _ in range(2):  # (Resume says it again, not something else.)
        with pytest.raises(TransferError, match="can't hold run.txt beside another name"):
            job.run()
        assert (job.staging / "Run.txt").read_text() == "one" and not (job.staging / "run.txt").exists()
    monkeypatch.undo()
    job.run()  # (On a drive that tells them apart.)
    assert (job.target / "Run.txt").read_text() == "one" and (job.target / "run.txt").read_text() == "two"


def test_a_drive_that_spells_accents_its_own_way_keeps_what_is_copied(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    """HFS+ lists "é" as two characters: Resume takes it for the same file, and deletes nothing it counts as copied."""
    import unicodedata
    with pytest.raises(Crash):
        job.run(crash_at("copied"))
    walk = os.walk

    def apart(top: Any, *args: Any, **kwargs: Any) -> Any:
        for folder, folders, names in walk(top, *args, **kwargs):
            yield folder, folders, [unicodedata.normalize("NFD", name) for name in names]
    removed: list[str] = []
    monkeypatch.setattr(os, "walk", apart)
    monkeypatch.setattr(os, "remove", lambda path: removed.append(str(path)))
    job.run(lambda point: monkeypatch.undo() if point == "copied" else None)
    assert not removed
    job.check_copied()


def test_dates_a_drive_rounds_are_said_and_ones_it_drops_refused(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.utime

    def rounded(path: Any, *args: Any, ns: tuple[int, int] = (0, 0), **kwargs: Any) -> None:
        real(path, ns=(ns[0], ns[1] // 2_000_000_000 * 2_000_000_000))  # (FAT.)
    monkeypatch.setattr(os, "utime", rounded)
    assert not job.run().dates_exact
    monkeypatch.setattr(os, "utime", lambda *args, **kwargs: None)
    other = records.new("copy", str(job.source), str(job.drive / "second"))
    with pytest.raises(TransferError, match="doesn't keep files' dates"):
        transfer.run(other, job.app, job.send)


def test_a_file_still_being_written_is_refused(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 5.0)
    os.utime(job.source / "notes" / "log é.txt", ns=(RAW_NS, RAW_NS))
    os.utime(job.source / "zero.txt", ns=(RAW_NS, RAW_NS))
    (job.source / "d6.txt").write_text("now")
    with pytest.raises(TransferError, match="d6.txt is still being written"):
        job.run()
    assert os.listdir(job.drive) == []


def test_check_says_what_it_would_be_and_writes_nothing(job: Job) -> None:
    transfer.check(str(job.source), str(job.target), job.send)
    [event] = [event for event in job.events if event["kind"] == "transfer_checked"]
    assert (event["problem"], event["files"], event["folders"], event["skipped"]) == ("", len(job.before), 2, 1)
    assert event["newest"] in ("zero.txt", "notes/log é.txt") and 0 <= event["newest_age"] < 600
    assert os.listdir(job.drive) == [] and event["free"] > event["bytes"]
    job.check_source()


def test_places_a_copy_cant_go(job: Job, tmp_path: Path) -> None:
    source = str(job.source)
    assert "inside the folder" in transfer.place_problem(source, str(job.source / "notes" / "copy"))
    assert "inside the folder" in transfer.place_problem(source, str(job.source / "copy"))
    assert "already exists" in transfer.place_problem(source, source)
    assert "isn't there" in transfer.place_problem(source, str(tmp_path / "no" / "run"))
    assert "full folder path" in transfer.place_problem(source, "run")
    for name in ("a:b", "run ", "run.", "what?"):
        assert "isn't a folder name" in transfer.place_problem(source, f"{job.drive}{os.sep}{name}")
    for name in (f"..{os.sep}x", f"x{os.sep}", f".{os.sep}x", f"x{os.sep}..{os.sep}y"):
        assert "without / or .." in transfer.place_problem(source, f"{job.drive}{os.sep}{name}")
    assert transfer.place_problem(source, str(job.drive / "run 42 é")) == ""


def test_too_little_space_is_said_before_anything_is_written(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda path: type("Usage", (), {"free": 1000})())
    with pytest.raises(TransferError, match="Not enough space there"):
        job.run()
    transfer.check(str(job.source), str(job.target), job.send)
    assert "Not enough space" in job.events[-1]["problem"]


def test_a_finished_copy_can_be_checked_again(job: Job) -> None:
    job.run()
    first = job.saved()
    assert transfer.recheck(first, job.app, job.send).verified_at >= first.verified_at
    (job.target / "d2.txt").write_bytes(b"rot")
    (job.target / "d4.txt").unlink()
    record = transfer.recheck(job.saved(), job.app, job.send)
    assert "2 of" in record.error and "d2.txt" in record.error and "d4.txt" in record.error
    assert (job.target / "d2.txt").read_bytes() == b"rot"  # (Said, never repaired behind the user's back.)


def test_a_helper_killed_while_it_copies_leaves_a_copy_to_resume(job: Job, tmp_path: Path) -> None:
    """The real thing: the ``archive_copy`` helper process killed (as Cancel and quitting do), then run again."""
    gate = tmp_path / "gate"  # (Holds the helper at one file: ``infra._read_gate``.)
    gate.mkdir()
    for name in job.before:
        (gate / (name.rpartition("/")[2] + ".go")).touch()
    held = gate / "d4.txt.go"
    held.unlink()
    request = json.dumps({"operation": "archive_copy", "action": "run", "path": str(job.source), "app_dir": job.app,
                          "record": job.record.__dict__ | {"extra": {}}}) + "\n"
    command = [sys.executable, "-m", "helab.io_helper"]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "HELAB_TEST_READ_GATE": str(gate)}
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(request)
    process.stdin.close()
    mark = job.staging / transfer.mark_name(job.record.id)
    end = time.monotonic() + 60
    while not (mark.exists() and '"d3.txt"' in mark.read_text()):
        assert process.poll() is None and time.monotonic() < end
        time.sleep(0.02)
    process.kill()
    process.wait()
    process.stdout.close()
    job.check_source()
    assert not job.target.exists() and (job.staging / "d3.txt").exists() and not (job.staging / "d4.txt").exists()
    held.touch()
    done = subprocess.run(command, input=request, capture_output=True, text=True, env=env, timeout=120)
    assert json.loads(done.stdout.splitlines()[-1]) == {"kind": "done"}, done.stdout[-2000:]
    job.check_copied()


def test_every_source_read_is_traced(job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setattr(infra, "TRACE", str(trace))
    monkeypatch.setattr(infra, "_trace_fd", None)
    job.run()
    assert infra._trace_fd is not None
    os.close(infra._trace_fd)
    monkeypatch.setattr(infra, "_trace_fd", None)
    read = {json.loads(line)["path"] for line in trace.read_text().splitlines() if json.loads(line)["op"] == "read"}
    assert read == {os.path.join(str(job.source), *name.split("/")) for name in job.before}


# The parts

def test_an_index_reads_back_and_says_when_it_is_damaged() -> None:
    files = (manifest.FileEntry("d1.txt", 3, RAW_NS, "a" * 64), manifest.FileEntry("notes/x", 1, 5, "b" * 64),
             manifest.FileEntry("d_txy_forc1.txt", 2, 7, "c" * 64))
    index = manifest.Manifest("r", "2026-12-23T00:00:00Z", "0", "run_042", files, ("notes",))
    assert manifest.Manifest.from_json(index.to_json()) == index
    assert index.summary() == {"raw": {"count": 1, "bytes": 3}, "other": {"count": 1, "bytes": 1},
                               "txy": {"count": 1, "bytes": 2}}
    assert (files[0].shot, files[1].shot, files[2].kind) == (1, None, "txy")
    value = json.loads(index.to_json())
    for change in ({"version": 2}, {"helab": "root"}, {"content_id": "sha256:0"}, {"files": 3}):
        with pytest.raises(manifest.ManifestError):
            manifest.Manifest.from_json(json.dumps(value | change))


def test_a_content_id_is_the_files_not_their_dates_order_or_accents() -> None:
    a = manifest.FileEntry("e\u0301.txt", 1, 1, "a" * 64)
    b = manifest.FileEntry("b.txt", 2, 2, "b" * 64)
    same = manifest.content_id([b, manifest.FileEntry("\u00e9.txt", 1, 99, "a" * 64)])
    assert manifest.content_id([a, b]) == same
    assert manifest.content_id([a, manifest.FileEntry("b.txt", 2, 2, "c" * 64)]) != same
    assert manifest.content_id([a]) != same


def test_records_are_kept_whole_and_unreadable_ones_left(tmp_path: Path) -> None:
    app = str(tmp_path)
    assert records.load_all(app) == []
    old, new = records.new("copy", "/a", "/b"), records.new("move", "/c", "/d")
    records.save(app, old)
    saved = records.save(app, new, step="copied", files=3)
    assert saved.updated_at >= new.updated_at
    broken = Path(records.folder(app)) / ("f" * 32 + ".json")
    broken.write_text("{")
    assert {record.id for record in records.load_all(app)} == {old.id, new.id} and broken.exists()
    text = (Path(records.folder(app)) / f"{new.id}.json").read_text()
    later = json.loads(text) | {"later": [1]}
    assert records.parse(json.dumps(later)).extra == {"later": [1]}
    records.save(app, records.parse(json.dumps(later)))
    assert json.loads((Path(records.folder(app)) / f"{new.id}.json").read_text())["later"] == [1]
    records.forget(app, new.id)
    assert [record.id for record in records.load_all(app)] == [old.id]
    with pytest.raises(ValueError):
        records.load(app, "../../etc/passwd")


@pytest.mark.parametrize("size", [0, 1, 4095, 4096, 4097, diskio.BLOCK, diskio.BLOCK + 5])
def test_a_file_read_from_its_disk_is_the_file(tmp_path: Path, size: int) -> None:
    data = os.urandom(size)
    path = tmp_path / "file"
    with open(path, "wb") as stream:
        stream.write(data)
        diskio.written(stream)
    with diskio.DiskFile(str(path)) as disk:
        assert disk.size == size
        assert b"".join(iter(lambda: disk.read(100_000), b"")) == data
        disk.seek(-3 if size > 3 else 0, os.SEEK_END)
        assert disk.read(10) == (data[-3:] if size > 3 else b"")
        disk.seek(size // 2)
        assert disk.read(5) == data[size // 2:size // 2 + 5]
        if sys.platform in ("linux", "darwin", "win32"):
            assert disk.uncached
    path.unlink()  # (Closed: Windows deletes it.)
    with pytest.raises(FileNotFoundError):
        diskio.DiskFile(str(path))


def test_time_is_not_a_copys_authority(job: Job) -> None:
    """A source dated in the future (another computer's clock) copies, its dates kept."""
    ahead = time.time_ns() + 3_600_000_000_000
    ahead -= ahead % 100
    os.utime(job.source / "d1.txt", ns=(ahead, ahead))
    job.before = contents(job.source)
    job.run()
    job.check_copied()


@pytest.mark.parametrize("ahead", [30.0, 3600.0])
def test_a_file_dated_in_the_future_is_never_read(job: Job, monkeypatch: pytest.MonkeyPatch, ahead: float) -> None:
    """An acquisition computer whose clock is ahead: HeLab can't tell whether its newest file is still being written."""
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 5.0)
    for file in job.source.rglob("*.txt"):
        os.utime(file, ns=(RAW_NS, RAW_NS))
    then = time.time() + ahead
    os.utime(job.source / "d6.txt", (then, then))
    monkeypatch.setattr(transfer, "_copy_file", lambda *args: pytest.fail("read"))
    with pytest.raises(TransferError, match="d6.txt is dated .* ahead of this computer's clock"):
        job.run()
    transfer.check(str(job.source), str(job.target), job.send)
    assert "ahead of this computer's clock" in job.events[-1]["problem"] and os.listdir(job.drive) == []


@pytest.mark.parametrize("point", ["making", "marked"])
def test_a_stop_while_the_unfinished_copys_folder_is_made_leaves_nothing_in_the_way(job: Job, point: str) -> None:
    with pytest.raises(Crash):
        job.run(crash_at(point))
    assert os.listdir(job.drive) == [transfer.mark_name(job.record.id)] and not job.staging.exists()
    other = records.new("copy", str(job.source), str(job.target))  # (Another copy to the same place isn't held up.)
    shutil.rmtree(transfer.run(other, job.app, job.send).target)
    job.run()
    job.check_copied()


def test_two_writers_of_one_record_never_mix_and_leave_nothing(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    record, app_dir = records.save(job.app, job.record), job.app
    replace_file = os.replace
    wrote: list[bool] = []

    def slow(old: str, new: str) -> None:
        if not wrote:  # (Another process writes the same record between this one's file and its rename.)
            wrote.append(True)
            records.save(app_dir, record, error="the other's")
        replace_file(old, new)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", slow)
        records.save(app_dir, record, error="this one's")
    assert records.load(app_dir, record.id).error == "this one's"

    def refuse(old: str, new: str) -> None:
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", refuse)
        with pytest.raises(OSError):
            records.save(app_dir, record, error="third")
    assert records.load(app_dir, record.id).error == "this one's"
    assert os.listdir(records.folder(app_dir)) == [f"{record.id}.json"]
    (Path(records.folder(app_dir)) / f"{record.id}.json.half.tmp").write_text("{")
    records.forget(app_dir, record.id)
    assert os.listdir(records.folder(app_dir)) == []


def test_discard_removes_a_folder_that_never_got_its_mark(job: Job) -> None:
    with pytest.raises(Crash):
        job.run(crash_at("making"))
    transfer.discard(job.saved(), job.app, job.send)
    assert os.listdir(job.drive) == []


def test_a_full_disk_while_the_mark_is_made_can_be_resumed(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    real = diskio.rename_new

    def full(old: str, new: str) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), new)
    monkeypatch.setattr(diskio, "rename_new", full)
    with pytest.raises(TransferError):
        job.run()
    monkeypatch.setattr(diskio, "rename_new", real)
    job.run()
    job.check_copied()


@pytest.mark.parametrize("file_first", [True, False])
def test_a_file_that_became_a_folder_or_a_folder_a_file_is_resumed(job: Job, file_first: bool) -> None:
    thing = job.source / "extra"
    if file_first:
        thing.write_text("a file")
    else:
        thing.mkdir()
        (thing / "inside.txt").write_text("in a folder")
    with pytest.raises(Crash):
        job.run(crash_at("copied"))
    if file_first:
        thing.unlink()
        thing.mkdir()
        (thing / "inside.txt").write_text("in a folder")
    else:
        shutil.rmtree(thing)
        thing.write_text("a file")
    job.before, job.source_names = contents(job.source), everything(job.source)
    job.run()
    job.check_copied()


def test_resume_counts_the_space_of_the_file_it_copies_again(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk just large enough for the run, stopped with most of its last file written."""
    with pytest.raises(Crash):
        job.run(crash_at("file", after=len(job.before) - 1))
    [last] = [name for name in job.before if not (job.staging / name).exists()]
    (job.staging / last).write_bytes(b"x" * ((job.source / last).stat().st_size - 10))
    room = sum((job.source / name).stat().st_size for name in job.before)

    def usage(path: str) -> Any:
        return type("Usage", (), {"free": room - sum(file.stat().st_size for file in job.staging.rglob("*.txt"))})()
    monkeypatch.setattr(shutil, "disk_usage", usage)
    job.run()
    job.check_copied()


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="needs a file system that tells capitals apart")
def test_empty_folders_the_destination_takes_for_the_same_are_noticed(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    (job.source / "Calibration").mkdir()
    (job.source / "calibration").mkdir()
    real = os.makedirs

    def one_case(path: Any, *args: Any, **kwargs: Any) -> None:
        real(str(path).replace("calibration", "Calibration"), *args, **kwargs)
    monkeypatch.setattr(os, "makedirs", one_case)
    with pytest.raises(TransferError, match="can't hold calibration/ beside"):
        job.run()
    assert not job.target.exists()


@pytest.mark.parametrize("content", [None, "mine"])
def test_a_folder_made_there_at_the_last_moment_is_never_replaced(job: Job, monkeypatch: pytest.MonkeyPatch,
                                                                  content: str | None) -> None:
    """After HeLab looked and before it renamed: macOS and Linux would put the copy in place of an empty folder."""
    real = diskio.rename_new

    def late(old: str, new: str) -> None:
        if new == str(job.target):
            job.target.mkdir()
            if content:
                (job.target / "keep.txt").write_text(content)
        real(old, new)
    monkeypatch.setattr(diskio, "rename_new", late)
    with pytest.raises(TransferError, match="made there meanwhile"):
        job.run()
    assert everything(job.target) == (["keep.txt"] if content else []) and job.staging.is_dir()
    shutil.rmtree(job.target)
    monkeypatch.setattr(diskio, "rename_new", real)
    job.run()
    job.check_copied()


@pytest.mark.parametrize("plain", [False, True])
def test_a_rename_never_replaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain: bool) -> None:
    if plain:  # (A disk or an OS that has no such rename.)
        import ctypes
        monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: object())
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    with pytest.raises(FileExistsError):
        diskio.rename_new(str(old), str(new))
    assert old.is_dir() and new.is_dir()
    new.rmdir()
    diskio.rename_new(str(old), str(new))
    assert new.is_dir() and not old.exists()
    file, taken = tmp_path / "file", tmp_path / "taken"
    file.write_text("1")
    taken.write_text("2")
    with pytest.raises(OSError):
        diskio.rename_new(str(file), str(taken))
    assert (file.read_text(), taken.read_text()) == ("1", "2")


def test_check_again_says_a_changed_date_and_an_added_shot_apart_from_the_contents(job: Job) -> None:
    job.run()
    raw = job.target / "d2.txt"
    os.utime(raw, ns=(RAW_NS + 10**10, RAW_NS + 10**10))
    record = transfer.recheck(job.saved(), job.app, job.send)
    assert not record.error and "1 file changed its date since (d2.txt)" in record.drift and "shot's time" in record.drift
    os.utime(raw, ns=(RAW_NS + 2000, RAW_NS + 2000))
    (job.target / ".DS_Store").write_bytes(b"finder")  # (System files are no part of a run.)
    assert transfer.recheck(job.saved(), job.app, job.send).drift == ""
    shutil.copy2(job.target / "d1.txt", job.target / "d7.txt")
    record = transfer.recheck(job.saved(), job.app, job.send)
    assert not record.error and record.drift == "1 file was added since (d7.txt)"
    assert records.load(job.app, record.id).drift == record.drift
    job.check_source()


def test_a_coarse_drives_dates_are_no_drift(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.utime
    monkeypatch.setattr(os, "utime", lambda path, *args, ns=(0, 0), **kwargs: real(
        path, ns=(ns[0], ns[1] // 2_000_000_000 * 2_000_000_000)))
    assert not job.run().dates_exact and transfer.recheck(job.saved(), job.app, job.send).drift == ""
    real(job.target / "d3.txt", ns=(RAW_NS + 10**10, RAW_NS + 10**10))
    assert "d3.txt" in transfer.recheck(job.saved(), job.app, job.send).drift

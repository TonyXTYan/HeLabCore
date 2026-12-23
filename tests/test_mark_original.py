"""Marking an original as deletable (``transfer.mark``): renamed only after its copies are read back whole and it is still
what was copied; never deleted, never over another folder. Everything is in the tests' temp folder."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import shutil
import sys
from typing import Any, Callable

import pytest
from PyQt6.QtWidgets import QLabel
from pytestqt.qtbot import QtBot

from helab.archive import diskio, records
from helab.archive.records import Record
from helab.io_ops import transfer
from helab.io_ops.transfer import TransferError
from helab.utils.settings_defaults import COPIES_NEEDED_SETTING
from helab.utils.settings_store import app_settings
from helab.utils.io_service import IORequest
from helab.views.CopiesWindow import CopiesWindow, MarkDialog
from helab.views.folder_copies import Job as AppJob, copies_needed

from test_folder_copies import App, app, still, told  # noqa: F401  (The fixtures.)
from test_transfer import Job, contents, everything

SUFFIX = " (deletable)"


@pytest.fixture
def job(tmp_path: Path) -> Job:
    found = Job(tmp_path)
    found.run()
    return found


def mark(job: Job, needed: int = 1, suffix: str = SUFFIX) -> Record:
    return transfer.mark(job.saved(), job.app, suffix, needed, job.send)


def another(job: Job, kind: Any = "copy", name: str = "second") -> Record:
    """One more copy, or zip, of the run."""
    options = {"compression": "deflate:1", "kinds": ["raw", "txy", "helab_txy", "other"]}
    record = records.new(kind, str(job.source), str(job.drive / name), options if kind == "pack" else {})
    return transfer.run(record, job.app, job.send)


def marked(job: Job) -> Path:
    return job.source.with_name(job.source.name + SUFFIX)


def test_the_original_is_renamed_whole_and_gets_its_name_back(job: Job) -> None:
    record = mark(job)
    assert not job.source.exists() and contents(marked(job)) == job.before
    assert everything(marked(job)) == job.source_names  # (Its system files too: nothing is deleted.)
    assert record.original == str(marked(job)) == job.saved().original and contents(job.target) == job.before
    transfer.unmark(job.saved(), job.app, job.send)
    job.check_source()
    assert not job.saved().original and not marked(job).exists()
    with pytest.raises(TransferError, match="isn't marked"):
        transfer.unmark(job.saved(), job.app, job.send)


def gone_bad(job: Job) -> None:
    (job.target / "d3.txt").write_bytes(b"rot")


def gone(job: Job) -> None:
    shutil.rmtree(job.target)


def changed(job: Job) -> None:
    (job.source / "d3.txt").write_text("new")


def corrected(job: Job) -> None:
    """One byte changed in place, with the file's size and date as they were: only reading it shows it."""
    file = job.source / "d3.txt"
    was, content = file.stat(), bytearray(file.read_bytes())
    content[0] ^= 1
    file.write_bytes(content)
    os.utime(file, ns=(was.st_atime_ns, was.st_mtime_ns))
    assert (file.stat().st_size, file.stat().st_mtime_ns) == (was.st_size, was.st_mtime_ns)


def shot_added_to_the_copy(job: Job) -> None:
    (job.target / "d98.txt").write_text("another shot")


def added(job: Job) -> None:
    (job.source / "d99.txt").write_text("new")


def folder_added(job: Job) -> None:
    (job.source / "later").mkdir()


def removed(job: Job) -> None:
    (job.source / "d3.txt").unlink()


def name_taken(job: Job) -> None:
    marked(job).mkdir()


@pytest.mark.parametrize("damage, words", [
    (gone_bad, "can't be read back whole"), (gone, "can't be read back whole"), (changed, "isn't what was copied any more"),
    (added, "such as d99.txt"), (folder_added, "a folder that wasn't copied"), (removed, "such as d3.txt"),
    (name_taken, "already exists"), (corrected, "d3.txt no longer holds what was copied"),
    (shot_added_to_the_copy, "shots the original doesn't have")])
def test_anything_amiss_leaves_the_original_as_it_is(job: Job, damage: Callable[[Job], None], words: str) -> None:
    damage(job)
    before, names = contents(job.source), everything(job.source)
    with pytest.raises(TransferError, match=words):
        mark(job)
    assert contents(job.source) == before and everything(job.source) == names and not job.saved().original


def test_as_many_copies_as_asked_for_each_read_now(job: Job) -> None:
    with pytest.raises(TransferError, match="2 checked copies are needed and 1 was found"):
        mark(job, needed=2)
    second = another(job)
    shutil.rmtree(second.target)  # (Its record says it was checked: it is read now, and isn't there.)
    with pytest.raises(TransferError, match="second can't be read back whole now"):
        mark(job, needed=2)
    third = another(job, "pack", "third.zip")
    assert Path(third.target).exists()
    assert mark(job, needed=2).original
    transfer.unmark(job.saved(), job.app, job.send)
    assert transfer.mark(records.load(job.app, third.id), job.app, SUFFIX, 0, job.send).original  # (Never fewer than 1.)


def test_a_copy_whose_shot_times_changed_never_counts(job: Job) -> None:
    """Its bytes are the run's, but a raw file's date is its shot's time, which only the original would still have."""
    second = another(job)
    os.utime(Path(second.target) / "d2.txt", ns=(10**18, 10**18))
    with pytest.raises(TransferError, match="1 was found.*second has other dates than the original"):
        mark(job, needed=2)
    os.utime(job.target / "d2.txt", ns=(10**18, 10**18))
    with pytest.raises(TransferError, match="has other dates than the original"):
        mark(job)
    job.check_source()


def test_a_copy_made_when_the_run_had_other_dates_never_counts(job: Job) -> None:
    """The same bytes, and the copy is as it was made; but it was made from a folder with other shot times."""
    file = job.source / "d2.txt"
    was = file.stat()
    os.utime(file, ns=(was.st_atime_ns, was.st_mtime_ns - 3600 * 10**9))
    second = another(job)
    os.utime(file, ns=(was.st_atime_ns, was.st_mtime_ns))
    assert second.content_id == job.saved().content_id and second.counts
    with pytest.raises(TransferError, match="1 was found.*second has other dates than the original"):
        mark(job, needed=2)
    assert not job.saved().original
    job.check_source()


def test_an_original_changed_while_it_is_read_stays(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    read = transfer.read_back

    def write_behind(folder: str, entry: Any, progress: Any) -> tuple[bool, bool]:
        found = read(folder, entry, progress)
        if folder == str(job.source) and entry.name == "d3.txt":
            (job.source / "d3.txt").write_text("written behind the check")
        return found
    monkeypatch.setattr(transfer, "read_back", write_behind)
    with pytest.raises(TransferError, match="changed while they were read"):
        mark(job)
    assert job.source.exists() and not marked(job).exists()


def test_an_original_that_cant_be_read_stays(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    read = transfer.read_back

    def refuse(folder: str, entry: Any, progress: Any) -> tuple[bool, bool]:
        if folder == str(job.source):
            raise PermissionError(13, "Permission denied")
        return read(folder, entry, progress)
    monkeypatch.setattr(transfer, "read_back", refuse)
    with pytest.raises(TransferError, match="can't be read whole now"):
        mark(job)
    job.check_source()


def test_a_file_added_to_a_copy_doesnt_stop_it_counting(job: Job) -> None:
    (job.target / "analysis notes.txt").write_text("mine")
    assert mark(job).original


def test_a_zip_without_every_kind_of_file_never_counts(job: Job) -> None:
    part = records.new("pack", str(job.source), str(job.drive / "raw.zip"), {"compression": "store", "kinds": ["raw"]})
    part = transfer.run(part, job.app, job.send)
    with pytest.raises(TransferError, match="whole folder"):
        transfer.mark(part, job.app, SUFFIX, 1, job.send)
    with pytest.raises(TransferError, match="1 was found"):
        mark(job, needed=2)


class Stopped(BaseException):
    """The helper killed: nothing after it runs."""


def stop_at(monkeypatch: pytest.MonkeyPatch, step: int, error: BaseException) -> list[str]:
    """Raise ``error`` at the ``step``-th write of a record or rename of the original (even: before it, odd: after it)."""
    done: list[str] = []
    save, rename = records.save, diskio.rename_new

    def stopping(name: str, act: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(*args: Any, **more: Any) -> Any:
            if name == "save" and "original" not in more:
                return act(*args, **more)  # (A recheck's.)
            if len(done) * 2 == step:
                done.append(f"before {name}")
                raise error
            found = act(*args, **more)
            done.append(name)
            if len(done) * 2 - 1 == step:
                raise error
            return found
        return wrapped
    monkeypatch.setattr(records, "save", stopping("save", save))
    monkeypatch.setattr(diskio, "rename_new", stopping("rename", rename))
    return done


@pytest.fixture
def three(job: Job) -> list[str]:
    """Two copies and a zip of one run: their ids."""
    return [job.record.id, another(job).id, another(job, "pack", "third.zip").id]


def originals(job: Job) -> set[str]:
    return {record.original for record in records.load_all(job.app)}


@pytest.mark.parametrize("undone_by", [0, 1, 2])
@pytest.mark.parametrize("marked_by", [0, 1, 2])
def test_any_copy_gives_the_name_back(job: Job, three: list[str], marked_by: int, undone_by: int) -> None:
    for _ in range(2):  # (And it can be marked again.)
        transfer.mark(records.load(job.app, three[marked_by]), job.app, SUFFIX, 3, job.send)
        assert originals(job) == {str(marked(job))} and not job.source.exists() and contents(marked(job)) == job.before
        transfer.unmark(records.load(job.app, three[undone_by]), job.app, job.send)
        assert originals(job) == {""} and not marked(job).exists() and everything(job.source) == job.source_names
        job.check_source()


@pytest.mark.parametrize("error", [Stopped(), OSError(28, "No space left on device")], ids=["killed", "disk full"])
@pytest.mark.parametrize("undoing", [False, True], ids=["mark", "undo"])
def test_wherever_it_stops_the_name_and_files_come_back(
        job: Job, three: list[str], monkeypatch: pytest.MonkeyPatch, undoing: bool, error: BaseException) -> None:
    """Stopped before and after each write of a record and the rename: the folder is always whole under one of its two
    names, the records say which, and Undo mark from any copy that says it is marked gives it its own name back."""
    steps = 0
    for step in range(20):
        if undoing:
            transfer.mark(records.load(job.app, three[0]), job.app, SUFFIX, 3, job.send)
        with monkeypatch.context() as patch:
            done = stop_at(patch, step, error)
            try:
                if undoing:
                    transfer.unmark(records.load(job.app, three[1]), job.app, job.send)
                else:
                    transfer.mark(records.load(job.app, three[0]), job.app, SUFFIX, 3, job.send)
                stopped = False
            except (Stopped, TransferError):
                stopped = True
        assert job.source.exists() != marked(job).exists(), done
        here = job.source if job.source.exists() else marked(job)
        assert contents(here) == job.before and everything(here) == job.source_names, done
        naming = [task for task in three if records.load(job.app, task).original]
        assert here == job.source or naming, done  # (The new name is never on the disk alone.)
        assert originals(job) <= {"", str(marked(job))}
        if naming:
            transfer.unmark(records.load(job.app, naming[step % len(naming)]), job.app, job.send)
        assert originals(job) == {""}
        job.check_source()
        steps += stopped
        if not stopped and len(done) < step // 2:
            break
    assert steps >= 7  # (Three records and the rename, before and after each; a rename that says it failed but didn't goes on.)


def through_another_path(job: Job, monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """``folder`` by a path that only the disk knows to be the same, as a share connected twice has."""
    other = folder.parent.with_name(folder.parent.name + "-1")
    other.symlink_to(folder.parent, target_is_directory=True)
    monkeypatch.setattr(os.path, "realpath", lambda path, **_: os.path.abspath(path))
    return other / folder.name


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right there")
@pytest.mark.parametrize("same_seen", [True, False])
def test_the_original_by_another_path_is_no_copy_of_itself(job: Job, monkeypatch: pytest.MonkeyPatch, same_seen: bool) -> None:
    """A run copied to a share, and from the share, by its other path, to a third drive: marking the share's one must not
    count the share's own files, nor the first drive's folder stand in for a copy that isn't there any more."""
    alias = through_another_path(job, monkeypatch, job.target)
    job.drive.with_name("usb").mkdir()
    third = transfer.run(records.new("copy", str(alias), str(job.drive.with_name("usb") / "run_042")), job.app, job.send)
    before = contents(job.target)
    if not same_seen:  # (The disk doesn't say so: then the rename shows it.)
        monkeypatch.setattr(transfer, "_same_files", lambda *_: False)
    with pytest.raises(TransferError, match="by another path" if same_seen else "went away as the original was renamed"):
        transfer.mark(third, job.app, SUFFIX, 2, job.send)
    assert contents(job.target) == before and not marked_beside(job.target).exists() and originals(job) == {""}
    assert transfer.mark(third, job.app, SUFFIX, 1, job.send).original  # (One other copy there is.)


def marked_beside(folder: Path) -> Path:
    return folder.with_name(folder.name + SUFFIX)


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right there")
def test_one_copy_by_two_paths_counts_once(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    alias = through_another_path(job, monkeypatch, job.target)
    twin = replace(job.saved(), id="f" * 32, target=str(alias))
    records.save(job.app, twin)
    records.save_manifest(job.app, twin.id, records.load_manifest(job.app, job.record.id))
    with pytest.raises(TransferError, match="1 was found.*seems to be .*, by another path"):
        mark(job, needed=2)
    another(job)
    assert mark(job, needed=2).original


@pytest.mark.parametrize("step, counts", [(2 * 10**9, False), (10**7, True), (100, True)])
def test_a_drive_that_rounds_shot_times_to_seconds_never_counts(job: Job, monkeypatch: pytest.MonkeyPatch, step: int,
                                                                counts: bool) -> None:
    """FAT32's 2 s aren't the shots' times; exFAT's 10 ms and NTFS's 0.1 µs are. A zip keeps them on any drive."""
    for file in job.source.rglob("*"):
        if file.is_file():
            os.utime(file, ns=(10**18, file.stat().st_mtime_ns // 10**9 * 10**9 + 987_654_321))
    before = {file.name: file.stat().st_mtime_ns for file in job.source.iterdir()}
    real = os.utime
    with monkeypatch.context() as patch:
        patch.setattr(os, "utime", lambda path, *args, ns=(0, 0), **more: real(path, ns=(ns[0], ns[1] // step * step), **more))
        rounded = another(job, name="rounded")
        zipped = another(job, "pack", "rounded.zip")
    assert rounded.counts is counts and rounded.dates_coarse is not counts and zipped.counts
    assert transfer.recheck(rounded, job.app, job.send).counts is counts
    if counts:
        assert transfer.mark(rounded, job.app, SUFFIX, 1, job.send).original
    else:
        with pytest.raises(TransferError, match="rounds files' dates.*a zip there"):
            transfer.mark(rounded, job.app, SUFFIX, 1, job.send)
        assert transfer.mark(zipped, job.app, SUFFIX, 1, job.send).original
    assert {file.name: file.stat().st_mtime_ns for file in marked(job).iterdir()} == before


@pytest.mark.parametrize("renamed", [False, True])
def test_a_drive_that_goes_as_the_original_is_renamed(job: Job, three: list[str], monkeypatch: pytest.MonkeyPatch,
                                                      renamed: bool) -> None:
    away, rename = job.source.parent.with_name("unplugged"), diskio.rename_new

    def unplug(old: str, new: str) -> None:
        if renamed:
            rename(old, new)
        job.source.parent.rename(away)
        raise OSError(5, "Input/output error")
    with monkeypatch.context() as patch:
        patch.setattr(diskio, "rename_new", unplug)
        with pytest.raises(TransferError, match="is its drive connected"):
            mark(job, needed=3)
    assert originals(job) == {str(marked(job))}
    with pytest.raises(TransferError, match="connect it and try again"):
        transfer.unmark(records.load(job.app, three[1]), job.app, job.send)
    away.rename(job.source.parent)
    transfer.unmark(records.load(job.app, three[1]), job.app, job.send)
    assert originals(job) == {""}
    job.check_source()


def test_an_original_renamed_by_hand_is_noted_after_the_same_checks(job: Job, three: list[str]) -> None:
    job.source.rename(marked(job))
    (Path(records.load(job.app, three[1]).target) / "d2.txt").write_bytes(b"rot")
    with pytest.raises(TransferError, match="3 checked copies are needed and 2 were found"):
        mark(job, needed=3)
    assert originals(job) == {""}
    assert mark(job, needed=2).original == str(marked(job)) and originals(job) == {str(marked(job))}
    transfer.unmark(records.load(job.app, three[2]), job.app, job.send)
    job.check_source()


def test_a_marked_original_isnt_marked_again_under_its_new_name(job: Job) -> None:
    mark(job)
    of_marked = transfer.run(records.new("copy", str(marked(job)), str(job.drive / "of marked")), job.app, job.send)
    with pytest.raises(TransferError, match="marked as deletable already"):
        transfer.mark(of_marked, job.app, SUFFIX, 1, job.send)
    transfer.unmark(job.saved(), job.app, job.send)
    with pytest.raises(TransferError, match="isn't there"):
        transfer.mark(of_marked, job.app, SUFFIX, 1, job.send)
    job.check_source()


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right there")
def test_a_link_to_the_original_is_never_what_gets_marked(job: Job) -> None:
    moved = job.source.with_name("moved")
    job.source.rename(moved)
    job.source.symlink_to(moved, target_is_directory=True)
    with pytest.raises(TransferError, match="a link to one"):
        mark(job)
    assert job.source.is_symlink() and contents(moved) == job.before


def test_undo_says_where_things_are_when_it_cant(job: Job) -> None:
    mark(job)
    away = job.source.with_name("away")
    marked(job).rename(away)
    with pytest.raises(TransferError) as raised:
        transfer.unmark(job.saved(), job.app, job.send)
    assert str(marked(job)) in str(raised.value) and str(job.source) in str(raised.value) and job.saved().original
    away.rename(marked(job))
    transfer.unmark(job.saved(), job.app, job.send)
    job.check_source()


def test_a_name_that_cant_be_used_is_refused(job: Job) -> None:
    for suffix in ("", "  ", "/x", "a:b", "x."):
        with pytest.raises(TransferError, match="setting"):
            mark(job, suffix=suffix)
    transfer.unmark(mark(job), job.app, job.send)
    mark(job)
    job.source.mkdir()
    with pytest.raises(TransferError, match="exists again"):
        transfer.unmark(job.saved(), job.app, job.send)


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a folder that can't be written in")
def test_no_permission_leaves_it(job: Job) -> None:
    job.source.parent.chmod(0o555)
    try:
        with pytest.raises(TransferError, match="It is as it was"):
            mark(job)
    finally:
        job.source.parent.chmod(0o755)
    job.check_source()


# In the app

def test_two_copies_are_the_default() -> None:
    assert copies_needed() == 2


def test_the_other_copies_checks_stay_in_their_own_lines(app: App, qtbot: QtBot) -> None:  # noqa: F811
    for name in ("run_1", "second"):
        assert app.copies.start(str(app.source), str(app.drive / name)) == ""
        qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    first, second = (next(record for record in app.copies.records.values() if record.target.endswith(name))
                     for name in ("run_1", "second"))
    dialog = MarkDialog(app.copies, first)
    qtbot.addWidget(dialog)
    shown = "\n".join(label.text() for label in dialog.findChildren(QLabel))
    assert "2 of the 2 needed" in shown and first.target in shown and second.target in shown
    assert dialog.missing.isHidden() and "have checked copies on separate drives" in shown  # (Both are on one drive here.)
    (app.drive / "second" / "d2.txt").write_bytes(b"rot")
    assert app.copies.mark(first.id) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.source.exists() and "1 was found" in app.copies.said[first.id]
    assert app.copies.records[first.id].target == first.target and not app.copies.records[first.id].error
    assert app.copies.records[second.id].target == second.target and "d2.txt" in app.copies.records[second.id].error
    shutil.rmtree(app.drive / "second")
    assert app.copies.pack(str(app.source), str(app.drive / "run_1.zip"), "deflate:1", ["raw", "txy", "helab_txy", "other"]) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.copies.mark(first.id) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.copies.records[first.id].original and not app.source.exists()


def test_the_window_marks_an_original_and_undoes_it(app: App, qtbot: QtBot) -> None:  # noqa: F811
    app_settings().setValue(COPIES_NEEDED_SETTING, 1)
    assert app.copies.start(str(app.source), str(app.drive / "run_1")) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    window = CopiesWindow(app.copies)
    qtbot.addWidget(window)
    window.show_window(record.id)
    assert window.mark_button.isEnabled() and window.mark_button.text() == "Mark original…"
    window.ask_mark = lambda record: False
    window.mark_button.click()
    assert not app.copies.jobs and app.source.exists()
    window.ask_mark = lambda record: True
    window.mark_button.click()
    assert "being marked" in app.copies.copying(str(app.source))
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    renamed = app.source.with_name("run_1 (deletable)")
    assert renamed.exists() and not app.source.exists() and app.record().original == str(renamed)
    assert window.mark_button.text() == "Undo mark" and str(renamed) in window.details.text()
    window.mark_button.click()
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.source.exists() and not renamed.exists()
    # Damaged meanwhile: it says so, and the copy's own line isn't called failed for a changed original.
    (app.source / "d1.txt").write_text("new")
    window.mark_button.click()
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert "wasn't marked. The original isn't what was copied" in window.details.text() and not app.record().error


def test_the_name_is_typed_and_the_setting_asks_for_more_copies(app: App, qtbot: QtBot) -> None:  # noqa: F811
    assert app.copies.start(str(app.source), str(app.drive / "run_1")) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    dialog = MarkDialog(app.copies, record)  # (Two are asked for, and it says which one there is.)
    qtbot.addWidget(dialog)
    shown = "\n".join(label.text() for label in dialog.findChildren(QLabel))
    assert "1 of the 2 needed" in shown and record.target in shown and "Not yet: 2 checked copies are needed" in shown
    dialog.typed.setText("run_1")
    assert not dialog.ok.isEnabled() and "2 checked copies are needed" in app.copies.mark(record.id)
    app_settings().setValue(COPIES_NEEDED_SETTING, 0)  # (Never fewer than 1.)
    dialog = MarkDialog(app.copies, record)
    qtbot.addWidget(dialog)
    for text, ready in (("", False), ("run", False), ("run_1", True)):
        dialog.typed.setText(text)
        assert dialog.ok.isEnabled() == ready
    assert app.copies.copies_short(record) == ""


def test_two_copies_in_the_app_share_the_mark_and_either_undoes_it(app: App, qtbot: QtBot) -> None:  # noqa: F811
    for name in ("run_1", "second"):
        assert app.copies.start(str(app.source), str(app.drive / name)) == ""
        qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    first, second = (next(record.id for record in app.copies.records.values() if record.target.endswith(name))
                     for name in ("run_1", "second"))
    renamed = app.source.with_name("run_1 (deletable)")
    window = CopiesWindow(app.copies)
    qtbot.addWidget(window)
    asked: list[str] = []
    def refuse(record: Record) -> bool:
        asked.append(record.id)
        return False
    window.ask_forget = refuse
    for marks, undoes in ((first, second), (second, first)):
        assert app.copies.mark(marks) == ""
        for action in ("unmark", "forget", "recheck", "mark"):  # (Its line is read and written by the other's job.)
            assert "wait" in app.copies.refusal(undoes, action)
        qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
        assert renamed.exists() and not app.source.exists()
        assert {record.original for record in app.copies.records.values()} == {str(renamed)}
        window.show_window(undoes)
        assert window.mark_button.text() == "Undo mark" and window.mark_button.isEnabled()
        window.mark_button.click()
        assert "getting its name back" in app.copies.copying(str(renamed))
        qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
        assert app.source.exists() and not renamed.exists()
        assert {record.original for record in app.copies.records.values()} == {""}
    # Off the list, the other still undoes it; the last one that can asks first.
    assert app.copies.mark(first) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    window.show_window(first)
    window.forget_button.click()
    assert first not in app.copies.records and not asked
    window.show_window(second)
    window.forget_button.click()
    assert asked == [second] and second in app.copies.records
    window.mark_button.click()
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.source.exists() and not renamed.exists()


def test_a_helper_killed_while_marking_leaves_undo_to_press(app: App, qtbot: QtBot) -> None:  # noqa: F811
    app_settings().setValue(COPIES_NEEDED_SETTING, 1)
    assert app.copies.start(str(app.source), str(app.drive / "run_1")) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    app.copies.jobs[record.id] = AppJob("mark")
    app.source.rename(app.source.with_name("run_1 (deletable)"))
    records.save(app.copies.app_dir, record, original=str(app.source.with_name("run_1 (deletable)")))
    del app.copies.jobs[record.id]
    app.copies._ended(record.id, AppJob("mark"), "cancelled", "")  # (Killed: it never said what it had written.)
    window = CopiesWindow(app.copies)
    qtbot.addWidget(window)
    window.show_window(record.id)
    assert "Marking stopped partway. Undo mark gives" in window.details.text()
    assert window.mark_button.text() == "Undo mark"
    window.mark_button.click()
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.source.exists() and not app.record().original and "partway" not in window.details.text()


def test_undo_is_refused_while_live_or_a_conversion_uses_the_marked_folder(  # (As marking is.)
        app: App, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    assert app.copies.start(str(app.source), str(app.drive / "run_1")) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    app.copies.records[record.id] = replace(record, original="/marked")
    monkeypatch.setattr(app.copies, "in_use", lambda path: "Live is on" if path == "/marked" else "")
    assert app.copies.refusal(record.id, "unmark") == "Live is on"


def test_what_a_stopped_helper_wrote_last_is_read_once_it_is_gone(app: App, qtbot: QtBot) -> None:  # noqa: F811
    assert app.copies.start(str(app.source), str(app.drive / "run_1")) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    request = IORequest("owner", 0, str(app.source), "archive_copy", {}, 300.0)
    job = AppJob("mark", started=True)
    job.request = request
    app.copies._ended(record.id, job, "cancelled", "")
    assert not app.record().original and record.id not in app.copies.said
    renamed = str(app.source.with_name("run_1 (deletable)"))
    records.save(app.copies.app_dir, record, original=renamed)  # (It was still going when the cancel was said.)
    qtbot.wait(300)
    assert not app.record().original
    request.exited.set()
    qtbot.waitUntil(lambda: app.record().original == renamed, timeout=5_000)
    assert "Undo mark" in app.copies.said[record.id] and not app.copies._exits.isActive()

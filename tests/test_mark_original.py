"""Marking an original as deletable (``transfer.mark``): renamed only after its copies are read back whole and it is still
what was copied; never deleted, never over another folder. Everything is in the tests' temp folder."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
from typing import Any, Callable

import pytest
from PyQt6.QtWidgets import QLabel
from pytestqt.qtbot import QtBot

from helab.archive import records
from helab.archive.records import Record
from helab.io_ops import transfer
from helab.io_ops.transfer import TransferError
from helab.utils.settings_defaults import COPIES_NEEDED_SETTING
from helab.utils.settings_store import app_settings
from helab.views.CopiesWindow import CopiesWindow, MarkDialog
from helab.views.folder_copies import copies_needed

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
    with pytest.raises(TransferError, match="not readable now, .*second"):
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
    with pytest.raises(TransferError, match="1 was found.*with other dates or shots: .*second"):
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
    with pytest.raises(TransferError, match="1 was found.*with other dates or shots: .*second"):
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


def test_a_stop_after_the_rename_is_noted_the_next_time(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    rename = transfer._rename_original

    def stop(path: str, target: str) -> None:
        rename(path, target)
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(transfer, "_rename_original", stop)
        with pytest.raises(KeyboardInterrupt):
            mark(job)
    assert not job.saved().original and marked(job).exists()
    assert mark(job).original == str(marked(job))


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

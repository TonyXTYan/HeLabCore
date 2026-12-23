"""Marking an original as deletable (``transfer.mark``): renamed only after its copies are read back whole and it is still
what was copied; never deleted, never over another folder. Everything is in the tests' temp folder."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
from typing import Any, Callable

import pytest
from pytestqt.qtbot import QtBot

from helab.archive import records
from helab.archive.records import Record
from helab.io_ops import transfer
from helab.io_ops.transfer import TransferError
from helab.utils.settings_defaults import COPIES_NEEDED_SETTING
from helab.utils.settings_store import app_settings
from helab.views.CopiesWindow import CopiesWindow, MarkDialog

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
    (name_taken, "already exists")])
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
    with pytest.raises(TransferError, match="Not readable now: .*second"):
        mark(job, needed=2)
    third = another(job, "pack", "third.zip")
    assert Path(third.target).exists()
    assert mark(job, needed=2).original
    transfer.unmark(job.saved(), job.app, job.send)
    assert transfer.mark(records.load(job.app, third.id), job.app, SUFFIX, 0, job.send).original  # (Never fewer than 1.)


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

def test_the_window_marks_an_original_and_undoes_it(app: App, qtbot: QtBot) -> None:  # noqa: F811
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
    dialog = MarkDialog(app.copies, record)
    qtbot.addWidget(dialog)
    for text, ready in (("", False), ("run", False), ("run_1", True)):
        dialog.typed.setText(text)
        assert dialog.ok.isEnabled() == ready
    app_settings().setValue(COPIES_NEEDED_SETTING, 2)
    assert "2 checked copies are needed" in app.copies.refusal(record.id, "mark")
    app_settings().setValue(COPIES_NEEDED_SETTING, 0)
    assert app.copies.refusal(record.id, "mark") == ""

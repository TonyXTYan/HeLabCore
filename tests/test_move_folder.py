"""Move to…: a checked copy that HeLab's cached data then follows (``FolderCopies.move``, ``FolderCopies.follow``), with the
original left as it was. Real copies and compares run in real helpers, on synthetic runs in the tests' temp folder."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Iterator

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel
from pytestqt.qtbot import QtBot

from helab.archive import records
from helab.archive.records import Record
from helab.io_ops import transfer
from helab.utils import folder_cache
from helab.utils.folder_cache import FolderCache
from helab.utils.io_service import IOService
from helab.utils.settings_defaults import COPIES_NEEDED_SETTING, COPY_DESTINATION_SETTING
from helab.utils.settings_store import app_settings
from helab.views.CopiesWindow import CopiesWindow, CopyFolderDialog, MarkDialog, MoveFolderDialog
from helab.views.folder_copies import FolderCopies, cache_text

from test_folder_copies import told  # noqa: F401  (The fixture.)
from test_only_copies import Archive, make_marker
from test_raw_fill import done, fill
from test_repoint import converted_on_read, save_as_live, times_lost
from test_repoint_dialogs import outcome
from test_transfer import contents
from test_txy_loading import first, opened, run_load

pytestmark = pytest.mark.no_auto_data_root


class Moving:
    """A run HeLab has cached (a data root with a store-v4), the app's copies, and an archive drive with a data root."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, *, root: bool = True) -> None:
        self.tmp = tmp
        self.archive = Archive(tmp, "run")
        monkeypatch.setattr(folder_cache, "store_options", lambda: self.archive.options)
        self.run = self.archive.folders["run"]
        self.before = contents(self.run)
        self.drive = tmp / "archive drive"
        self.drive.mkdir()
        if root:
            make_marker(self.drive, self.archive.options)
        self.target = self.drive / "run_7"
        self.service = IOService()
        self.cache = FolderCache(self.service)
        self.copies = FolderCopies(self.cache, str(tmp / "app"))
        self.cache.folder_copies = self.copies

    def record(self) -> Record:
        [record] = self.copies.records.values()
        return record

    def cached(self, folder: Path) -> tuple[int, int]:
        """The TXY shots and raw layers the store has of a folder."""
        with opened(self.archive.options, folder) as store:
            layers = store.txy_layers(str(folder)).value or {}
            return sum(len(layer.entries) for layer in layers.values()), len(store.raw_rows(str(folder)).value or {})

    def moved(self, qtbot: QtBot) -> Record:
        assert self.copies.move(str(self.run), str(self.target)) == ""
        self.wait(qtbot)
        return self.record()

    def wait(self, qtbot: QtBot) -> None:
        qtbot.waitUntil(lambda: not self.copies.jobs, timeout=60_000)


@pytest.fixture
def moving(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Moving]:
    found = Moving(tmp_path, monkeypatch)
    yield found
    found.service.shutdown()


def test_the_cached_data_follows_the_checked_copy_and_the_original_stays(
        moving: Moving, qtbot: QtBot, tmp_path: Path, told: list[tuple[str, str]]) -> None:  # noqa: F811
    with opened(moving.archive.options, moving.archive.drive) as store:
        store.set_constants(str(moving.run), {"trap_axial": 40.0}, 5.0)
    record = moving.moved(qtbot)
    assert record.step == "placed" and record.kind == "move" and record.cache_at and not record.original
    assert contents(moving.run) == moving.before == contents(moving.target)
    assert moving.cached(moving.run) == (0, 0) and moving.cached(moving.target) == (2, 2)
    with opened(moving.archive.options, moving.target) as store:
        assert store.read_constants([str(moving.target)])[str(moving.target)].value
    loaded = first(run_load(moving.target, tmp_path, moving.archive.options), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0
    [(title, message)] = told
    assert title == "HeLab: folder moved, original kept" and "now belongs to the copy" in message
    assert "still there" in message
    # Another start of HeLab knows it too, and there is nothing left to follow.
    assert FolderCopies(moving.cache, moving.copies.app_dir).records[record.id].cache_note == record.cache_note
    assert moving.copies.refusal(record.id, "cache") == "It has moved already"


def test_settings_the_copys_folder_has_already_stay_and_are_said(moving: Moving, qtbot: QtBot) -> None:
    """Set on both folders and different: each keeps its own, and the user is told."""
    with opened(moving.archive.options, moving.archive.drive) as store:
        store.set_constants(str(moving.run), {"trap_axial": 40.0}, 5.0)
    assert moving.copies.start(str(moving.run), str(moving.target)) == ""
    moving.wait(qtbot)
    with opened(moving.archive.options, moving.target) as store:
        store.set_constants(str(moving.target), {"trap_axial": 45.0}, 6.0)
    assert moving.copies.follow(moving.record().id) == ""
    moving.wait(qtbot)
    record = moving.record()
    assert record.cache_at and "now belongs to the copy" in record.cache_note
    assert "run_7 keeps its own folder constants: the old folder's differ, and stay with the old folder." in record.cache_note
    with opened(moving.archive.options, moving.target) as store:
        found = {path: (read.value or {})["values"] for path, read in store.read_constants(
            [str(moving.run), str(moving.target)]).items()}
    assert found == {str(moving.run): {"trap_axial": 40.0}, str(moving.target): {"trap_axial": 45.0}}


def test_nothing_of_the_cache_moves_before_the_copy_is_whole(moving: Moving, qtbot: QtBot,
                                                             told: list[tuple[str, str]]) -> None:  # noqa: F811
    moving.target.mkdir()  # (Its name is taken.)
    record = moving.moved(qtbot)
    assert record.unfinished and "already exists" in record.error and not record.cache_note
    assert moving.cached(moving.run) == (2, 2) and [title for title, _ in told] == ["HeLab: copy stopped"]
    assert moving.copies.follow(record.id) == "Only for a finished, undamaged copy"
    moving.target.rmdir()
    assert moving.copies.resume(record.id) == ""  # (A resumed move is a move still.)
    moving.wait(qtbot)
    assert moving.record().cache_at and moving.cached(moving.target) == (2, 2)


def test_a_copy_that_changed_since_doesnt_get_the_cached_data(moving: Moving, qtbot: QtBot) -> None:
    assert moving.copies.start(str(moving.run), str(moving.target)) == ""
    moving.wait(qtbot)
    record = moving.record()
    assert not record.cache_note and moving.cached(moving.run) == (2, 2)  # (Copy to… leaves the cache alone.)
    raw = moving.target / "d1.txt"
    stamp, size = raw.stat().st_mtime_ns, raw.stat().st_size
    raw.write_bytes(b"7" * size)
    os.utime(raw, ns=(stamp, stamp))
    assert moving.copies.follow(record.id) == "" and "is running" in moving.copies.refusal(record.id, "mark")
    moving.wait(qtbot)
    record = moving.record()
    assert "stayed with the original" in record.cache_note and "d1.txt has other contents" in record.cache_note
    assert not record.cache_at and moving.cached(moving.run) == (2, 2) and moving.cached(moving.target) == (0, 0)
    raw.write_bytes((moving.run / "d1.txt").read_bytes())  # (Tried again once it is right.)
    os.utime(raw, ns=(stamp, stamp))
    assert moving.copies.follow(record.id) == ""
    moving.wait(qtbot)
    assert moving.record().cache_at and moving.cached(moving.target) == (2, 2)


def test_the_original_can_be_marked_before_or_after(moving: Moving, qtbot: QtBot) -> None:
    app_settings().setValue(COPIES_NEEDED_SETTING, 1)
    assert moving.copies.start(str(moving.run), str(moving.target)) == ""
    moving.wait(qtbot)
    task = moving.record().id
    window = CopiesWindow(moving.copies)
    qtbot.addWidget(window)
    window.show()
    dialog = MarkDialog(moving.copies, moving.record(), window)
    assert any("Move cached data first" in label.text() for label in dialog.findChildren(QLabel))
    assert moving.copies.mark(task) == ""
    moving.wait(qtbot)
    assert moving.record().original and not moving.run.exists()
    assert window.cache_button.isEnabled()
    window.cache_button.click()
    assert "moving its cached data" in window.details.text()
    moving.wait(qtbot)
    assert moving.cached(moving.target) == (2, 2) and not window.cache_button.isEnabled()
    assert "now belongs to the copy" in window.details.text()


def test_a_day_of_runs_moves_whole_and_says_which_constants_stay_behind(moving: Moving, qtbot: QtBot) -> None:
    """Constants set on the day's folder reach its runs from above; the day's folder is still there, so they stay on it."""
    day = moving.run.parent
    with opened(moving.archive.options, moving.archive.drive) as store:
        store.set_constants(str(day), {"trap_axial": 40.0}, 5.0)
    target = moving.drive / "2026-12-23"
    assert moving.copies.move(str(day), str(target)) == ""
    moving.wait(qtbot)
    record = moving.record()
    assert record.cache_at and moving.cached(target / moving.run.name) == (2, 2)
    assert "constants set on" in record.cache_note and str(day) in record.cache_note


@pytest.mark.parametrize("live", [False, True], ids=["a load's", "Live's"])
def test_shots_converted_when_read_follow_and_are_found_there(moving: Moving, qtbot: QtBot, tmp_path: Path, live: bool) -> None:
    """Rows made from raw files, and the view that lists them, follow into a copy whose drive changed the files' dates: both
    name each shot's file alike there, so nothing is read or converted again."""
    (tmp_path / "raw only").mkdir()
    archive, choice = converted_on_read(tmp_path / "raw only")
    source = archive.folders["run"]
    assert done(fill(source, archive.options))["saved"] == 2
    if live:
        save_as_live(archive, choice, tmp_path / "held")
    moving.archive.options = archive.options  # (What the app's cache uses; read when it is asked for.)
    target = tmp_path / "other drive"
    target.mkdir()
    make_marker(target, archive.options)
    assert moving.copies.start(str(source), str(target / "run_7")) == ""
    moving.wait(qtbot)
    at = times_lost(target / "run_7")
    assert moving.copies.follow(moving.record().id) == ""
    moving.wait(qtbot)
    assert moving.record().cache_at, moving.record().cache_note
    with opened(archive.options, target) as store:
        [view] = [json.loads(text) for (text,) in store._conn.execute("SELECT fingerprint FROM txy_views")]
        [layer] = (store.txy_layers(str(target / "run_7")).value or {}).values()
        assert [item[2] for item in view] == [at, at] and {item[0]: tuple(item[5]) for item in view} == {
            shot: (entry.size, entry.mtime_ns, entry.kind) for shot, entry in layer.entries.items()}
    loaded = first(run_load(target / "run_7", tmp_path, archive.options, txy=choice), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and not loaded["load_counts"].get("converted")


@pytest.mark.parametrize("marked", [False, True])
def test_a_run_of_the_day_that_stays_behind_keeps_its_flags_and_constants(moving: Moving, qtbot: QtBot, marked: bool) -> None:
    """One run's copy lost a file: its cached data stays with the original, and so does what was set on it and above it, also
    once the original has another name and the folders beside it have moved."""
    day, target = moving.archive.drive / "day", moving.drive / "2026-12-23"
    for name in ("1/a", "3/c"):
        shutil.copytree(moving.run, day / name)
        run_load(day / name, moving.tmp, moving.archive.options)
    (day / "0").mkdir()
    stays = day / "3" / "c"
    with opened(moving.archive.options, moving.archive.drive) as store:
        for folder, at in ((day / "0", 40.0), (day / "3", 50.0), (stays, 60.0)):
            store.set_constants(str(folder), {"trap_axial": at}, 5.0)
        store.set_prefs(str(stays), False, True, 5.0)
    assert moving.copies.start(str(day), str(target)) == ""
    moving.wait(qtbot)
    if marked:
        app_settings().setValue(COPIES_NEEDED_SETTING, 1)
        assert moving.copies.mark(moving.record().id) == ""
        moving.wait(qtbot)
        assert not day.exists()
    (target / "3" / "c" / "d_txy_forc1.txt").unlink()
    assert moving.copies.follow(moving.record().id) == ""
    moving.wait(qtbot)
    assert not moving.record().cache_at and "d_txy_forc1.txt" in moving.record().cache_note
    assert moving.cached(target / "1" / "a")[0] == 2 and moving.cached(target / "3" / "c")[0] == 0 and moving.cached(stays)[0] == 2
    with opened(moving.archive.options, moving.archive.drive) as store:
        kept = store.read_constants([str(day / "3"), str(stays)])
        assert [(item.value or {})["values"]["trap_axial"] for item in kept.values()] == [50.0, 60.0]
        assert (store.read_prefs([str(stays)])[str(stays)].value or {}).get("no_auto_load")
    with opened(moving.archive.options, moving.drive) as store:
        moved = store.read_constants([str(target / name) for name in ("3", "3/c")])
        assert not any(item.value for item in moved.values())


def test_outside_a_data_root_the_dialog_says_the_cache_stays_and_it_does(
        qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    moving = Moving(tmp_path, monkeypatch, root=False)
    try:
        app_settings().setValue(COPY_DESTINATION_SETTING, str(moving.drive))
        monkeypatch.setattr(CopyFolderDialog, "CHECK_MS", 0)
        dialog = MoveFolderDialog(moving.copies, str(moving.run))
        qtbot.addWidget(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
        assert "isn't in a data root" in dialog.facts.text() and dialog.ok.text().startswith("Move")
        dialog.ok.click()
        moving.wait(qtbot)
        record = moving.record()
        assert record.kind == "move" and record.step == "placed" and "stayed with the original" in record.cache_note
        assert moving.cached(moving.run) == (2, 2) and contents(moving.run) == moving.before
    finally:
        moving.service.shutdown()


def test_the_cache_off_or_offline_is_said(moving: Moving, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folder_cache, "store_options", lambda: None)
    record = moving.moved(qtbot)
    assert record.step == "placed" and "disk cache is off" in record.cache_note and not record.cache_at
    moving.service.set_offline(True)
    assert "offline" in moving.copies.refusal(record.id, "cache").lower()


def test_what_a_check_says_of_the_destinations_data_root(tmp_path: Path) -> None:
    source, drive = tmp_path / "run", tmp_path / "drive"
    (drive / "2026").mkdir(parents=True)
    source.mkdir()
    (source / "d1.txt").write_text("0,1\n")
    os.utime(source / "d1.txt", ns=(10**18, 10**18))
    events: list[Any] = []
    for marked in (False, True):
        if marked:
            (drive / ".helab-root").write_text("{}")
        transfer.check(str(source), str(drive / "2026" / "run"), events.append)
        [found] = [event for event in events if event["kind"] == "transfer_checked"][-1:]
        assert not found["problem"] and found["root"] is marked


def test_what_the_record_says_of_the_cached_data() -> None:
    differs = outcome("b", "differs", differ=1, matched=3, files=[{"name": "d2.txt", "why": "size"}])
    assert cache_text([]) == "HeLab had no cached data of it."
    assert cache_text([outcome("a")]) == "Its cached data now belongs to the copy."
    assert cache_text([differs]) == ("Its cached data stayed with the original. b: 1 of 4 files doesn't match: d2.txt has "
                                     "another size.")
    text = cache_text([outcome("a", constants_above=["/data/2026"]), differs])
    assert "1 of 2 runs now belongs to the copy" in text and "constants set on /data/2026 no longer apply" in text


def test_a_record_from_before_reads_as_nothing_moved(tmp_path: Path) -> None:
    record = records.save(str(tmp_path), records.new("copy", "/a", "/b"))
    assert (record.cache_at, record.cache_note) == (0.0, "") and records.load(str(tmp_path), record.id) == record

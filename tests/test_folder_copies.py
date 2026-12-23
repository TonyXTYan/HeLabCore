"""Copy to… in the app: ``FolderCopies`` (starting, stopping and resuming copies, the Live block), its dialog and
Window › Copies. Real copies run in real helpers, in the tests' temp folder only."""
from __future__ import annotations

from dataclasses import asdict, replace
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from PyQt6.QtCore import Qt
from pytestqt.qtbot import QtBot

from helab.archive import records
from helab.archive.methods import METHODS, Compression
from helab.archive.records import Record
from helab.io_ops import transfer
from helab.utils import events
from helab.utils.folder_cache import FolderCache
from helab.utils.io_service import IORequest, IOService
from helab.utils.settings_defaults import (COPY_DESTINATION_SETTING, COPY_RECENT_MINUTES_SETTING,
                                           ZIP_COMPRESSION_SETTING)
from helab.utils.settings_store import app_settings
from helab.views.CopiesWindow import CopiesWindow, CopyFolderDialog, PackFolderDialog
from helab.views.folder_copies import FolderCopies, copying, folder_copies, related


class App:
    """A service, its cache and the app's copies, with a run to copy and a drive for it."""

    def __init__(self, tmp: Path, *, helpers: bool = True) -> None:
        self.tmp = tmp
        self.service = IOService()
        if not helpers:
            self.service.timer.stop()
            self.service._dispatch = lambda: None  # type: ignore[method-assign]
        self.cache = FolderCache(self.service)
        self.copies = FolderCopies(self.cache, str(tmp / "app"))
        self.cache.folder_copies = self.copies
        self.source = tmp / "data" / "run_1"
        self.source.mkdir(parents=True)
        for shot in range(1, 4):
            (self.source / f"d{shot}.txt").write_bytes(os.urandom(3000))
            os.utime(self.source / f"d{shot}.txt", ns=(10**18, 10**18 + shot * 10**9))
        self.drive = tmp / "drive"
        self.drive.mkdir()

    def record(self) -> Record:
        [record] = self.copies.records.values()
        return record

    def request(self) -> IORequest:
        return next(request for request in (*self.service.active, *self.service.pending)
                    if request.operation == "archive_copy")

    def tell(self, **event: Any) -> None:
        self.service.resultReady.emit(self.request(), event)


@pytest.fixture
def app(qtbot: QtBot, tmp_path: Path) -> Iterator[App]:
    app = App(tmp_path)
    yield app
    app.service.shutdown()


@pytest.fixture
def still(qtbot: QtBot, tmp_path: Path) -> Iterator[App]:
    """No helper starts: the test says what one would."""
    app = App(tmp_path, helpers=False)
    yield app
    app.service.shutdown()


@pytest.fixture
def told() -> Iterator[list[tuple[str, str]]]:
    found: list[tuple[str, str]] = []

    class Quiet:
        def deliver(self, title: str, message: str) -> str:
            found.append((title, message))
            return "test"
    events.reset(Quiet())
    yield found
    events.reset()


def same(source: Path, copy: Path) -> bool:
    return ({path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in source.iterdir()}
            == {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in copy.iterdir()})


def test_a_copy_runs_is_listed_and_told(app: App, qtbot: QtBot, told: list[tuple[str, str]]) -> None:
    placed: list[str] = []
    app.copies.placed.connect(placed.append)
    target = str(app.drive / "run_1")
    assert app.copies.start(str(app.source), target) == ""
    assert "is being copied" in app.copies.copying(str(app.source))
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    assert record.step == "placed" and placed == [target] and same(app.source, app.drive / "run_1")
    assert app.copies.copying(str(app.source)) == ""
    [(title, message)] = told
    assert title == "HeLab: folder copied" and "3 files" in message
    # Another HeLab start lists it too.
    assert FolderCopies(app.cache, app.copies.app_dir).records == {record.id: record}
    # Checked again, then found damaged.
    assert app.copies.recheck(record.id) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.record().verified_at > record.verified_at and len(told) == 1
    (app.drive / "run_1" / "d2.txt").write_bytes(b"rot")
    app.copies.recheck(record.id)
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert "d2.txt" in app.record().error and told[-1][0] == "HeLab: copy stopped"


def test_a_cancelled_copy_is_resumed_or_discarded(app: App, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
                                                  told: list[tuple[str, str]]) -> None:
    gate = app.tmp / "gate"
    gate.mkdir()
    (gate / "d1.txt.go").touch()
    monkeypatch.setenv("HELAB_TEST_READ_GATE", str(gate))
    app.copies.start(str(app.source), str(app.drive / "run_1"))
    staging = Path(transfer.staging_path(str(app.drive / "run_1")))
    qtbot.waitUntil(lambda: (staging / "d1.txt").exists() and app.record().files == 3, timeout=30_000)
    task = app.record().id
    assert app.copies.refusal(task, "discard") and app.copies.refusal(task, "run")
    assert app.copies.cancel(task)
    assert not app.copies.jobs and app.record().unfinished and app.copies.unfinished() == [app.record()]
    assert not (app.drive / "run_1").exists() and app.copies.refusal(task, "forget") and not told
    assert "already has that destination" in app.copies.start(str(app.source), str(app.drive / "run_1"))
    # (Resume waits until the killed helper's exit is confirmed, then keeps what it finished.)
    (gate / "d2.txt.go").touch()
    (gate / "d3.txt.go").touch()
    assert app.copies.resume(task) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.record().step == "placed" and same(app.source, app.drive / "run_1")
    assert app.copies.refusal(task, "discard") == "Nothing is unfinished"

    (gate / "d3.txt.go").unlink()
    app.copies.start(str(app.source), str(app.drive / "second"))
    second = next(record for record in app.copies.records.values() if record.id != task)
    staging = Path(transfer.staging_path(second.target))
    qtbot.waitUntil(lambda: (staging / "d2.txt").exists(), timeout=30_000)
    app.copies.cancel(second.id)
    assert app.copies.discard(second.id) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.copies.records[second.id].step == "discarded" and os.listdir(app.drive) == ["run_1"]
    assert app.copies.forget(second.id) == "" and list(app.copies.records) == [task]
    assert (app.source / "d1.txt").exists()


def test_a_new_copy_cancelled_while_queued_leaves_nothing(still: App) -> None:
    still.copies.start(str(still.source), str(still.drive / "run_1"))
    assert still.copies.cancel(still.record().id)
    assert not still.copies.records and not still.copies.jobs and os.listdir(still.drive) == []
    assert not records.load_all(still.copies.app_dir)


def test_a_helper_that_dies_or_fails_says_why(still: App, told: list[tuple[str, str]]) -> None:
    still.copies.start(str(still.source), str(still.drive / "run_1"))
    task = still.record().id
    still.tell(kind="started")
    still.tell(kind="error", message="I/O helper exited unexpectedly")
    assert still.record().error == "I/O helper exited unexpectedly" and not still.copies.jobs
    assert records.load(still.copies.app_dir, task).error  # (Kept for the next start.)
    assert told == [("HeLab: copy stopped", "run_1: I/O helper exited unexpectedly")]
    still.service.pending.clear()
    still.copies.resume(task)
    still.tell(kind="started")
    still.tell(kind="transfer_state", record=asdict(replace(still.record(), error="The destination is full.")))
    still.tell(kind="error", message="The destination is full.")
    assert still.record().error == "The destination is full."
    # A Discard that can't: what is said is why, not the older reason.
    still.service.pending.clear()
    assert still.copies.discard(task) == ""
    still.tell(kind="error", message="The drive isn't there.")
    assert still.record().error == records.load(still.copies.app_dir, task).error == "The drive isn't there."
    assert told[-1] == ("HeLab: copy stopped", "run_1: The drive isn't there.")


def test_a_check_that_cant_run_keeps_what_the_last_one_found(still: App, told: list[tuple[str, str]]) -> None:
    record = records.save(still.copies.app_dir, records.new("copy", str(still.source), str(still.drive / "run_1")),
                          step="placed", error="2 of 9 files no longer match")
    still.copies.records[record.id] = record
    for _ in range(2):  # (Said once however often it is tried.)
        still.service.pending.clear()
        assert still.copies.recheck(record.id) == ""
        still.tell(kind="error", message="run_1 isn't there.")
        assert still.record().error == "run_1 isn't there. Before: 2 of 9 files no longer match"


def tab(live: str = "", converting: str = "") -> Any:
    session = SimpleNamespace(path=live) if live else None
    conversions = {converting: SimpleNamespace(finished=False, error="")} if converting else {}
    return SimpleNamespace(live_control=SimpleNamespace(live=session), converter=SimpleNamespace(conversions=conversions))


def test_a_folder_live_or_a_conversion_works_on_is_refused(still: App) -> None:
    copies, source = still.copies, str(still.source)
    assert copies.in_use(source) == ""
    for path in (source, os.path.join(source, "inside"), os.path.dirname(source)):
        copies.tabs = lambda path=path: [("run_1", tab(live=path))]  # type: ignore[misc]
        assert "Live is on" in copies.in_use(source) and "turn it off" in copies.start(source, str(still.drive / "a"))
        copies.tabs = lambda path=path: [("run_1", tab(converting=path))]  # type: ignore[misc]
        assert "being converted" in copies.in_use(source)
    copies.tabs = lambda: [("other", tab(live=source + "0", converting=os.path.join(still.tmp, "other")))]
    assert copies.in_use(source) == ""
    still.service.submit("live", 0, source, "convert")
    assert "being converted" in copies.in_use(source)
    still.service.cancel("live")
    still.service.set_offline(True)
    assert "offline" in copies.in_use(source).lower()
    assert not copies.records


def test_live_and_conversions_wait_for_a_copy(still: App) -> None:
    source = str(still.source)
    assert copying(still.cache, source) == ""
    still.copies.start(source, str(still.drive / "run_1"))
    for path in (source, os.path.join(source, "inside"), os.path.dirname(source)):
        assert "Window › Copies" in copying(still.cache, path)
    assert copying(still.cache, source + "0") == ""
    assert folder_copies(still.cache) is still.copies


def test_the_explorers_live_and_converter_ask(qtbot: QtBot, still: App, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.views.explorer_convert import ExplorerConverter
    from helab.views.explorer_live import LiveController
    still.copies.start(str(still.source), str(still.drive / "run_1"))
    explorer = SimpleNamespace(closed=False, displayed_dataset=None, model=SimpleNamespace(cache=still.cache))
    live: Any = SimpleNamespace(explorer=explorer)
    assert "is being copied" in LiveController.live_unavailable(live, str(still.source))
    converter: Any = SimpleNamespace(explorer=explorer, box=None)
    assert "is being copied" in ExplorerConverter.convert_unavailable(converter, str(still.source))
    # Folder details' row, and a question answered after the copy began, start nothing either.
    explorer.loadStateChanged = SimpleNamespace(emit=lambda: None)
    said: list[str] = []
    converter.conversions, converter._report = {}, lambda conversion, state: said.append(f"{state}: {conversion.error}")
    for where in ("cache", "beside"):
        assert not ExplorerConverter.start(converter, str(still.source), where)
    assert len(said) == 2 and all(text.startswith("failed: run_1 is being copied") for text in said)
    assert not any(request.operation == "convert" for request in still.service.pending)


def test_related_folders_by_name() -> None:
    a = os.path.abspath("/data/run_1")
    assert related(a, a) and related(a, os.path.join(a, "x")) and related(os.path.dirname(a), a)
    assert not related(a, a + "0") and not related(a, os.path.abspath("/data/run_2"))


# The dialog

def test_the_dialog_checks_then_copies(app: App, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CopyFolderDialog, "CHECK_MS", 0)
    app_settings().setValue(COPY_DESTINATION_SETTING, "")
    started: list[bool] = []
    dialog = CopyFolderDialog(app.copies, str(app.source), None, lambda: started.append(True))
    qtbot.addWidget(dialog)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    assert not dialog.ok.isEnabled() and dialog.message.text() == "Choose where the copy goes."
    dialog.choose = lambda parent, title: str(app.drive)
    dialog.browse.click()
    qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
    assert "3 files · 9.0 kB" in dialog.facts.text() and "free there" in dialog.facts.text()
    assert dialog.ok.text() == "Copy"
    (app.drive / "taken").mkdir()
    dialog.name.setText("taken")
    assert not dialog.ok.isEnabled()
    qtbot.waitUntil(lambda: "already exists there" in dialog.message.text(), timeout=30_000)
    assert not dialog.ok.isEnabled()
    dialog.name.setText("run one")
    qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
    dialog.ok.click()
    assert started == [True] and app.record().target == str(app.drive / "run one")
    assert app_settings().value(COPY_DESTINATION_SETTING) == str(app.drive)
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert same(app.source, app.drive / "run one")


def test_an_answer_about_an_earlier_place_is_ignored(still: App, qtbot: QtBot) -> None:
    app_settings().setValue(COPY_DESTINATION_SETTING, str(still.drive))
    dialog = CopyFolderDialog(still.copies, str(still.source))
    qtbot.addWidget(dialog)
    dialog._ask()
    token = dialog._token
    found = {"problem": "", "files": 1, "folders": 0, "bytes": 5, "skipped": 0, "free": None, "newest": "a",
             "newest_age": None}
    dialog.name.setText("another")
    still.copies.checked.emit(token, found)
    assert not dialog.ok.isEnabled()
    dialog._ask()
    still.copies.checked.emit(dialog._token, found)
    assert dialog.ok.isEnabled()
    still.service.pending.clear()
    dialog._edited()
    dialog._ask()
    dialog.reject()
    assert not still.service.pending


def test_a_folder_changed_a_moment_ago_gives_a_warning_not_a_refusal(still: App, qtbot: QtBot) -> None:
    app_settings().setValue(COPY_DESTINATION_SETTING, str(still.drive))
    dialog = CopyFolderDialog(still.copies, str(still.source))
    qtbot.addWidget(dialog)
    found = {"problem": "", "files": 1, "folders": 1, "bytes": 5, "skipped": 2, "free": 10, "newest": "d9.txt",
             "newest_age": 200.0}

    def say(**changes: Any) -> str:
        dialog._ask()
        still.copies.checked.emit(dialog._token, found | changes)
        return f"{dialog.facts.text()}\n{dialog.message.text()}"
    assert "d9.txt changed 3 min 20 s ago" in say() and dialog.ok.text() == "Copy anyway" and dialog.ok.isEnabled()
    assert "2 system files" in dialog.facts.text()
    assert "d9.txt is dated 1 h 0 min ahead of this computer's clock" in say(newest_age=-3600.0)
    assert "d9.txt" not in say(newest_age=601.0)
    app_settings().setValue(COPY_RECENT_MINUTES_SETTING, 0)
    assert "d9.txt" not in say() and dialog.ok.text() == "Copy"
    app_settings().remove(COPY_RECENT_MINUTES_SETTING)
    still.copies.tabs = lambda: [("run_1", tab(live=str(still.source)))]
    dialog._edited()
    dialog._ask()
    assert "Not now: Live is on" in dialog.message.text() and not dialog.ok.isEnabled()


# Window › Copies

def test_the_window_shows_each_copy_and_what_can_be_done(still: App, qtbot: QtBot) -> None:
    window = CopiesWindow(still.copies)
    qtbot.addWidget(window)
    window.show_window()
    assert "No copies yet" in window.details.text() and not window.resume_button.isEnabled()
    still.copies.start(str(still.source), str(still.drive / "run_1"))
    row = window.tree.topLevelItem(0)
    assert row is not None and row.text(0) == "run_1" and row.text(4) == "Copying: queued"
    assert window.selected() == still.record() and window.cancel_button.isEnabled()
    still.request().lane = "transfer"
    still.tell(kind="started")
    still.tell(kind="transfer_progress", id="", phase="copy", files=1, total_files=3, bytes=3000, total_bytes=9000,
               name="d2.txt")
    assert row.text(4) == "Copying 33% · 1 of 3 files"
    still.tell(kind="transfer_progress", id="", phase="verify", files=3, total_files=3, bytes=9000, total_bytes=9000,
               name="d3.txt")
    assert row.text(4) == "Reading back 100% · 3 of 3 files"
    window.cancel_button.click()
    assert row.text(4) == "Unfinished: Resume or discard it"
    assert [button.isEnabled() for button in (window.resume_button, window.discard_button, window.check_button,
                                              window.forget_button, window.show_button)] == [True, True, False, False, False]
    window.ask_discard = lambda record: False
    window.discard_button.click()
    assert not still.copies.jobs
    window.resume_button.click()
    done = replace(still.record(), step="placed", files=3, bytes=9000, verified_at=1.8e9, dates_exact=False,
                   from_disk=True)
    still.tell(kind="transfer_state", record=asdict(done))
    still.tell(kind="done")
    assert row.text(4).startswith("Copied; checked ") and "more coarsely" in window.details.text()
    assert [button.isEnabled() for button in (window.resume_button, window.discard_button, window.check_button,
                                              window.forget_button, window.show_button)] == [False, False, True, True, True]
    window.forget_button.click()
    assert window.tree.topLevelItemCount() == 0


def test_activity_lists_a_copy_and_cancels_it(still: App) -> None:
    from helab.views.ActivityWindow import ActivityActions, ActivitySources
    sources = ActivitySources(still.service, still.cache)
    actions = ActivityActions(sources, lambda *args: None, lambda *args: True, lambda: None, lambda *args: True,
                              lambda *args: None)
    still.copies.start(str(still.source), str(still.drive / "run_1"))
    [task] = [task for task in sources.io_tasks(0.0) if task.route.operation == "archive_copy"]
    assert task.group == "copies" and task.title == "Copy folder" and "cancel" in task.actions
    assert any(line == f"To: {still.drive / 'run_1'}" for line in task.details)
    assert "Window › Copies" in actions.retry_refusal(task.route, "failed")
    assert actions.cancel(task) and not still.copies.jobs


# Pack into zip…

def test_a_folder_is_packed_from_the_dialog(app: App, qtbot: QtBot, told: list[tuple[str, str]],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PackFolderDialog, "CHECK_MS", 0)
    (app.source / "notes.txt").write_text("trap\n")
    os.utime(app.source / "notes.txt", ns=(10**18, 10**18))
    dialog = PackFolderDialog(app.copies, str(app.source))
    qtbot.addWidget(dialog)
    dialog.place.setText(str(app.drive))
    dialog.name.setText("run_1")  # (.zip is added.)
    dialog.set_compression(Compression("bzip2", 3))
    qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
    assert "4 files" in dialog.facts.text() and dialog.kinds["raw"].text() == "Raw files (d<N>.txt): 3 · 9.0 kB"
    dialog.kinds["other"].setChecked(False)
    assert not dialog.ok.isEnabled()  # (Whether that fits is looked at again.)
    qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
    assert "3 files" in dialog.facts.text() and "won't hold the whole folder" in dialog.message.text()
    dialog.kinds["raw"].setChecked(False)
    qtbot.waitUntil(lambda: "at least one kind" in dialog.message.text(), timeout=30_000)
    assert not dialog.ok.isEnabled()
    dialog.kinds["raw"].setChecked(True)
    qtbot.waitUntil(dialog.ok.isEnabled, timeout=30_000)
    dialog.buttons.accepted.emit()
    assert "is being packed" in app.copies.copying(str(app.source))
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    record = app.record()
    assert record.step == "placed" and record.left_out == 1 and Path(record.target).name == "run_1.zip"
    assert app_settings().value(ZIP_COMPRESSION_SETTING) == "bzip2:3"
    [(title, message)] = told
    assert title == "HeLab: folder packed" and "3 files" in message
    window = CopiesWindow(app.copies)
    qtbot.addWidget(window)
    window.show_window(record.id)
    assert "Compression: bzip2 3" in window.details.text() and "Not the whole folder: 1 files" in window.details.text()
    shown: list[str] = []
    monkeypatch.setattr("helab.utils.file_manager.show", shown.append)
    window._show()
    assert shown == [str(app.drive)]  # (Opening the zip itself may unpack it.)
    assert app.copies.recheck(record.id) == ""
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert not app.record().error


def test_the_pack_dialogs_methods(still: App, qtbot: QtBot) -> None:
    app_settings().setValue(ZIP_COMPRESSION_SETTING, "nonsense")
    dialog = PackFolderDialog(still.copies, str(still.source))
    qtbot.addWidget(dialog)
    assert str(dialog.compression()) == "deflate:6" and "Explorer, macOS" in dialog.opens.text()
    assert dialog.name.text() == "run_1.zip"
    for key, method in METHODS.items():
        dialog.set_compression(Compression.parse(key))
        assert dialog.compression() == Compression.parse(key) and dialog.opens.text() == method.opens
        assert dialog.level.isHidden() == (method.levels is None)


def test_a_copy_whose_dates_changed_says_so_apart_from_its_contents(still: App, qtbot: QtBot) -> None:
    window = CopiesWindow(still.copies)
    qtbot.addWidget(window)
    record = replace(records.new("copy", str(still.source), str(still.drive / "run_1")), step="placed", verified_at=1.7e9,
                     drift="1 file was added since (d9.txt)")
    still.copies.records[record.id] = record
    window.refresh()
    assert "but dates or files changed since" in window.tree.topLevelItem(0).text(4)  # type: ignore[union-attr]
    assert "contents are what was copied, but 1 file was added since (d9.txt)." in window.details.text()
    still.copies.records[record.id] = replace(record, error="1 of 9 files no longer match what was copied: d1.txt")
    window.refresh()
    assert "contents are what was copied" not in window.details.text()
    assert "Besides, 1 file was added since (d9.txt)." in window.details.text()

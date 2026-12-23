"""The list of runs that may have no other copy (``LastCopiesDialog``), and how the app asks it (``FolderCache.clearAsked``,
``ClearQuestions``, ``CacheDialogs``' Make room): nothing goes until answered, and only what was ticked. Synthetic events."""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable, Iterator

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QWidget
import pytest
from pytestqt.qtbot import QtBot

from helab.utils.folder_cache import CLEAR_DECLINED, FolderCache
from helab.utils.folder_info import CLEAR_OFFLINE
from helab.utils.io_service import IOService
from helab.views.CacheDialogs import CacheDialogs
from helab.views.LastCopiesDialog import ClearQuestions, LastCopiesDialog, runs_text, seen_text, shots_text, why_text
from test_cache_tab import admin_request, finish, frozen_cache, hold, inventory, make_tab, pending

Asked = tuple[IOService, FolderCache, ClearQuestions, list[tuple[str, str, str]]]


def run(token: str = "t1", path: str = "/data/2026/run_1", **changes: Any) -> dict[str, Any]:
    return {"token": token, "key": f"root://{token}", "path": path, "why": "gone", "detail": "", "missing": 4, "changed": 0, "raw_shots": 2,
            "txy_shots": 2, "converted_shots": 0, "bytes": 3_000_000, "seen_at": 1.7e9, **changes}


def question(*runs: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {"kind": "clear_question", "runs": list(runs) or [run()], "more": {}, "folders": 2, "bytes": 5_000_000,
            "whole": False, **changes}


@pytest.fixture
def asked(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> Iterator[Asked]:
    service, cache = frozen_cache(monkeypatch)
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    questions = ClearQuestions(cache, parent)
    ended: list[tuple[str, str, str]] = []
    cache.cacheAdminDone.connect(lambda *done: ended.append(done))
    yield service, cache, questions, ended
    questions.detach()
    service.shutdown()


# The words

def test_each_run_says_why_and_what_is_cached_of_it() -> None:
    assert why_text(run()) == "Its folder isn't there now"
    assert why_text(run(why="missing", missing=1)) == "1 file missing"
    assert why_text(run(why="missing", missing=12, changed=3)) == "12 files missing, 3 files changed since HeLab read them"
    assert why_text(run(why="changed", missing=0, changed=1)) == "1 file changed since HeLab read it"
    assert why_text(run(why="away", detail="Its drive isn't connected")) == "Its drive isn't connected"
    assert shots_text(run()) == "2 raw · 2 TXY" and shots_text(run(raw_shots=0, txy_shots=0, converted_shots=7)) == (
        "7 converted TXY")
    assert seen_text(run(seen_at=None)) == "—" and "2023" in seen_text(run())
    named = runs_text([run(token=str(n), path=f"/data/run_{n}") for n in range(8)])
    assert named.count("• run_") == 6 and named.endswith("… and 2 more (Show Details)")


# The dialog

def test_nothing_is_ticked_and_the_button_says_what_goes(qtbot: QtBot) -> None:
    dialog = LastCopiesDialog(question(run(), run("t2", "/data/2026/run_2", why="away", detail="Its drive isn't connected")))
    qtbot.addWidget(dialog)
    items = dialog._items()
    assert [item.text(0) for item in items] == ["run_1", "run_2"] and items[0].text(5) == "/data/2026"
    assert "/data/2026/run_1" in items[0].toolTip(0)
    assert dialog.ticked() == [] and dialog.accept_button.text() == "Clear the rest" and dialog.accept_button.isEnabled()
    assert dialog.cancel_button.isDefault() and "2 folders" in dialog.rest.text()
    items[1].setCheckState(0, Qt.CheckState.Checked)
    assert dialog.ticked() == ["t2"] and dialog.accept_button.text() == "Clear the rest and delete 1 run"
    dialog.tick_button.click()
    assert dialog.ticked() == ["t1", "t2"] and dialog.accept_button.text() == "Clear the rest and delete 2 runs"
    assert dialog.tick_button.text() == "Untick all"
    dialog.tick_button.click()
    assert dialog.ticked() == []


def test_with_nothing_else_to_clear_only_a_tick_enables_it(qtbot: QtBot) -> None:
    dialog = LastCopiesDialog(question(folders=0, bytes=0, more=dict.fromkeys("abc", "gone")))
    qtbot.addWidget(dialog)
    assert not dialog.accept_button.isEnabled() and "3 more runs like these are kept" in dialog.rest.text()
    dialog._items()[0].setCheckState(0, Qt.CheckState.Checked)
    assert dialog.accept_button.isEnabled() and dialog.accept_button.text() == "Delete 1 run"


def test_an_older_cache_goes_as_a_whole_or_not_at_all(qtbot: QtBot) -> None:
    dialog = LastCopiesDialog(question(folders=0, bytes=0, whole=True))
    qtbot.addWidget(dialog)
    assert dialog.accept_button.text() == "Delete all of it" and dialog.ticked() == ["t1"]
    assert not dialog.tick_button.isVisibleTo(dialog) and "as a whole" in dialog.intro.text()


# Asking

def test_a_clear_that_found_runs_missing_asks_then_deletes_only_the_ticked(qtbot: QtBot, asked: Asked) -> None:
    service, cache, questions, ended = asked
    owner = cache.cache_admin("clear_raw", paths=["/data/x"])
    request = admin_request(service, "clear_raw")
    assert request.operation == "cache_clear" and request.payload["temps"]
    finish(service, request, question(run(), run("t2", "/data/2026/run_2")))
    qtbot.waitUntil(lambda: questions.dialog is not None)
    assert not ended and not service.pending and cache.admin_action(owner) == "clear_raw"  # (It isn't over.)
    dialog = questions.dialog
    assert dialog is not None
    dialog._items()[0].setCheckState(0, Qt.CheckState.Checked)
    dialog.accept_button.click()
    again = admin_request(service, "clear_raw")
    assert again.owner == owner and again.generation == 1
    assert again.payload["params"] == {"paths": ["/data/x"], "answered": 1, "delete": ["t1"],
                                       "keep": {"root://t2": "gone"}}
    kept: list[tuple[int, int]] = []
    cache.cacheAdminDone.connect(lambda *_: kept.append(cache.clear_kept(owner)))
    finish(service, again, {"kind": "admin_result", "action": "clear_raw", "kept_gone": 1, "kept_away": 0,
                            "next_deadline": None})
    assert ended == [(owner, "clear_raw", "")] and kept == [(1, 0)] and cache.clear_kept(owner) == (0, 0)
    assert cache.admin_action(owner) == ""


@pytest.mark.parametrize("how", ["cancel", "escape", "quit", "window gone"])
def test_any_other_end_of_the_list_removes_nothing(qtbot: QtBot, asked: Asked, how: str) -> None:
    service, cache, questions, ended = asked
    owner = cache.cache_admin("clear")
    finish(service, admin_request(service, "clear"), question())
    qtbot.waitUntil(lambda: questions.dialog is not None)
    dialog = questions.dialog
    assert dialog is not None
    if how == "cancel":
        dialog.cancel_button.click()
    elif how == "escape":
        qtbot.keyClick(dialog, Qt.Key.Key_Escape)  # type: ignore[no-untyped-call]
    elif how == "quit":
        questions.detach()
    else:
        dialog.deleteLater()
    qtbot.waitUntil(lambda: bool(ended))
    assert ended == [(owner, "clear", CLEAR_DECLINED)] and not service.pending
    assert not cache.clear_asked(owner)


def test_with_nobody_to_ask_nothing_is_removed(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    service, cache = frozen_cache(monkeypatch)
    try:
        ended: list[tuple[str, str, str]] = []
        cache.cacheAdminDone.connect(lambda *done: ended.append(done))
        cache.cache_admin("clear")
        finish(service, admin_request(service, "clear"), question())
        assert [end[2] for end in ended] == [CLEAR_DECLINED] and not service.pending
    finally:
        service.shutdown()


def test_two_lists_are_shown_one_after_the_other(qtbot: QtBot, asked: Asked) -> None:
    service, cache, questions, _ = asked
    for action in ("clear_raw", "clear_txy"):
        cache.cache_admin(action)
        finish(service, admin_request(service, action), question())
    qtbot.waitUntil(lambda: questions.dialog is not None)
    first = questions.dialog
    assert first is not None
    first.done(QDialog.DialogCode.Rejected)
    qtbot.waitUntil(lambda: questions.dialog is not None and questions.dialog is not first)


def test_clear_loaded_data_cache_asks_as_a_clear_of_its_own(qtbot: QtBot, asked: Asked, tmp_path: Path) -> None:
    """The right-click's: its shared job looks, ends, and the folder's scan goes on; the list is asked beside it."""
    service, cache, questions, _ = asked
    path = str(tmp_path)
    cache._set_disk_cached(cache.key(path), True)
    assert cache.submit("tab", 0, path, "invalidate", {"cache": {"directory": path}})
    assert not cache.disk_cached(cache.key(path))
    request = next(r for r in service.pending if r.operation == "invalidate")
    finish(service, request, question(run(path=path)))
    qtbot.waitUntil(lambda: questions.dialog is not None)
    assert ("invalidate", cache.key(path)) not in cache.jobs and questions.dialog is not None
    assert cache.disk_cached(cache.key(path))  # (Nothing has been removed.)
    questions.dialog.accept_button.click()
    clear = admin_request(service, "clear_folder")
    assert clear.payload["params"]["paths"] == [cache.key(path)] and clear.payload["params"]["delete"] == []


def test_work_offline_refuses_every_clear_and_says_why(
        qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    service, cache = frozen_cache(monkeypatch)
    try:
        tab, questions = make_tab(qtbot, cache, tmp_path)
        finish(service, admin_request(service, "inventory"), {"kind": "inventory", "inventory": inventory()})
        service.pending.clear()
        service.offline = True
        clears: list[Callable[[], Any]] = [lambda: tab.clear(["datasets"]), tab.clear_converted, tab.purge_datasets]
        for clear in clears:
            tab.message = ""
            clear()
            assert tab.message == CLEAR_OFFLINE
        assert not questions and not service.pending
        assert not cache.submit("tab", 0, "/data/x", "invalidate", {}) or not service.pending
        tab.clear(["summaries"])  # (Records have no files to look for.)
        assert admin_request(service, "clear").operation == "cache_admin"
        tab.detach()
    finally:
        service.offline = False
        service.shutdown()


def test_the_cache_tab_says_what_a_clear_kept(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    service, cache = frozen_cache(monkeypatch)
    try:
        tab, _ = make_tab(qtbot, cache, tmp_path)
        finish(service, admin_request(service, "inventory"), {"kind": "inventory", "inventory": inventory()})
        tab.clear(["datasets"])
        finish(service, admin_request(service, "clear"), {
            "kind": "admin_result", "action": "clear", "kept_gone": 2, "kept_away": 0, "next_deadline": None})
        assert tab.message == "Kept: 2 folders whose files are gone (only copies)"
        finish(service, admin_request(service, "inventory"), {"kind": "inventory", "inventory": inventory()})
        tab.clear(["datasets"])
        finish(service, admin_request(service, "clear"), question())  # (Nobody to ask: as a Cancel.)
        assert tab.message == "Nothing was removed"
        tab.detach()
    finally:
        service.shutdown()


# Make room

def test_make_room_names_the_runs_and_never_deletes_them_on_return(
        qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    service, cache = frozen_cache(monkeypatch)
    parent = QWidget()
    qtbot.addWidget(parent)
    dialogs = CacheDialogs(cache, parent, lambda: None)
    try:
        room = {"paths": ["/a"], "bytes": 1, "newest_last_used": None, "possible": True, "raw_paths": [],
                "only_copy_paths": ["/data/2026/run_1"], "raw_bytes": 5}
        hold(service, cache, pending("p1", str(tmp_path / "first"), room=room))
        qtbot.waitUntil(lambda: dialogs.dialog is not None)
        plain = dialogs.dialog
        assert plain is not None
        next(b for b in plain.buttons() if b.text() == "Make room").click()
        adopt = admin_request(service, "adopt")
        assert adopt.operation == "cache_clear" and "shown" not in adopt.payload["params"]
        # The helper looked: the plan takes a run's last copy, so it is asked again, naming it.
        finish(service, adopt, {"kind": "admin_result", "action": "adopt", "adopted": False,
                                "room": {**room, "runs": [run()]}, "next_deadline": None})
        qtbot.waitUntil(lambda: dialogs.dialog is not None and dialogs.dialog is not plain)
        box = dialogs.dialog
        assert box is not None and "• run_1: Its folder isn't there now" in box.informativeText()
        assert "/data/2026/run_1" in box.detailedText()
        default = box.defaultButton()
        assert default is not None and default.text() == "Don't cache this folder now"
        next(b for b in box.buttons() if b.text() == "Delete these and make room").click()
        again = admin_request(service, "adopt")
        assert again.payload["params"]["shown"] == ["t1"]
        assert again.payload["params"]["room_paths"] == ["/a", "raw-only:/data/2026/run_1"]
    finally:
        dialogs.detach()
        service.shutdown()


@pytest.mark.parametrize(("changed", "one_time"), [(False, False), (True, False), (True, True)])
def test_dont_cache_removes_only_while_it_is_still_the_choice(
        qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changed: bool, one_time: bool) -> None:
    """``one_time``: both choices within one tick of the clock (about 16 ms on Windows before Python 3.13)."""
    service, cache = frozen_cache(monkeypatch)
    if one_time:
        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now)
    try:
        path = str(tmp_path)
        assert cache.set_folder_prefs(path, no_cache=True, no_auto_load=False, remove_cached=True)
        saving, chosen_at = admin_request(service, "prefs"), cache.prefs[path]["set_at"]
        if changed:
            assert cache.set_folder_prefs(path, no_cache=False, no_auto_load=False)
        finish(service, saving)
        clears = [request.payload["params"] for request in service.pending if request.operation == "cache_clear"]
        assert [(params["paths"], params["chosen_at"]) for params in clears] == ([] if changed else [([path], chosen_at)])
    finally:
        service.shutdown()

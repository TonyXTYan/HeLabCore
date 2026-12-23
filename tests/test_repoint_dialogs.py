"""Pointing a moved run at its new folder from the app: the button of the list of runs whose files HeLab can't find, Settings
› Cache's Find moved runs… and a folder's menu (``RepointDialogs``, ``FolderCache.repoint``). Synthetic events; the folder
dialog is patched."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox, QPushButton, QWidget
import pytest
from pytestqt.qtbot import QtBot

from helab.utils.io_service import IORequest, IOService
from helab.views import RepointDialogs
from helab.views.LastCopiesDialog import LastCopiesDialog
from helab.views.RepointDialogs import Repointing, common_folder, details_text, outcome_text, refusal_text
from test_cache_tab import admin_request, finish, frozen_cache, make_tab
from test_last_copies_dialog import Asked, asked, question  # noqa: F401  (a fixture)

ROOT = "root://u"


def listed(name: str, **changes: Any) -> dict[str, Any]:
    return {"token": name, "key": f"{ROOT}/2026/{name}", "path": f"/data/2026/{name}", "why": "gone", "detail": "",
            "missing": 2, "changed": 0, "raw_shots": 2, "txy_shots": 2, "converted_shots": 0, "bytes": 3_000_000,
            "seen_at": 1.7e9, **changes}


def outcome(name: str, reason: str = "", **changes: Any) -> dict[str, Any]:
    moved = not reason
    return {"key": f"{ROOT}/2026/{name}", "path": f"/data/2026/{name}", "new": f"/archive/{name}",
            "new_key": f"{ROOT}/archive/{name}" if moved else "", "outcome": "moved" if moved else "refused",
            "reason": reason, "detail": "", "matched": 4, "differ": 0, "files": [], "raw_shots": 2, "txy_shots": 2,
            "bytes": 3_000_000, "constants_above": [], **changes}


def repoint_request(service: IOService) -> IORequest:
    return next(request for request in service.pending if request.operation == "cache_repoint")


def finished(service: IOService, *runs: dict[str, Any]) -> None:
    finish(service, repoint_request(service), {"kind": "repointed", "old": "", "new": "", "runs": list(runs), "settings": [], "settings_left": [],
                                               "next_deadline": None})


@pytest.fixture
def picked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The titles of the folder dialogs shown, each answered with ``/archive``."""
    titles: list[str] = []

    def choose(parent: QWidget | None, title: str) -> str:
        titles.append(title)
        return "/archive"
    monkeypatch.setattr(RepointDialogs, "choose_folder", choose)
    return titles


# The words

def test_an_outcome_says_what_moved_and_which_files_differ() -> None:
    assert outcome_text([outcome("a")]) == ("The cached data of 1 run moved to its new folder", "All 4 files matched.")
    assert "constants set on /data/2026 no longer apply" in outcome_text([outcome("a", constants_above=["/data/2026"])])[1]
    kept = outcome_text([outcome("a")], [["/archive/a", "folder flags"], ["/archive/a", "folder constants"]])[1]
    assert "a keeps its own folder flags and folder constants" in kept
    differs = outcome("b", "differs", differ=2, matched=2, files=[
        {"name": "d2.txt", "why": "missing"}, {"name": "d1.txt", "why": "contents"}])
    assert refusal_text(differs) == "2 of 4 files don't match: d2.txt isn't there, d1.txt has other contents"
    assert refusal_text({**differs, "differ": 9, "matched": 0}).endswith("has other contents and 7 more")
    head, text = outcome_text([outcome("a"), differs])
    assert head == "The cached data of 1 run moved, and of 1 it didn't" and "• b: 2 of 4 files don't match" in text
    assert "still has what it cached of it, under the old folder" in text
    assert "d1.txt has other contents" in details_text([differs]) and "/data/2026/b → /archive/b" in details_text([differs])
    assert outcome_text([outcome("c", "not_there", detail="There is no such folder")])[0] == "Nothing was moved"


def test_several_runs_are_moved_by_the_folder_that_held_them() -> None:
    assert common_folder([f"{ROOT}/2026/a"]) == f"{ROOT}/2026/a"
    assert common_folder([f"{ROOT}/2026/a", f"{ROOT}/2026/b"]) == f"{ROOT}/2026"
    assert common_folder([f"{ROOT}/2026/a/x", f"{ROOT}/2026/b"]) == f"{ROOT}/2026"
    assert common_folder([f"{ROOT}/2026/a", f"{ROOT}/2025/b"]) == ROOT
    assert common_folder([f"{ROOT}/a", "root://other/a"]) == ""
    assert common_folder([ROOT, f"{ROOT}/a"]) == ROOT


# The list's button

def test_a_run_pointed_at_its_new_folder_leaves_the_list_and_the_clear_leaves_it_alone(
        qtbot: QtBot, asked: Asked, picked: list[str]) -> None:  # noqa: F811
    service, cache, questions, ended = asked
    cache.cache_admin("clear")
    finish(service, admin_request(service, "clear"), question(listed("a"), listed("b"), listed("c")))
    qtbot.waitUntil(lambda: questions.dialog is not None)
    dialog = questions.dialog
    assert dialog is not None and not dialog.move_button.isEnabled()
    for item in dialog._items()[:2]:
        item.setSelected(True)
    dialog.move_button.click()
    assert picked == ["Which folder holds these 2 runs now, as 2026 did?"]
    payload = repoint_request(service).payload
    assert (payload["old"], payload["new"], payload["original"]) == (f"{ROOT}/2026", "/archive", False)
    assert payload["only"] == [f"{ROOT}/2026/a", f"{ROOT}/2026/b"]
    assert not dialog.accept_button.isEnabled() and dialog.busy_label.text() == "Comparing the files…"
    finished(service, outcome("a"), outcome("b", "differs", differ=1, matched=3, files=[
        {"name": "d2.txt", "why": "missing"}]))
    repointing = dialog.repointing
    assert repointing is not None
    qtbot.waitUntil(lambda: repointing.box is not None)
    assert [item.text(0) for item in dialog._items()] == ["b", "c"] and dialog.accept_button.isEnabled()
    assert repointing.box is not None and "d2.txt isn't there" in repointing.box.informativeText()
    assert cache.disk_cached(cache.key("/archive/a"))
    dialog.accept_button.click()
    params = admin_request(service, "clear").payload["params"]
    assert params["delete"] == [] and params["keep"] == {
        f"{ROOT}/archive/a": "moved", f"{ROOT}/2026/a": "gone", f"{ROOT}/2026/b": "gone", f"{ROOT}/2026/c": "gone"}


def test_a_run_still_in_its_old_folder_is_asked_about_once_more(
        qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, picked: list[str]) -> None:
    service, cache = frozen_cache(monkeypatch)
    parent = QWidget()
    qtbot.addWidget(parent)
    repointing = Repointing(cache, parent)
    moved: list[Any] = []
    repointing.moved.connect(moved.extend)
    try:
        repointing.start("/data/2026/a", "Which folder is a now?")
        assert repointing.busy and repointing.refused()
        finished(service, outcome("a", "original_there", detail="Its files are still in the old folder too"))
        qtbot.waitUntil(lambda: repointing.box is not None)
        assert repointing.box is not None and "still in the old folder" in repointing.box.text() and not moved
        button = next(one for one in repointing.box.findChildren(QPushButton) if one.text() == "Move it anyway")
        assert repointing.box.defaultButton() is not button  # (Return leaves it.)
        button.click()
        again = repoint_request(service).payload
        assert again["original"] and again["only"] == [f"{ROOT}/2026/a"] and again["new"] == "/archive"
        finished(service, outcome("a"))
        qtbot.waitUntil(lambda: bool(moved))
        assert not repointing.busy
    finally:
        service.shutdown()


def test_an_error_says_so_and_moves_nothing(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, picked: list[str]) -> None:
    service, cache = frozen_cache(monkeypatch)
    parent = QWidget()
    qtbot.addWidget(parent)
    repointing = Repointing(cache, parent)
    try:
        repointing.start("/data/a", "Which folder is a now?")
        request = repoint_request(service)
        service.resultReady.emit(request, {"kind": "error", "message": "the share stopped answering"})
        qtbot.waitUntil(lambda: repointing.box is not None)
        assert isinstance(repointing.box, QMessageBox) and not repointing.busy
        assert repointing.box.text() == "Nothing was moved" and "The share stopped" in repointing.box.informativeText()
        service.pending.remove(request)
        cache.set_offline(True)
        assert "working offline" in repointing.refused()
        repointing.start("/data/a", "Which folder is a now?")
        assert len(picked) == 1  # (Not even asked for a folder.)
    finally:
        cache.set_offline(False)  # (The switch is the module's: the next tests aren't offline.)
        service.shutdown()


# Find moved runs…

def test_find_moved_runs_shows_the_list_with_nothing_to_clear(
        qtbot: QtBot, asked: Asked, tmp_path: Path) -> None:  # noqa: F811
    service, cache, questions, ended = asked
    tab, _ = make_tab(qtbot, cache, tmp_path)
    tab.find_moved()
    request = admin_request(service, "look")
    assert request.operation == "cache_clear"
    finish(service, request, question(listed("a"), folders=0, bytes=0, look=True))
    qtbot.waitUntil(lambda: questions.dialog is not None)
    dialog = questions.dialog
    assert dialog is not None and dialog.accept_button.isHidden() and dialog.tick_button.isHidden()
    assert dialog.cancel_button.text() == "Close" and "removed" not in dialog.intro.text()
    assert dialog.move_button.isEnabled() and dialog.ticked() == []  # (The list's only run needs no selecting.)
    dialog.cancel_button.click()
    qtbot.waitUntil(lambda: bool(ended))
    assert ended[-1][1:] == ("look", "") and not [r for r in service.pending if r.operation == "cache_clear"]


def test_the_list_says_so_when_nothing_is_missing(qtbot: QtBot) -> None:
    dialog = LastCopiesDialog({"kind": "clear_question", "runs": [], "more": {}, "folders": 0, "bytes": 0, "whole": False,
                               "look": True})
    qtbot.addWidget(dialog)
    assert "found the files of every run" in dialog.intro.text() and not dialog.move_button.isEnabled()

"""The window's side of what agents may read: the question in a folder's menu, and Settings › Plugins."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QMenu, QMessageBox
from pytestqt.qtbot import QtBot

from agent_data import allow_nothing, allow_only
from helab.headless.access import read_access
from helab.headless.folder import find_root
from helab.plugins import registry
from helab.utils.constants import app_folder
from helab.utils.settings_defaults import SCRIPT_FOLDERS_SETTING
from helab.utils.settings_store import app_settings
from helab.views import AgentAccess
from helab.views.FolderExplorer import FolderExplorer
from helab.views.PluginsTab import PluginsTab
from test_plugins import package, site

__all__ = ["site"]


@pytest.fixture(autouse=True)
def agent(site: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent server installed as this computer's only plugin, and nothing allowed."""
    package(site, "agent-package", "agent = agent_package:PLUGIN", code="raise SystemExit('imported')")
    found = [item for item in registry.installed() if item.package == "agent-package"]
    monkeypatch.setattr(registry, "installed", lambda: tuple(registry.Installed(item.id, item.package, item.version, "", item.entry)
                                                             for item in found))
    allow_nothing()


def turn(on: bool) -> None:
    registry.turn_on(app_settings(), frozenset({"agent@agent-package"} if on else ()))


def answer(press: str, label: str = "") -> list[AgentAccess.AllowDialog]:
    """Answer the question when it opens."""
    seen: list[AgentAccess.AllowDialog] = []

    def act() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, AgentAccess.AllowDialog)
        seen.append(dialog)
        if label:
            dialog.label.setText(label)
        button = dialog.allow if press == "Allow" else dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        assert button is not None
        button.click()
    QTimer.singleShot(0, act)
    return seen


def test_a_folder_is_allowed_only_after_the_question(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "beam time"
    folder.mkdir()
    seen = answer("Cancel")
    assert not AgentAccess.ask_to_allow(str(folder), "uuid") and seen and read_access(app_folder()).folders == ()
    cancel = seen[0].buttons.button(QDialogButtonBox.StandardButton.Cancel)
    assert cancel is not None and cancel.isDefault()  # (Enter doesn't allow.)
    answer("Allow", "December")
    assert AgentAccess.ask_to_allow(str(folder), "uuid")
    held = read_access(app_folder()).folders
    assert [(item.label, item.path, item.root) for item in held] == [("December", str(folder), "uuid")]
    assert AgentAccess.allowed_above(str(folder / "run 1")) == held[0] and AgentAccess.allowed_above(str(folder)) == held[0]
    assert AgentAccess.allowed_above(str(tmp_path)) is None and AgentAccess.allowed_above(f"{folder} 2") is None


def test_the_menu_offers_it_only_while_the_server_is_on(qtbot: QtBot, tmp_path: Path) -> None:
    explorer = FolderExplorer(str(tmp_path), str(tmp_path), str(tmp_path), [0, 4, 5])
    qtbot.addWidget(explorer)
    root = find_root(str(tmp_path))
    assert root is not None

    def entry(path: Path) -> tuple[bool, str] | None:
        menu = QMenu()
        explorer._add_agent_action(menu, str(path))
        found = [action for action in menu.actions() if action.text() == AgentAccess.ALLOW_ACTION]
        return (found[0].isEnabled(), found[0].toolTip()) if found else None
    turn(False)
    assert entry(tmp_path) is None
    turn(True)
    explorer.model.cache.data_roots.clear()
    assert entry(tmp_path) == (False, AgentAccess.NEEDS_ROOT)
    explorer.model.cache.data_roots[root[0]] = (root[1], root[2])
    assert entry(tmp_path / "run") == (True, AgentAccess.ALLOW_TOOLTIP)
    allow_only(tmp_path, root[1], "All")
    held = entry(tmp_path / "run")
    assert held is not None and not held[0] and "“All”" in held[1]


def test_settings_shows_the_list_and_takes_a_folder_off_at_once(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AgentAccess, "can_be_whole", lambda: True)
    monkeypatch.setattr(AgentAccess, "agent_folder", lambda name: str(tmp_path / "agent" / name))
    mine = tmp_path / "scripts"
    settings = app_settings()
    settings.setValue(SCRIPT_FOLDERS_SETTING, json.dumps([str(mine)]))
    identifier = allow_only(tmp_path, "uuid", "All")
    tab = PluginsTab(settings)
    qtbot.addWidget(tab)
    panel = tab.agents
    assert panel is not None and list(panel.stops) == [identifier] and panel.write_scripts.isChecked()
    panel.scripts[os.path.abspath(mine)].setChecked(True)
    panel.write_scripts.setChecked(False)
    panel.stops[identifier].click()
    access = read_access(app_folder())
    assert access.folders == () and not panel.stops and access.scripts == () and access.write_scripts  # (Ticks wait for Save.)
    tab.save(settings)
    access = read_access(app_folder())
    assert access.scripts == (os.path.abspath(mine),) and not access.write_scripts
    assert not any(button.isEnabled() for button in panel.places.values())
    os.makedirs(AgentAccess.agent_folder("results"))
    tab.load(settings)
    assert panel.places["results"].isEnabled() and not panel.places["logs"].isEnabled()


def test_on_windows_settings_says_why_agents_write_no_scripts(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AgentAccess, "can_be_whole", lambda: False)
    panel = AgentAccess.AgentAccessPanel([str(tmp_path)])
    qtbot.addWidget(panel)
    told = " ".join(label.text() for label in panel.findChildren(QLabel))
    assert not panel.write_scripts.isEnabled() and not panel.write_scripts.isChecked()
    assert AgentAccess.WRITE_NOT_HERE in told and "read any of your files" in told and "network drive" in told and "don't limit it" in told
    panel.scripts[str(tmp_path)].setChecked(True)
    panel.save()
    access = read_access(app_folder())
    assert access.write_scripts and access.scripts == (str(tmp_path),)  # (The choice made on another system isn't changed.)


def test_a_list_that_cant_be_saved_says_so(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[str] = []

    def fail(app: str, access: object) -> None:
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(AgentAccess, "write_access", fail)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: told.append(text))
    assert not AgentAccess.change(lambda access: access)
    assert told and "Permission denied" in told[0]


def test_without_the_server_settings_says_nothing_of_agents(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "installed", lambda: ())
    tab = PluginsTab(app_settings())
    qtbot.addWidget(tab)
    assert tab.agents is None and not AgentAccess.installed() and not AgentAccess.turned_on()

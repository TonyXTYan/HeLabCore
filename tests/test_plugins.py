"""Plugins (``helab.plugins``): found by metadata alone, off until turned on, run in a process of their own; one
that is broken, missing or made for another HeLab says so and touches nothing else. The plugins here are made up."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from helab.plugins import registry
from helab.plugins.api import PLUGIN_API, Plugin
from helab.utils.settings_defaults import PLUGINS_ENABLED_SETTING
from helab.utils.settings_store import app_settings
from helab.views.PluginsTab import PluginsTab

ROOT = Path(__file__).resolve().parents[1]
GOOD = '''
import sys
from helab.plugins.api import Plugin

def main(arguments, host):
    print("ran", *arguments, host.version, host.data_folder().name, "PyQt6.QtWidgets" in sys.modules)
    return 7 if "seven" in arguments else 0

PLUGIN = Plugin("sample", "Sample", main)
'''


def package(folder: Path, name: str = "sample-plugin", entry: str = "sample = sample_plugin:PLUGIN", code: str = GOOD,
            version: str = "1.2") -> Path:
    """An installed distribution in ``folder``, as pip leaves one."""
    folder.mkdir(parents=True, exist_ok=True)
    info = folder / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    (info / "entry_points.txt").write_text(f"[helab.plugins]\n{entry}\n")
    (folder / f"{entry.split('= ')[1].split(':')[0]}.py").write_text(code)
    return folder


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "site"
    folder.mkdir()
    monkeypatch.syspath_prepend(str(folder))
    return folder


def turn_on(*keys: str) -> None:
    settings = app_settings()
    registry.turn_on(settings, frozenset(keys))
    settings.sync()


def helab(site: Path, app: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT), str(site))), "HELAB_APP_DIR_OVERRIDE": str(app)}
    return subprocess.run([sys.executable, "-m", "helab", *arguments], env=env, capture_output=True, text=True, timeout=90,
                          cwd=app)


def test_a_plugin_is_found_without_being_imported_and_is_off(site: Path) -> None:
    package(site, code="raise SystemExit('imported')")
    [found] = [item for item in registry.installed() if item.id == "sample"]
    assert (found.package, found.version, found.problem, found.key) == ("sample-plugin", "1.2", "", "sample@sample-plugin")
    assert registry.command("sample") and "sample_plugin" not in sys.modules
    assert registry.turned_on(app_settings()) == frozenset()


def test_its_command_runs_in_its_own_process_once_it_is_on(site: Path, tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    package(site)
    off = helab(site, app, "sample", "a")
    assert off.returncode == 1 and off.stdout == "" and "Settings › Plugins" in off.stderr
    (site / "sample_plugin.py").write_text("raise KeyError('once')")
    turn_on("sample@sample-plugin")
    failed = helab(site, app, "sample")
    assert (failed.returncode, failed.stdout) == (1, "") and failed.stderr == "The plugin sample failed: KeyError: 'once'\n"
    assert any("Traceback" in log.read_text(encoding="utf-8") for log in (app / "logs").glob("*.log"))
    (site / "sample_plugin.py").write_text(GOOD)
    turn_on("sample@another-package")  # (The same ID from a package that isn't the one turned on.)
    assert helab(site, app, "sample").returncode == 1
    turn_on("sample@sample-plugin")
    from helab._version import __version__
    ran = helab(site, app, "sample", "a", "--b")
    assert (ran.returncode, ran.stdout) == (0, f"ran a --b {__version__} sample False\n"), ran.stderr
    assert helab(site, app, "sample", "seven").returncode == 7
    turn_on("sample@sample-plugin", "gone@gone-plugin")
    gone = helab(site, app, "gone")  # (Turned on, then uninstalled: said, and the app isn't started.)
    assert gone.returncode == 1 and "gone can't run: it is not installed" in gone.stderr
    listed = helab(site, app, "plugins")
    assert "sample  sample-plugin 1.2  on" in listed.stdout and listed.returncode == 0


@pytest.mark.parametrize("code, words", [
    ("import nothing_like_this", "nothing_like_this"),
    ("PLUGIN = 3", "not a Plugin"),
    (GOOD.replace('main)', 'main, api=99)'), "made for another HeLab"),
    (GOOD.replace('Plugin("sample"', 'Plugin("other"'), "calls itself 'other'"),
    (GOOD.replace('    print(', '    raise KeyError("inside")\n    print('), "inside"),
])
def test_a_broken_plugin_says_why_and_keeps_it_for_settings(
        site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: str,
        words: str) -> None:
    monkeypatch.setattr("helab.utils.app_dirs.app_folder", lambda: str(tmp_path / "app"))
    monkeypatch.setattr(registry, "_log_to_file", lambda app: None)
    package(site, code=code)
    turn_on("sample@sample-plugin")
    monkeypatch.delitem(sys.modules, "sample_plugin", raising=False)
    try:
        assert registry.run("sample", []) == 1
    finally:
        sys.modules.pop("sample_plugin", None)
    told = capsys.readouterr()
    assert words in told.err and told.out == ""
    assert words in registry.last_error(str(tmp_path / "app"), "sample")


def test_a_run_that_goes_well_forgets_the_last_error(site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("helab.utils.app_dirs.app_folder", lambda: str(tmp_path))
    monkeypatch.setattr(registry, "_log_to_file", lambda app: None)
    package(site)
    turn_on("sample@sample-plugin")
    registry._keep_error(str(tmp_path), "sample", "it failed")
    try:
        assert registry.run("sample", []) == 0
    finally:
        sys.modules.pop("sample_plugin", None)
    assert registry.last_error(str(tmp_path), "sample") == ""


def test_an_id_that_clashes_or_isnt_one_never_runs(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    package(site)
    package(site, "second-plugin", "sample = second_plugin:PLUGIN")
    package(site, "third-plugin", "convert = third_plugin:PLUGIN")
    package(site, "fourth-plugin", "Bad_Name = fourth_plugin:PLUGIN")
    problems = {(item.id, item.package): item.problem for item in registry.installed()}
    assert "two packages" in problems["sample", "sample-plugin"] and "two packages" in problems["sample", "second-plugin"]
    assert "HeLab's own" in problems["convert", "third-plugin"] and "lower-case" in problems["Bad_Name", "fourth-plugin"]
    turn_on("sample@sample-plugin", "sample@second-plugin")
    assert registry.run("sample", []) == 1 and "two packages" in capsys.readouterr().err
    # A damaged installation, whose metadata names no package.
    folder = package(site, "fifth-plugin", "fifth = fifth_plugin:PLUGIN") / "fifth_plugin-1.2.dist-info"
    (folder / "METADATA").write_text("Metadata-Version: 2.1\n")
    assert "no name" in next(item.problem for item in registry.installed() if item.id == "fifth")
    assert registry.run("fifth", []) == 1 and "no name" in capsys.readouterr().err
    assert not registry.command("convert") and not registry.command("Bad_Name") and not registry.command("nothing")


def test_settings_lists_plugins_and_saves_which_are_on(site: Path, tmp_path: Path, qtbot: QtBot,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("helab.views.PluginsTab.app_folder", lambda: str(tmp_path))
    package(site, code="raise SystemExit('imported')")
    package(site, "third-plugin", "convert = third_plugin:PLUGIN")
    registry._keep_error(str(tmp_path), "sample", "it failed yesterday")
    settings = app_settings()
    registry.turn_on(settings, frozenset({"gone@uninstalled"}))
    tab = PluginsTab(settings)
    qtbot.addWidget(tab)
    box = tab.boxes["sample@sample-plugin"]
    assert not box.isChecked() and box.isEnabled() and "it failed yesterday" in tab.details["sample@sample-plugin"].text()
    assert not tab.boxes["convert@third-plugin"].isEnabled()
    box.setChecked(True)
    assert registry.turned_on(settings) == {"gone@uninstalled"}  # (Nothing is saved before Save.)
    tab.save(settings)
    assert registry.turned_on(settings) == {"gone@uninstalled", "sample@sample-plugin"}
    settings.remove(PLUGINS_ENABLED_SETTING)
    tab.load(settings)
    assert not box.isChecked()
    assert "sample_plugin" not in sys.modules


def test_the_packaged_app_has_its_own_plugins_without_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("importlib.metadata.entry_points", lambda group: ())
    found = registry.installed()
    assert [(item.id, item.key, item.problem) for item in found] == [("agent", "agent@helab", "")]
    assert isinstance(found[0].entry.load(), Plugin) and registry.command("agent")


def test_a_plugin_is_plain_data() -> None:
    def main(arguments: Any, host: Any) -> int:
        return 0
    assert Plugin("a", "A", main).api == PLUGIN_API

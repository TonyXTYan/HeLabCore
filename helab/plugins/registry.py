"""Finds installed plugins, keeps which are turned on, and runs one's command.

``installed`` reads packages' metadata only. A plugin is turned on together with the package it comes from
(``plugins_enabled``: ``<id>@<package>``), so another package that takes the same ID later is off. An ID two
packages claim runs neither. The last failure of a plugin's command is kept for Settings › Plugins.
"""
from __future__ import annotations

from dataclasses import dataclass
import importlib.metadata as metadata
import logging
import os
from pathlib import Path
import re
import sys
import traceback
from typing import Sequence, TYPE_CHECKING

from helab.plugins.api import PLUGIN_API, Plugin

if TYPE_CHECKING:
    from PyQt6.QtCore import QSettings

    from helab.headless.session import Headless, Limits

GROUP = "helab.plugins"
ID = re.compile(r"[a-z][a-z0-9-]{0,39}")
# HeLab's own commands, and words kept for later ones.
RESERVED = frozenset({"convert", "cache", "plugins", "analyze", "update", "help", "version"})
LOG = logging.getLogger("helab.plugins")
# HeLab's own plugins, for the packaged app, which holds no package's metadata. Elsewhere pyproject.toml names them.
BUILT_IN = {"agent": "helab_agent.plugin:PLUGIN"}
FOLDER = "plugins"  # (In the app folder: a folder for each plugin, and ``<id>.error.txt``.)


@dataclass(frozen=True)
class Installed:
    """A plugin that is installed.

    Attributes:
        id: Its ID and command.
        package: The distribution it comes from.
        version: That distribution's version.
        problem: Why it can't run ("" when nothing speaks against it before it is imported).
        entry: Its entry point.
    """
    id: str
    package: str
    version: str
    problem: str
    entry: metadata.EntryPoint

    @property
    def key(self) -> str:
        """What the setting holds when it is on."""
        return f"{self.id}@{_normal(self.package)}"


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed() -> tuple[Installed, ...]:
    """Every installed plugin, by ID. Reads metadata and imports nothing of a plugin's."""
    found: dict[tuple[str, str], Installed] = {}
    if getattr(sys, "frozen", False):
        from helab._version import __version__
        for identifier, value in BUILT_IN.items():
            found[identifier, "helab"] = Installed(identifier, "helab", __version__, "", metadata.EntryPoint(identifier, value, GROUP))
    for entry in metadata.entry_points(group=GROUP):
        dist = entry.dist
        try:
            package, version = (str(dist.name or ""), str(dist.version or "")) if dist is not None else ("", "")
        except KeyError:  # (Without a name in its metadata: None or this, as Python and its backport's versions have it.)
            package, version = "", ""
        problem = ("its ID isn't lower-case letters, digits and hyphens" if not ID.fullmatch(entry.name) else
                   "" if package else "its package has no name (a damaged installation?)")
        if entry.name in RESERVED:
            problem = f"“helab {entry.name}” is HeLab's own command"
        # (The first of a distribution met twice on the path is the one Python imports.)
        found.setdefault((entry.name, _normal(package)), Installed(entry.name, package, version, problem, entry))
    names = [name for name, _ in found]
    return tuple(sorted((Installed(item.id, item.package, item.version, item.problem or (
        "two packages have this ID, so neither runs" if names.count(item.id) > 1 else ""), item.entry)
        for item in found.values()), key=lambda item: (item.id, item.package)))


def turned_on(settings: QSettings) -> frozenset[str]:
    """The keys (``Installed.key``) that are turned on."""
    from helab.utils.settings_defaults import PLUGINS_ENABLED_SETTING, read_setting
    return frozenset(key for key in str(read_setting(settings, PLUGINS_ENABLED_SETTING, typed=True)).split(",") if key)


def turn_on(settings: QSettings, keys: frozenset[str]) -> None:
    """Save which are on."""
    from helab.utils.settings_defaults import PLUGINS_ENABLED_SETTING
    settings.setValue(PLUGINS_ENABLED_SETTING, ",".join(sorted(keys)))


def plugins_folder(app: str) -> Path:
    """Where plugins keep their files."""
    return Path(app) / FOLDER


def last_error(app: str, plugin: str) -> str:
    """What stopped the plugin's command last ("" when its last start went well)."""
    try:
        return (plugins_folder(app) / f"{plugin}.error.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _keep_error(app: str, plugin: str, text: str) -> None:
    file = plugins_folder(app) / f"{plugin}.error.txt"
    try:
        if text:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text + "\n", encoding="utf-8")
        else:
            file.unlink(missing_ok=True)
    except OSError:
        LOG.warning("The last error of the plugin %s couldn't be kept", plugin)


class AppHost:
    """The ``Host`` a plugin's command gets."""

    def __init__(self, plugin: str, app: str, key: str = "") -> None:
        from helab._version import __version__
        self.version = __version__
        self._key = key
        self._folder = plugins_folder(app) / plugin

    def data_folder(self) -> Path:
        """The plugin's own folder, made if it isn't there."""
        self._folder.mkdir(parents=True, exist_ok=True)
        return self._folder

    def enabled(self) -> bool:
        """Whether the person still has it turned on."""
        from helab.utils.settings_store import app_settings
        return self._key in turned_on(app_settings())

    def headless(self, limits: Limits | None = None) -> Headless:
        """Runs analyses without the window."""
        from helab.headless.session import Headless, Limits
        return Headless(limits or Limits())


def command(word: str) -> bool:
    """Whether ``helab <word>`` is a plugin's command: of one installed (on or not), or of one that is on and gone, which
    ``run`` says rather than start the app."""
    if ID.fullmatch(word) is None or word in RESERVED:
        return False
    if any(item.id == word for item in installed()):
        return True
    from helab.utils.settings_store import app_settings
    return any(key.partition("@")[0] == word for key in turned_on(app_settings()))


def _say(text: str) -> int:
    # (Never on standard output, which a plugin's protocol may use for nothing else.)
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    return 1


def run(word: str, arguments: Sequence[str]) -> int:
    """``helab <word> …``: import the plugin and run its command; its exit code, or 1 with a line on standard
    error when it can't run."""
    from helab.utils.app_dirs import app_folder
    from helab.utils.settings_store import app_settings
    app = app_folder()
    found = [item for item in installed() if item.id == word]
    if len(found) != 1 or found[0].problem:
        return _say(f"The plugin {word} can't run: {found[0].problem if found else 'it is not installed'}.")
    item = found[0]
    if item.key not in turned_on(app_settings()):
        return _say(f"The plugin {word} (from the package {item.package}) is off. Turn it on in HeLab: Settings › Plugins.")
    _log_to_file(app)
    try:
        plugin = item.entry.load()
        if not isinstance(plugin, Plugin):
            raise TypeError(f"its entry point gives {type(plugin).__name__}, not a Plugin")
        if plugin.api != PLUGIN_API:
            raise RuntimeError(f"it was made for another HeLab (plugin interface {plugin.api}; this HeLab has {PLUGIN_API})")
        if plugin.id != item.id:
            raise ValueError(f"it calls itself {plugin.id!r}")
        code = int(plugin.main(list(arguments), AppHost(item.id, app, item.key)) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        from helab.headless.errors import HeadlessError
        LOG.info("The plugin %s %s failed\n%s", item.id, item.version, traceback.format_exc())  # (For the log file alone.)
        plain = isinstance(error, (HeadlessError, RuntimeError, TypeError, ValueError)) and str(error)
        text = str(error) if plain else f"{type(error).__name__}: {error}"
        _keep_error(app, item.id, f"{text} ({item.package} {item.version})")
        return _say(f"The plugin {word} failed: {text}")
    _keep_error(app, item.id, "")
    return code


def _log_to_file(app: str) -> None:
    """HeLab's log file for this process, and warnings on standard error."""
    from helab.utils import app_log
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s", stream=sys.stderr)
    logging.getLogger().setLevel(logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setLevel(logging.WARNING)
    os.makedirs(app, exist_ok=True)
    app_log.start_log_file(app)


def main(arguments: Sequence[str]) -> int:
    """``helab plugins``: what is installed, and whether it is on. Changes nothing."""
    from helab.utils.settings_store import app_settings
    if arguments and list(arguments) != ["list"]:
        return _say("usage: helab plugins [list]")
    on = turned_on(app_settings())
    rows = installed()
    if sys.stdout is None:  # (A windowed program has none.)
        return 0
    print("\n".join(f"{item.id}  {item.package} {item.version}  "
                    f"{item.problem or ('on' if item.key in on else 'off (Settings › Plugins)')}" for item in rows)
          or "No plugins are installed.")
    return 0

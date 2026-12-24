"""What AI agents may read, chosen by a person: the question a folder's menu asks, and the part of Settings › Plugins.

This is the only place that changes the list (``helab.headless.access``); a running agent server reads it again at every
request. Shown only where the agent server is installed; the menu's entry only while it is turned on."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
import logging
import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                             QVBoxLayout, QWidget)

from helab.headless.barrier import can_be_whole
from helab.headless.access import (AGENT_FOLDERS, AGENT_PLUGIN, LABEL_LENGTH, Access, AllowedFolder, allow, clean_name, read_access,
                                   write_access)
from helab.plugins import registry
from helab.utils import file_manager
from helab.utils.accessible import identify, identify_buttons
from helab.utils.app_dirs import app_folder
from helab.utils.settings_store import app_settings
from helab.views.wrap_row import WrapRow

ALLOW_ACTION = "Allow agents to read…"
ALLOW_TOOLTIP = "Let AI agents on this computer analyse the runs in this folder and its subfolders"
NEEDS_ROOT = "Needs a .helab-root at or above this folder (Place .helab-root here…)"
QUESTION = """Allow AI agents on this computer to read

{path}

and everything below it, now and later?

Results from this folder (numbers, plots, names of folders) go to the AI service your agent uses, unpublished data \
included. Agents can't change, move or delete anything in it. You can take this back in Settings › Plugins."""
INTRO = ("Agents (Claude Code, Codex, Claude Desktop) can have HeLab list, check and analyse runs in the folders below only. "
         "To allow a folder, right-click it in the folder list › " + ALLOW_ACTION + " Results go to the AI service your agent uses.")
TEXT_WIDTH = 520
NO_FOLDER = "No folder is allowed yet."
WRITE = "Agents may write scripts"
WRITE_TIP = ("Agents save analysis scripts in a folder of their own and run them on a copy of a run's shots, closed in by the "
             "operating system. A script can read that copy, Python and the system's software, and nothing else: it can see that a file "
             "or a drive is there, not what is in it. None ever runs in this window.")
WRITE_NOT_HERE = ("Not on Windows: it can't keep a script nobody has read from your network drives and other files. Agents still run "
                  "HeLab's own analyses, and your script folders ticked below.")
SCRIPTS_WINDOWS = ("Windows closes these in only partly: a script can read any of your files, and one that goes around Python could "
                   "write to a network drive or use the network. The folders allowed above don't limit it. Tick a folder only if you "
                   "trust every script in it with your other files and the network.")
SCRIPTS = "Your script folders that agents may run (they see names, settings and error messages, never a file):"


def installed() -> bool:
    """Whether the agent server is installed."""
    return any(item.id == AGENT_PLUGIN and not item.problem for item in registry.installed())


def turned_on() -> bool:
    """Whether it is turned on."""
    on = registry.turned_on(app_settings())
    return bool(on) and any(item.id == AGENT_PLUGIN and not item.problem and item.key in on for item in registry.installed())


def allowed_above(path: str) -> AllowedFolder | None:
    """The allowed folder that holds ``path``, if one does."""
    wanted = os.path.normcase(os.path.abspath(path))
    for folder in read_access(app_folder()).folders:
        place = os.path.normcase(folder.path)
        if wanted == place or wanted.startswith(place.rstrip("/\\") + os.sep):
            return folder
    return None


class AllowDialog(QDialog):
    """The question before a folder is allowed, with the label agents see."""

    def __init__(self, path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Allow agents to read")
        text = QLabel(QUESTION.format(path=path))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setMinimumSize(TEXT_WIDTH, text.heightForWidth(TEXT_WIDTH))  # (Else a dialog cuts a wrapped text's last lines.)
        self.label = identify(QLineEdit(clean_name(os.path.basename(path))[:LABEL_LENGTH]), "agent_folder_label", "Label",
                              "What agents are told this folder is called")
        self.label.setMaxLength(LABEL_LENGTH)
        form = QFormLayout()
        form.addRow("Agents see it as", self.label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.allow = self.buttons.addButton("Allow", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = self.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel is not None:
            cancel.setDefault(True)
        if self.allow is not None:
            self.allow.setAutoDefault(False)
        identify_buttons(self.buttons, "agent_allow")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addLayout(form)
        layout.addWidget(self.buttons)


def ask_to_allow(path: str, root: str, parent: QWidget | None = None) -> bool:
    """Ask, and allow ``path`` (in the data root with UUID ``root``) on Allow. Whether it is allowed now."""
    dialog = AllowDialog(path, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    return change(lambda access: allow(access, path, root, dialog.label.text()), parent)


def change(how: Callable[[Access], Access], parent: QWidget | None = None) -> bool:
    """Read the list, change it with ``how`` and save it; says so when it can't be saved."""
    app = app_folder()
    try:
        write_access(app, how(read_access(app)))
    except OSError as error:
        logging.warning("The list of what agents may read couldn't be saved: %s", error)
        QMessageBox.warning(parent, "Not saved", f"What agents may read stays as it was: {error.strerror or error}")
        return False
    return True


class AgentAccessPanel(QWidget):
    """The part of Settings › Plugins. Stop allowing works at once; the ticks are saved with Save."""

    def __init__(self, script_folders: Sequence[str]) -> None:
        super().__init__()
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(24, 0, 0, 0)
        self.rows.addWidget(words(INTRO))
        self.folders = QWidget()
        self.folder_rows = QVBoxLayout(self.folders)
        self.folder_rows.setContentsMargins(0, 0, 0, 0)
        self.rows.addWidget(self.folders)
        self.stops: dict[str, QPushButton] = {}
        self.write_scripts = identify(QCheckBox(WRITE), "agent_write_scripts")
        self.write_scripts.setToolTip(WRITE_TIP)
        self.write_scripts.setEnabled(can_be_whole())
        self.rows.addWidget(self.write_scripts)
        if not can_be_whole():
            self.rows.addWidget(words(WRITE_NOT_HERE))
        self.scripts: dict[str, QCheckBox] = {}
        known = [os.path.abspath(path) for path in script_folders]
        known += [path for path in read_access(app_folder()).scripts if path not in known]
        if known:
            self.rows.addWidget(words(SCRIPTS if can_be_whole() else f"{SCRIPTS}\n{SCRIPTS_WINDOWS}"))
        for number, path in enumerate(known, 1):
            self.scripts[path] = identify(QCheckBox(path.replace("&", "&&")), f"agent_script_folder_{number}", f"Agents may run {path}")
            self.rows.addWidget(self.scripts[path])
        self.places: dict[str, QPushButton] = {}
        for name in AGENT_FOLDERS:
            button = identify(QPushButton(f"Open {name} folder"), f"agent_open_{name}")
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, folder=name: file_manager.show(agent_folder(folder)))
            self.places[name] = button
        self.rows.addWidget(WrapRow(list(self.places.values()), [[button] for button in self.places.values()]))
        self.load()

    def load(self) -> None:
        """Show the list as it is saved."""
        access = read_access(app_folder())
        self.write_scripts.setChecked(access.write_scripts and can_be_whole())
        for path, box in self.scripts.items():
            box.setChecked(path in access.scripts)
        for name, button in self.places.items():
            button.setEnabled(os.path.isdir(agent_folder(name)))
            button.setToolTip("" if button.isEnabled() else "No agent has made anything here yet")
        self._show_folders(access)

    def _show_folders(self, access: Access) -> None:
        while (item := self.folder_rows.takeAt(0)) is not None:
            if (old := item.widget()) is not None:
                old.hide()
                old.deleteLater()
        self.stops.clear()
        if not access.folders:
            self.folder_rows.addWidget(words(NO_FOLDER))
        for folder in access.folders:
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            stop = identify(QPushButton("Stop allowing"), f"agent_stop_{folder.id}", f"Stop allowing {folder.label}",
                            "Agents can't read this folder any more, from now on; a run in progress is stopped")
            stop.setAutoDefault(False)
            stop.clicked.connect(lambda checked=False, identifier=folder.id: self.stop(identifier))
            self.stops[folder.id] = stop
            line.addWidget(words(f"{folder.label}: {folder.path}"), 1)
            line.addWidget(stop)
            self.folder_rows.addWidget(row)

    def stop(self, identifier: str) -> None:
        """Take a folder off the list, at once."""
        if change(lambda access: replace(access, folders=tuple(item for item in access.folders if item.id != identifier)), self):
            self._show_folders(read_access(app_folder()))

    def save(self) -> None:
        """Save the ticks, if they changed."""
        chosen = tuple(path for path, box in self.scripts.items() if box.isChecked())
        now = read_access(app_folder())
        write = self.write_scripts.isChecked() if can_be_whole() else now.write_scripts
        if (now.scripts, now.write_scripts) != (chosen, write):
            change(lambda access: replace(access, scripts=chosen, write_scripts=write), self)


def agent_folder(name: str) -> str:
    """Where the agent server keeps its ``name``."""
    return str(registry.plugins_folder(app_folder()) / AGENT_PLUGIN / name)


def words(text: str) -> QLabel:
    """Plain text that wraps and can be selected."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label

"""Copy to… (the dialog) and Window › Copies (every copy, with what can be done to it).

``CopyFolderDialog`` asks where a folder goes: a place (typed, or chosen with Qt's own dialog) and a name there. A
helper looks at both (``FolderCopies.check``) after each change, so the dialog says what would be copied, why it
can't be, or that a file changed a moment ago; Copy waits for that answer. ``CopiesWindow`` lists the copies newest
first, with Cancel, Resume, Discard, Check again, Show and Remove from list. Both show ``FolderCopies``'s memory; no
folder is read here.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QShowEvent
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from helab.archive.records import Record
from helab.utils import file_manager
from helab.utils.accessible import identify, identify_buttons
from helab.utils.colours import AMBER
from helab.utils.number_format import byte_size
from helab.utils.settings_defaults import COPY_DESTINATION_SETTING, COPY_RECENT_MINUTES_SETTING, read_setting, setting
from helab.utils.settings_store import app_settings
from helab.utils.time_format import span
from helab.views import folder_dialog
from helab.views.folder_copies import DOING, FolderCopies, name_of

SHOW = "Show in Explorer" if sys.platform == "win32" else "Show in Finder" if sys.platform == "darwin" else "Show copy"
INTRO = ("HeLab copies every file, reads each one back from the destination and compares it with the original (SHA-256). "
         "The original is only read. Nothing is ever replaced.")


def recent_seconds() -> float:
    """A file changed within this long gives a warning (0: never)."""
    try:
        return 60.0 * max(0, int(read_setting(app_settings(), COPY_RECENT_MINUTES_SETTING)))
    except (TypeError, ValueError):
        return 60.0 * int(setting(COPY_RECENT_MINUTES_SETTING).default)


def found_text(found: dict[str, Any]) -> str:
    """What a copy would be: ``1,024 files in 2 subfolders · 3.2 GB · 410 GB free there``."""
    files, folders, skipped, free = int(found["files"]), int(found["folders"]), int(found["skipped"]), found["free"]
    parts = [f"{files:,} file{'' if files == 1 else 's'}"
             + (f", {folders:,} subfolder{'' if folders == 1 else 's'}" if folders else ""),
             byte_size(int(found["bytes"]), "disk")]
    if free is not None:
        parts.append(f"{byte_size(int(free), 'disk')} free there")
    if skipped:
        parts.append(f"{skipped:,} system file{'' if skipped == 1 else 's'} (.DS_Store, Thumbs.db…) stay behind")
    return " · ".join(parts)


def recent_text(found: dict[str, Any], within: float) -> str:
    """The warning for a folder something may still be writing to ("" for none)."""
    age = found.get("newest_age")
    if age is None or not within or age >= within:
        return ""
    when = (f"is dated {span(-age)} ahead of this computer's clock" if age < -1 else f"changed {span(max(0.0, age))} ago")
    return (f"{found['newest']} {when}. If an experiment or a conversion on another computer still writes here, wait: "
            "a folder that changes while it is copied stops the copy.")


class CopyFolderDialog(QDialog):
    """Where to copy ``source``. Non-modal: it starts the copy itself and closes, or says why it couldn't."""
    CHECK_MS = 400

    def __init__(self, copies: FolderCopies, source: str, parent: QWidget | None = None,
                 started: Callable[[], None] = lambda: None) -> None:
        super().__init__(parent)
        self.copies, self.source, self._started = copies, source, started
        self._token = ""
        self._found: dict[str, Any] | None = None
        self.choose: Callable[[QWidget | None, str], str] = folder_dialog.choose_folder  # (Replaced in tests.)
        self.setWindowTitle("Copy folder")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        origin = QLabel(source)
        origin.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        origin.setWordWrap(True)
        form.addRow("Copy", origin)
        self.place = identify(QLineEdit(str(read_setting(app_settings(), COPY_DESTINATION_SETTING))), "copy_folder_place",
                              "Copy into", "The folder the copy goes in, on any drive or share")
        self.place.setPlaceholderText("A folder on another drive")
        self.place.setMinimumWidth(420)
        self.browse = identify(QPushButton("Choose…"), "copy_folder_choose", description="Choose the folder to copy into")
        row = QHBoxLayout()
        row.addWidget(self.place, 1)
        row.addWidget(self.browse)
        form.addRow("Into", row)
        self.name = identify(QLineEdit(name_of(source)), "copy_folder_name", "Name of the copy",
                             "The copy's folder name; it must not exist there yet")
        form.addRow("Named", self.name)
        layout.addLayout(form)
        self.facts = QLabel()
        self.facts.setWordWrap(True)
        layout.addWidget(self.facts)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(self.fontMetrics().height() * 2)
        self.message.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.message)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        identify_buttons(self.buttons, "copy_folder")
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert ok is not None
        self.ok = ok
        layout.addWidget(self.buttons)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._ask)
        self.browse.clicked.connect(self._choose)
        self.place.textChanged.connect(self._edited)
        self.name.textChanged.connect(self._edited)
        self.buttons.accepted.connect(self._start)
        self.buttons.rejected.connect(self.reject)
        self.finished.connect(self._closed)
        copies.checked.connect(self._checked)
        self._edited()

    def target(self) -> str:
        """The copy's path as asked for ("" while something is missing)."""
        place, name = self.place.text().strip(), self.name.text()
        # (Not joined: a name such as ``C:x`` would take the place of the folder on Windows, not be refused.)
        return f"{os.path.normpath(place).rstrip(os.sep)}{os.sep}{name}" if place and name else ""

    def _choose(self) -> None:
        if chosen := self.choose(self, "Copy into"):
            self.place.setText(os.path.normpath(chosen))

    def _say(self, text: str, warn: bool = False, facts: str = "") -> None:
        self.facts.setText(facts)
        self.facts.setVisible(bool(facts))
        self.message.setText(text)
        self.message.setStyleSheet(f"color: {AMBER};" if warn else "")

    def _edited(self) -> None:
        self.copies.cancel_check(self._token)
        self._token, self._found = "", None
        self.ok.setEnabled(False)
        self.ok.setText("Copy")
        if self.target():
            self._say("Looking at both folders…")
            self._timer.start(self.CHECK_MS)
        else:
            self._timer.stop()
            self._say("Choose where the copy goes.")

    def _ask(self) -> None:
        if why := self.copies.in_use(self.source):
            self._say(f"Not now: {why}.", warn=True)
            self._timer.start(2000)  # (Live or a conversion may end while the dialog is open.)
            return
        self._token = self.copies.check(self.source, self.target())
        if not self._token:
            self._say("HeLab's work queue is full. Trying again…", warn=True)
            self._timer.start(2000)

    def _checked(self, token: str, found: dict[str, Any]) -> None:
        if not token or token != self._token:
            return  # (An answer about what was typed before.)
        self._token = ""
        if problem := str(found.get("problem") or ""):
            self._say(problem, warn=True)
            return
        self._found = found
        recent = recent_text(found, recent_seconds())
        self._say(recent, warn=bool(recent), facts=found_text(found))
        self.ok.setText("Copy anyway" if recent else "Copy")
        self.ok.setEnabled(True)

    def _start(self) -> None:
        if self._found is None:
            return
        if why := self.copies.start(self.source, self.target()):
            self._say(f"Not started: {why}.", warn=True)
            return
        app_settings().setValue(COPY_DESTINATION_SETTING, os.path.dirname(self.target()))
        self.accept()
        self._started()

    def _closed(self, _result: int) -> None:
        self._timer.stop()
        self.copies.cancel_check(self._token)
        self.copies.checked.disconnect(self._checked)


def when(seconds: float) -> str:
    return time.strftime("%d %b %Y %H:%M", time.localtime(seconds)) if seconds else ""


def state_text(copies: FolderCopies, record: Record) -> str:
    """One copy's state, as its row says it."""
    job = copies.jobs.get(record.id)
    if job is not None:
        progress, request = job.progress, job.request
        if request is None or request.lane == "":
            return f"{DOING[job.action]}: queued"
        text = DOING[job.action]
        if progress is not None:
            text = "Reading back" if progress["phase"] == "verify" and job.action == "run" else text
            total = int(progress["total_bytes"])
            text += (f" {int(progress['bytes']) / total:.0%}" if total else "") + (
                f" · {int(progress['files']):,} of {int(progress['total_files']):,} files")
        return text + (" · paused for other folder work" if request.paused else "")
    if record.step == "discarded":
        return "Discarded"
    if record.error:
        return ("Check failed: " if record.step == "placed" else "Stopped: ") + record.error
    if record.step == "placed":
        return f"Copied; checked {when(record.verified_at)}" + (", but dates or files changed since" if record.drift else "")
    return "Unfinished: Resume or discard it"


def details_text(copies: FolderCopies, record: Record) -> str:
    """The lines under the list for the selected copy."""
    lines = [f"From {record.source}", f"To {record.target}", state_text(copies, record),
             f"Started {when(record.created_at)}" + (
                 f" · {record.files:,} files · {byte_size(record.bytes, 'disk')}" if record.files else "")]
    if record.step == "placed":
        lines.append("Each file was read back from the destination's disk." if record.from_disk else
                     "Each file was read back, though this computer may have answered from its memory: "
                     "Check again after a restart to be sure of the disk.")
        if not record.dates_exact:
            lines.append("That drive keeps files' dates more coarsely, so HeLab reads the copy afresh rather than "
                         "using data cached for the original, and shot times may be up to 2 s off.")
        if record.drift:
            lines.append(f"Besides, {record.drift}." if record.error else
                         f"The files' contents are what was copied, but {record.drift}.")
        if record.skipped:
            lines.append(f"{record.skipped:,} system files (.DS_Store, Thumbs.db…) stayed behind.")
    return "\n".join(lines)


class CopiesWindow(QDialog):
    """Window › Copies. Not modal; reads nothing."""
    COLUMNS = ("Folder", "To", "Size", "Started", "State")

    def __init__(self, copies: FolderCopies, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.copies = copies
        self.ask_discard: Callable[[Record], bool] = self._ask_discard  # (Replaced in tests.)
        self.setWindowTitle("Copies")
        self.setModal(False)
        self.resize(860, 380)
        layout = QVBoxLayout(self)
        self.tree = identify(QTreeWidget(), "copies_list", "Copies", "Every folder copy HeLab made on this computer")
        self.tree.setHeaderLabels(list(self.COLUMNS))
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.tree, 1)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)
        row = QHBoxLayout()

        def button(ident: str, text: str, tip: str, slot: Callable[[], None]) -> QPushButton:
            made = identify(QPushButton(text), f"copies_{ident}", description=tip)
            made.setToolTip(tip)
            made.clicked.connect(slot)
            row.addWidget(made)
            return made
        self.cancel_button = button("cancel", "Cancel", "Stop this copy; what is finished stays, to be resumed",
                                    self._cancel)
        self.resume_button = button("resume", "Resume", "Go on with this copy: finished files are kept and checked",
                                    self._resume)
        self.discard_button = button("discard", "Discard…", "Delete the unfinished copy; the original isn't touched",
                                     self._discard)
        self.check_button = button("check", "Check again", "Read the copy's files again and compare them with what was "
                                   "copied", self._recheck)
        self.show_button = button("show", SHOW, "Open the copy's folder", self._show)
        self.forget_button = button("forget", "Remove from list", "Take this line off the list; no folder is touched",
                                    self._forget)
        row.addStretch(1)
        self.close_button = identify(QPushButton("Close"), "copies_close")
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        self.tree.itemSelectionChanged.connect(self._selected)
        copies.changed.connect(self._changed)
        copies.cache.offlineChanged.connect(self._offline)
        self.refresh()

    def selected(self) -> Record | None:
        items = self.tree.selectedItems()
        return self.copies.records.get(str(items[0].data(0, Qt.ItemDataRole.UserRole))) if items else None

    def show_window(self, task: str = "") -> None:
        self.show()
        self.refresh()
        if task:
            self.select(task)
        self.raise_()
        self.activateWindow()

    def select(self, task: str) -> None:
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item is not None and item.data(0, Qt.ItemDataRole.UserRole) == task:
                self.tree.setCurrentItem(item)

    def showEvent(self, a0: QShowEvent | None) -> None:
        self.refresh()
        super().showEvent(a0)

    def _offline(self, _offline: bool) -> None:
        self._changed()

    def _changed(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        """Rows from ``FolderCopies``'s memory, updated in place so a selection stays."""
        ordered = self.copies.ordered()
        shown = [str(item.data(0, Qt.ItemDataRole.UserRole)) for index in range(self.tree.topLevelItemCount())
                 if (item := self.tree.topLevelItem(index)) is not None]
        if shown != [record.id for record in ordered]:
            chosen = self.selected()
            self.tree.clear()
            for record in ordered:
                item = QTreeWidgetItem()
                item.setData(0, Qt.ItemDataRole.UserRole, record.id)
                self.tree.addTopLevelItem(item)
            if chosen is not None:
                self.select(chosen.id)
            elif ordered:
                self.select(ordered[0].id)
        for index, record in enumerate(ordered):
            row = self.tree.topLevelItem(index)
            assert row is not None
            texts = (name_of(record.source), os.path.dirname(record.target),
                     byte_size(record.bytes, "disk") if record.bytes else "", when(record.created_at),
                     state_text(self.copies, record))
            for column, text in enumerate(texts):
                if row.text(column) != text:
                    row.setText(column, text)
                    row.setToolTip(column, record.target if column == 1 else text)
        self._selected()

    def _selected(self) -> None:
        record = self.selected()
        self.details.setText(details_text(self.copies, record) if record is not None else
                             "No copies yet. Right-click a folder › Copy to….")
        running = record is not None and record.id in self.copies.jobs
        self.cancel_button.setEnabled(running)
        for action, made in (("run", self.resume_button), ("discard", self.discard_button),
                             ("recheck", self.check_button), ("forget", self.forget_button)):
            made.setEnabled(record is not None and not self.copies.refusal(record.id, action))
        self.show_button.setEnabled(record is not None and record.step == "placed")

    def _said(self, why: str) -> None:
        if why:
            self.details.setText(f"Not now: {why}.")

    def _cancel(self) -> None:
        if (record := self.selected()) is not None:
            self.copies.cancel(record.id)

    def _resume(self) -> None:
        if (record := self.selected()) is not None:
            self._said(self.copies.resume(record.id))

    def _recheck(self) -> None:
        if (record := self.selected()) is not None:
            self._said(self.copies.recheck(record.id))

    def _forget(self) -> None:
        if (record := self.selected()) is not None:
            self._said(self.copies.forget(record.id))

    def _show(self) -> None:
        if (record := self.selected()) is not None and record.step == "placed":
            file_manager.show(record.target)

    def _discard(self) -> None:
        if (record := self.selected()) is not None and self.ask_discard(record):
            self._said(self.copies.discard(record.id))

    def _ask_discard(self, record: Record) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "Discard the unfinished copy?",
                          f"Delete what was copied of {name_of(record.source)} so far?", parent=self)
        box.setInformativeText(f"Only HeLab's own unfinished copy in {os.path.dirname(record.target)} is deleted. The "
                               f"original isn't touched:\n{record.source}")
        discard = box.addButton("Discard unfinished copy", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        identify_buttons(box, "copies_discard")
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is discard


__all__ = ["CopiesWindow", "CopyFolderDialog", "details_text", "found_text", "recent_text", "state_text"]

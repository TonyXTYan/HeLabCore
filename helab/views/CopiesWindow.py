"""Copy to…, Move to… and Pack into zip… (the dialogs) and Window › Copies (every copy and zip, with what can be done to it).

``CopyFolderDialog`` asks where a folder goes: a place (typed, or chosen with Qt's own dialog) and a name there. A
helper looks at both (``FolderCopies.check``) after each change, so the dialog says what would be copied, why it
can't be, or that a file changed a moment ago; Copy waits for that answer. ``PackFolderDialog`` is the same with how to
compress and which kinds of files to pack. ``CopiesWindow`` lists the copies newest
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
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

from helab.archive import methods
from helab.archive.methods import METHODS, Compression
from helab.archive.presets import PRESETS
from helab.archive.records import Record
from helab.utils import file_manager
from helab.utils.accessible import identify, identify_buttons
from helab.utils.colours import AMBER
from helab.utils.number_format import byte_size
from helab.utils.settings_defaults import (COPY_DESTINATION_SETTING, COPY_RECENT_MINUTES_SETTING, DELETABLE_SUFFIX_SETTING,
                                           ZIP_COMPRESSION_SETTING, ZIP_PRESET_SETTING, read_setting, setting)
from helab.utils.settings_store import app_settings
from helab.utils.time_format import span
from helab.utils.wheel_guard import guard_wheel
from helab.views import folder_dialog
from helab.views.folder_copies import FolderCopies, copies_needed, doing, name_of
from helab.views.ZipBenchmark import ZipBenchmarkDialog, saved_presets, speed

SHOW = "Show in Explorer" if sys.platform == "win32" else "Show in Finder" if sys.platform == "darwin" else "Show copy"
INTRO = ("HeLab copies every file, reads each one back from the destination and compares it with the original (SHA-256). "
         "The original is only read. Nothing is ever replaced.")
MOVE_INTRO = ("HeLab copies the folder, reads every file back and compares it with the original (SHA-256), then moves what it "
              "cached of the folder to the copy. The original stays until you mark it in Window › Copies and delete it yourself.")
CACHE_TIP = ("Have the copy use what HeLab cached of the original, once their files are compared; the original is read again if "
             "you load it")
PACK_INTRO = ("HeLab packs the folder into one zip file, reads every file back from it and compares it with the original "
              "(SHA-256). The folder is only read, and stays where it is.")
# The kinds of files a pack can take (``io_ops.packing.KINDS``).
KINDS = (("raw", "Raw files (d<N>.txt)"), ("txy", "MATLAB's TXY"), ("helab_txy", "HeLab's TXY"),
         ("other", "Everything else"))


def recent_seconds() -> float:
    """A file changed within this long gives a warning (0: never)."""
    try:
        return 60.0 * max(0, int(read_setting(app_settings(), COPY_RECENT_MINUTES_SETTING)))
    except (TypeError, ValueError):
        return 60.0 * int(setting(COPY_RECENT_MINUTES_SETTING).default)


def saved_compression() -> Compression:
    return Compression.known(str(read_setting(app_settings(), ZIP_COMPRESSION_SETTING))) or methods.DEFAULT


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
    TITLE, INTRO, ACTION, NOUN, IDENT = "Copy folder", INTRO, "Copy", "copy", "copy_folder"

    def __init__(self, copies: FolderCopies, source: str, parent: QWidget | None = None,
                 started: Callable[[], None] = lambda: None) -> None:
        super().__init__(parent)
        self.copies, self.source, self._started = copies, source, started
        self._token = ""
        self._found: dict[str, Any] | None = None
        self.choose: Callable[[QWidget | None, str], str] = folder_dialog.choose_folder  # (Replaced in tests.)
        self.setWindowTitle(self.TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        intro = QLabel(self.INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        origin = QLabel(source)
        origin.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        origin.setWordWrap(True)
        form.addRow(self.ACTION, origin)
        self.place = identify(QLineEdit(str(read_setting(app_settings(), COPY_DESTINATION_SETTING))), f"{self.IDENT}_place",
                              f"{self.ACTION} into", f"The folder the {self.NOUN} goes in, on any drive or share")
        self.place.setPlaceholderText("A folder on another drive")
        self.place.setMinimumWidth(420)
        self.browse = identify(QPushButton("Choose…"), f"{self.IDENT}_choose",
                               description=f"Choose the folder the {self.NOUN} goes in")
        row = QHBoxLayout()
        row.addWidget(self.place, 1)
        row.addWidget(self.browse)
        form.addRow("Into", row)
        self.name = identify(QLineEdit(self._first_name()), f"{self.IDENT}_name", f"Name of the {self.NOUN}",
                             f"The {self.NOUN}'s name; it must not exist there yet")
        form.addRow("Named", self.name)
        self._add_choices(form)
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
        identify_buttons(self.buttons, self.IDENT)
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
        guard_wheel(self)
        self._edited()

    # What packing changes

    def _first_name(self) -> str:
        return name_of(self.source)

    def _add_choices(self, form: QFormLayout) -> None:
        pass

    def _facts(self, found: dict[str, Any]) -> str:
        return found_text(found)

    def _check(self) -> str:
        return self.copies.check(self.source, self.target())

    def _begin(self) -> str:
        return self.copies.start(self.source, self.target())

    def target(self) -> str:
        """The copy's path as asked for ("" while something is missing)."""
        place, name = self.place.text().strip(), self.name.text()
        # (Not joined: a name such as ``C:x`` would take the place of the folder on Windows, not be refused.)
        return f"{os.path.normpath(place).rstrip(os.sep)}{os.sep}{name}" if place and name else ""

    def _choose(self) -> None:
        if chosen := self.choose(self, f"{self.ACTION} into"):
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
        self.ok.setText(self.ACTION)
        if self.target():
            self._say("Looking at both folders…")
            self._timer.start(self.CHECK_MS)
        else:
            self._timer.stop()
            self._say(f"Choose where the {self.NOUN} goes.")

    def _ask(self) -> None:
        if why := self.copies.in_use(self.source):
            self._say(f"Not now: {why}.", warn=True)
            self._timer.start(2000)  # (Live or a conversion may end while the dialog is open.)
            return
        self._token = self._check()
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
        self._show_found(found)

    def _show_found(self, found: dict[str, Any]) -> None:
        recent = recent_text(found, recent_seconds())
        self._say(recent, warn=bool(recent), facts=self._facts(found))
        self.ok.setText(f"{self.ACTION} anyway" if recent else self.ACTION)
        self.ok.setEnabled(True)

    def _start(self) -> None:
        if self._found is None:
            return
        if why := self._begin():
            self._say(f"Not started: {why}.", warn=True)
            return
        app_settings().setValue(COPY_DESTINATION_SETTING, os.path.dirname(self.target()))
        self.accept()
        self._started()

    def _closed(self, _result: int) -> None:
        self._timer.stop()
        self.copies.cancel_check(self._token)
        self.copies.checked.disconnect(self._checked)


class MoveFolderDialog(CopyFolderDialog):
    """Move to…: a copy that HeLab's cached data then follows. The original stays."""
    TITLE, INTRO, ACTION, NOUN, IDENT = "Move folder", MOVE_INTRO, "Move", "copy", "move_folder"

    def _facts(self, found: dict[str, Any]) -> str:
        text = super()._facts(found)
        return text if found.get("root") else (
            f"{text}\nHeLab caches nothing there, as it isn't in a data root: its cached data stays with the original. To "
            "change that, right-click a folder above it › Enable disk cache here… first.")

    def _begin(self) -> str:
        return self.copies.move(self.source, self.target())


class PackFolderDialog(CopyFolderDialog):
    """Pack into zip…: where the zip goes, how it is compressed, and which kinds of files it takes."""
    TITLE, INTRO, ACTION, NOUN, IDENT = "Pack into zip", PACK_INTRO, "Pack", "zip", "pack_folder"

    def _first_name(self) -> str:
        return f"{name_of(self.source)}.zip"

    def _add_choices(self, form: QFormLayout) -> None:
        self._checked_with = ""
        choice = saved_compression()
        self.method = identify(QComboBox(), "pack_folder_method", "Compression", "How the files are compressed")
        for method in METHODS.values():
            if methods.available(method.key):
                self.method.addItem(method.label, method.key)
        self.level = identify(QSpinBox(), "pack_folder_level", "Compression level",
                              "Low is faster, high is smaller")
        self.level_label = QLabel("Level (low: faster, high: smaller)")
        row = QHBoxLayout()
        row.addWidget(self.method)
        row.addWidget(self.level_label)
        row.addWidget(self.level)
        row.addStretch(1)
        form.addRow("Compression", row)
        self.opens = QLabel()
        self.opens.setWordWrap(True)
        form.addRow("", self.opens)
        self.kinds: dict[str, QCheckBox] = {}
        box = QVBoxLayout()
        for key, label in KINDS:
            check = identify(QCheckBox(label), f"pack_folder_{key}", description=f"Pack {label}")
            check.setChecked(True)
            check.toggled.connect(self._kinds_changed)
            self.kinds[key] = check
            box.addWidget(check)
        form.addRow("Files", box)
        self.method.currentIndexChanged.connect(self._method_changed)
        self.preset = identify(QComboBox(), "pack_folder_preset", "Preset",
                               "How to compress: your own choice, or a preset measured on your files")
        self.compare = identify(QPushButton("Compare…"), "pack_folder_compare",
                                description="Measure each method on this run and save presets")
        self.compare.setToolTip("Measure size and speed of each method on a sample of this run, and save presets")
        self.compare.clicked.connect(self._compare)
        row = QHBoxLayout()
        row.addWidget(self.preset, 1)
        row.addWidget(self.compare)
        form.insertRow(form.rowCount() - 3, "Preset", row)
        self.set_compression(choice)
        self.fill_presets(str(read_setting(app_settings(), ZIP_PRESET_SETTING)))
        self.preset.activated.connect(self._preset_chosen)
        self.level.valueChanged.connect(self._own_choice)

    def fill_presets(self, chosen: str) -> None:
        """The saved presets, ``chosen`` applied (one not saved: the user's own choice)."""
        presets = saved_presets()
        self.preset.clear()
        self.preset.addItem("My own choice below", "")
        for name, label in PRESETS.items():
            if presets is not None and (item := presets.of(name)) is not None and methods.available(item.choice.method):
                self.preset.addItem(f"{label}: {item.choice.label} ({item.ratio:.2f}× smaller, packs {speed(item.pack_speed)}, "
                                    f"reads {speed(item.read_speed)})", name)
        if presets is not None:
            self.preset.setToolTip(f"Measured on {presets.folder}, {when(presets.measured_at)}, with zips in {presets.drive}")
        self.preset.setCurrentIndex(max(0, self.preset.findData(chosen)))
        self._preset_chosen()

    def _preset_chosen(self, *_: object) -> None:
        name = str(self.preset.currentData() or "")
        presets = saved_presets()
        if name and presets is not None:
            self.set_compression(Compression.parse(presets.choices[name]))
            self.preset.setCurrentIndex(self.preset.findData(name))  # (Setting the method made it an own choice.)

    def _own_choice(self) -> None:
        self.preset.setCurrentIndex(0)

    def _compare(self) -> None:
        dialog = ZipBenchmarkDialog(self.copies, self.source, self)
        # Closing without saving keeps what is chosen here; closing this window stops a comparison.
        dialog.finished.connect(lambda _result: self.fill_presets(str(
            read_setting(app_settings(), ZIP_PRESET_SETTING) if dialog.saved_any else self.preset.currentData() or "")))
        self.finished.connect(dialog.close)
        dialog.show()

    def compression(self) -> Compression:
        key = str(self.method.currentData())
        return Compression(key, self.level.value() if METHODS[key].levels else 0)

    def set_compression(self, choice: Compression) -> None:
        index = self.method.findData(choice.method)
        if index < 0:
            choice, index = methods.DEFAULT, self.method.findData(methods.DEFAULT.method)
        self.method.setCurrentIndex(index)
        self._method_changed()
        if choice.kind.levels:
            self.level.setValue(choice.level)

    def _method_changed(self) -> None:
        method = METHODS[str(self.method.currentData())]
        levels = method.levels
        self.level.setVisible(levels is not None)
        self.level_label.setVisible(levels is not None)
        if levels is not None:
            self.level.setRange(*levels)
            self.level.setValue(method.default)
        self.opens.setText(method.opens)
        if hasattr(self, "preset"):
            self._own_choice()
        if self._checked_with and (method.key == "store") != (self._checked_with == "store"):
            self._edited()  # (Only a store's size is known before, so only its space is checked.)

    def _kinds_changed(self) -> None:
        """What is packed is another set of files: whether it fits, or one is still being written, is looked at again."""
        found = self._found
        self._edited()
        if found is not None:
            self._facts(found)

    def chosen_kinds(self) -> list[str]:
        return [key for key, check in self.kinds.items() if check.isChecked()]

    def target(self) -> str:
        found = super().target()
        return found if not found or found.lower().endswith(".zip") else f"{found}.zip"

    def _facts(self, found: dict[str, Any]) -> str:
        kinds: dict[str, list[int]] = found.get("kinds") or {}
        for key, label in KINDS:
            files, size = kinds.get(key, [0, 0])
            self.kinds[key].setText(f"{label}: {files:,} · {byte_size(size, 'disk')}" if files else f"{label}: none")
        taken = [kinds.get(key, [0, 0]) for key in self.chosen_kinds()]
        return found_text({**found, "files": sum(files for files, _ in taken), "bytes": sum(size for _, size in taken)})

    def _show_found(self, found: dict[str, Any]) -> None:
        super()._show_found(found)
        kinds: dict[str, list[int]] = found.get("kinds") or {}
        left = [key for key, _ in KINDS if key in kinds and not self.kinds[key].isChecked()]
        if not any(kinds.get(key, [0, 0])[0] for key in self.chosen_kinds()):
            self.ok.setEnabled(False)
            self._say("Choose at least one kind of file that is there.", warn=True, facts=self.facts.text())
        elif left:
            note = "This zip won't hold the whole folder, so it doesn't replace it."
            self._say("\n".join(filter(None, (note, self.message.text()))), warn=True, facts=self.facts.text())

    def _check(self) -> str:
        self._checked_with = self.compression().method
        return self.copies.check(self.source, self.target(), self._checked_with, self.chosen_kinds())

    def _begin(self) -> str:
        why = self.copies.pack(self.source, self.target(), str(self.compression()), self.chosen_kinds())
        if not why:
            preset = str(self.preset.currentData() or "")
            app_settings().setValue(ZIP_PRESET_SETTING, preset)
            if not preset:
                app_settings().setValue(ZIP_COMPRESSION_SETTING, str(self.compression()))
        return why


def when(seconds: float) -> str:
    return time.strftime("%d %b %Y %H:%M", time.localtime(seconds)) if seconds else ""


def state_text(copies: FolderCopies, record: Record) -> str:
    """One copy's state, as its row says it."""
    job = copies.jobs.get(record.id)
    if job is not None:
        progress, request = job.progress, job.request
        if job.owner:
            return f"Copied; {doing(record, job.action).lower()}"
        if request is None or request.lane == "":
            return f"{doing(record, job.action)}: queued"
        text = doing(record, job.action)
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
        return f"{'Packed' if record.kind == 'pack' else 'Copied'}; checked {when(record.verified_at)}" + (
            ", but dates or files changed since" if record.drift else "")
    return "Unfinished: Resume or discard it"


def details_text(copies: FolderCopies, record: Record) -> str:
    """The lines under the list for the selected copy."""
    lines = [f"From {record.source}", f"To {record.target}", state_text(copies, record),
             f"Started {when(record.created_at)}" + (
                 f" · {record.files:,} files · {byte_size(record.bytes, 'disk')}" if record.files else "")]
    if record.kind == "pack":
        packed = record.packed_bytes
        lines[-1] += (f" in {byte_size(packed, 'disk')} ({record.bytes / packed:.2f}× smaller)"
                      if packed and record.step in ("verified", "placed") else "")
        named = str(record.options.get("compression") or "store")
        choice = Compression.known(named)
        lines.append(f"Compression: {choice.label if choice is not None else f'{named} (not known to this HeLab)'}")
        if record.left_out:
            lines.append(f"Not the whole folder: {record.left_out:,} files of kinds you left out aren't in it.")
    if record.step == "placed":
        lines.append("Each file was read back from the destination's disk." if record.from_disk else
                     "Each file was read back, though this computer may have answered from its memory: "
                     "Check again after a restart to be sure of the disk.")
        if not record.dates_exact:
            lines.append("That drive keeps files' dates more coarsely, so HeLab reads the copy afresh rather than "
                         "using data cached for the original, and shot times may be up to 2 s off."
                         + (" So it doesn't count as a copy before the original is marked." if record.dates_coarse else ""))
        if record.drift:
            lines.append(f"Besides, {record.drift}." if record.error else
                         f"The files' contents are what was copied, but {record.drift}.")
        if record.cache_note:
            lines.append(record.cache_note)
        if record.original:
            lines.append(f"The original is marked as deletable: {record.original}")
        if said := copies.said.get(record.id):
            lines.append(said)
        if record.skipped:
            lines.append(f"{record.skipped:,} system files (.DS_Store, Thumbs.db…) stayed behind.")
    return "\n".join(lines)


class MarkDialog(QDialog):
    """Asks for the folder's name before its original is renamed to say it may be deleted."""

    def __init__(self, copies: FolderCopies, record: Record, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.wanted = name_of(record.source)
        suffix = str(read_setting(app_settings(), DELETABLE_SUFFIX_SETTING))
        self.setWindowTitle("Mark the original as deletable?")
        layout = QVBoxLayout(self)
        found, needed = copies.copies_of(record), copies_needed()
        places = "\n".join(f"• {other.target} ({'a zip, ' if other.kind == 'pack' else ''}checked {when(other.verified_at)})"
                           for other in found)
        self.short = copies.copies_short(record)
        text = QLabel(f"HeLab reads {'the copies' if needed > 1 else 'the copy'} again, then every file of the original, and compares "
                      "them with what was copied. That takes as long as copying did. Only if all is well, it renames the "
                      f"original:\n\n{record.source}\nto “{self.wanted}{suffix}”\n\n{record.files:,} files, "
                      f"{byte_size(record.bytes, 'disk')}. Nothing is deleted: that stays yours to do.\n\n"
                      f"Checked copies besides the original: {len(found)} of the {needed} needed.\n{places}\n\n"
                      "HeLab counts places and can't tell whether they are on one drive. Before you delete the original, have "
                      "checked copies on separate drives, since copies on one drive are lost together."
                      + ("" if record.cache_at or record.kind == "pack" else
                         "\n\nWhat HeLab cached of the original stays under its old name. To have the copy use it, press "
                         "Move cached data first."))
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        self.missing = QLabel(f"Not yet: {self.short}. Make another with Copy to… or Pack into zip…, best on another "
                              "drive." if self.short else "")
        self.missing.setWordWrap(True)
        self.missing.setStyleSheet(f"color: {AMBER};")
        self.missing.setVisible(bool(self.short))
        layout.addWidget(self.missing)
        self.typed = identify(QLineEdit(), "mark_original_name", "Folder's name", "Type the folder's name to confirm")
        form = QFormLayout()
        form.addRow(f"Type {self.wanted} to confirm", self.typed)
        layout.addLayout(form)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        identify_buttons(self.buttons, "mark_original")
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert ok is not None
        self.ok = ok
        self.ok.setText("Check, then rename")
        self.ok.setEnabled(False)
        self.typed.setEnabled(not self.short)
        self.typed.textChanged.connect(lambda name: self.ok.setEnabled(name == self.wanted and not self.short))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)


class CopiesWindow(QDialog):
    """Window › Copies. Not modal; reads nothing."""
    COLUMNS = ("Folder", "To", "Size", "Started", "State")

    def __init__(self, copies: FolderCopies, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.copies = copies
        self.ask_discard: Callable[[Record], bool] = self._ask_discard  # (Replaced in tests.)
        self.ask_mark: Callable[[Record], bool] = self._ask_mark
        self.ask_forget: Callable[[Record], bool] = self._ask_forget
        self.setWindowTitle("Copies")
        self.setModal(False)
        self.resize(860, 380)
        layout = QVBoxLayout(self)
        self.tree = identify(QTreeWidget(), "copies_list", "Copies", "Every folder HeLab copied or packed on this computer")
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
        self.mark_button = button("mark", "Mark original…", "Rename the original to say it may be deleted, after "
                                  "everything is checked again; nothing is deleted", self._mark)
        self.cache_button = button("cache", "Move cached data", CACHE_TIP, self._follow)
        self.show_button = button("show", SHOW, "Open the copy's folder, or the folder a zip is in", self._show)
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
                             "No copies yet. Right-click a folder › Copy to…, Move to… or Pack into zip….")
        running = record is not None and record.id in self.copies.jobs
        self.cancel_button.setEnabled(running)
        for action, made in (("run", self.resume_button), ("discard", self.discard_button),
                             ("recheck", self.check_button), ("forget", self.forget_button)):
            made.setEnabled(record is not None and not self.copies.refusal(record.id, action))
        marked = record is not None and bool(record.original)
        self.mark_button.setText("Undo mark" if marked else "Mark original…")
        why = self.copies.refusal(record.id, "unmark" if marked else "mark") if record is not None else "Nothing selected"
        self.mark_button.setEnabled(not why)
        self.mark_button.setToolTip(f"Not now: {why}" if why else "Give the original its own name back" if marked else
                                    "Rename the original to say it may be deleted, after everything is checked again; "
                                    "nothing is deleted")
        why = self.copies.refusal(record.id, "cache") if record is not None else "Nothing selected"
        self.cache_button.setEnabled(not why)
        self.cache_button.setToolTip(f"Not now: {why}" if why else CACHE_TIP)
        self.show_button.setEnabled(record is not None and record.step == "placed")

    def _follow(self) -> None:
        if (record := self.selected()) is not None:
            self._said(self.copies.follow(record.id))

    def _mark(self) -> None:
        record = self.selected()
        if record is None:
            return
        if record.original:
            self._said(self.copies.unmark(record.id))
        elif self.ask_mark(record):
            self._said(self.copies.mark(record.id))

    def _ask_mark(self, record: Record) -> bool:
        return MarkDialog(self.copies, record, self).exec() == QDialog.DialogCode.Accepted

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
        record = self.selected()
        if record is not None and (not self.copies.last_to_know(record) or self.ask_forget(record)):
            self._said(self.copies.forget(record.id))

    def _ask_forget(self, record: Record) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "Remove from the list?",
                          f"The original of {name_of(record.source)} is marked as deletable, and no other line here can undo "
                          "that.", parent=self)
        box.setInformativeText(f"No folder is touched. The original stays:\n{record.original}\n\nTo give it its name back later, "
                               f"rename it yourself to “{name_of(record.source)}”.")
        remove = box.addButton("Remove from list", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        identify_buttons(box, "copies_forget")
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is remove

    def _show(self) -> None:
        if (record := self.selected()) is not None and record.step == "placed":
            # (A zip's folder: opening the zip itself may unpack it.)
            file_manager.show(os.path.dirname(record.target) if record.kind == "pack" else record.target)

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


__all__ = ["CopiesWindow", "CopyFolderDialog", "MarkDialog", "MoveFolderDialog", "PackFolderDialog", "details_text", "found_text", "recent_text", "state_text"]

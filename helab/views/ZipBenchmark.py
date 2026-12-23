"""Compare zip settings…: how each compression does on the user's own run and drive, and the presets from it.

``ZipBenchmark`` (one per app, ``FolderCopies.benchmark``) runs the helper (``io_ops.zip_benchmark``) and keeps its numbers;
it deletes the test zips of a helper that was stopped, now or when the window next opens. ``ZipBenchmarkDialog`` shows
them as they come, says which would be each preset, and saves the presets and which one packing uses. Nothing
is measured or saved unless the user presses the button for it.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any
from uuid import uuid4

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from helab.archive.methods import Compression
from helab.archive.presets import CANDIDATES, PRESETS, Measured, Presets, pick
from helab.utils.accessible import identify
from helab.utils.colours import AMBER
from helab.utils.io_service import IORequest
from helab.utils.number_format import byte_size, byte_unit
from helab.utils.settings_defaults import (COPY_DESTINATION_SETTING, ZIP_PRESET_SETTING, ZIP_PRESETS_SETTING,
                                           ZIP_SCRATCH_SETTING, read_setting)
from helab.utils.settings_store import app_settings
from helab.utils.time_format import span
from helab.utils.wheel_guard import guard_wheel
from helab.views import folder_dialog
from helab.views.folder_copies import FolderCopies, name_of

SAMPLE_MB, SAMPLE_MOST_MB = 64, 1024
INTRO = ("Packs a sample of this run with each method on this computer, writes it to the drive below and reads it back, "
         "then deletes it. The run is only read. For numbers that mean something, let nothing else keep the computer "
         "or the drive busy.")


MAX_SCRATCH = 50  # Notes of test zips kept (a drive that never comes back).


def saved_presets() -> Presets | None:
    return Presets.from_json(str(read_setting(app_settings(), ZIP_PRESETS_SETTING)))


def benchmark_of(copies: FolderCopies) -> ZipBenchmark:
    """The app's, made when first asked for."""
    if not isinstance(copies.benchmark, ZipBenchmark):
        copies.benchmark = ZipBenchmark(copies)
    return copies.benchmark


def noted_scratch() -> list[dict[str, str]]:
    """Where comparisons left test zips that nothing has said are gone yet: each one's folder and id."""
    try:
        found: Any = json.loads(str(read_setting(app_settings(), ZIP_SCRATCH_SETTING)) or "[]")
        return [{"place": str(one["place"]), "id": str(one["id"])} for one in found]
    except (KeyError, TypeError, ValueError):
        return []


def note_scratch(noted: list[dict[str, str]]) -> None:
    app_settings().setValue(ZIP_SCRATCH_SETTING, json.dumps(noted[-MAX_SCRATCH:]) if noted else "")


class ZipBenchmark(QObject):
    changed = pyqtSignal()

    def __init__(self, copies: FolderCopies) -> None:
        super().__init__(copies)
        self.copies, self.service = copies, copies.service
        self.owner = f"zip-benchmark-{uuid4().hex}"
        self.source = self.place = self.task = ""
        self.running = False
        self.now = ""  # The compression measured now.
        self.error = ""
        self.sample: dict[str, Any] | None = None
        self.measured: list[Measured] = []
        self.finished_at = 0.0
        self._generation = 0
        self.service.resultReady.connect(self._event)

    def start(self, source: str, place: str, sample_bytes: int) -> str:
        """Measure on ``source`` with test zips in ``place``; why it wasn't started ("" when it was)."""
        if self.running:
            return "A comparison is already running"
        if why := self.copies.in_use(source):
            return why
        self.clean_leftover()
        self._generation += 1
        self.source, self.place, self.task = source, place, uuid4().hex
        # Noted first, so that whatever stops the helper or HeLab, the test zips can still be found.
        # Those of earlier ones stay noted: their drive may be away now.
        note_scratch([*noted_scratch(), {"place": place, "id": self.task}])
        if not self.service.submit(self.owner, self._generation, source, "zip_benchmark",
                                   {"action": "run", "place": place, "id": self.task, "choices": list(CANDIDATES),
                                    "sample_bytes": sample_bytes}, timeout=300.0):
            note_scratch([one for one in noted_scratch() if one["id"] != self.task])
            return "HeLab's work queue is full. Try again in a moment."
        self.running, self.now, self.error, self.sample, self.finished_at = True, "", "", None, 0.0
        self.measured = []
        self.changed.emit()
        return ""

    def cancel(self) -> None:
        if self.running:
            self.service.cancel(self.owner)

    def clean_leftover(self) -> None:
        """Delete the test zips of earlier comparisons that nothing has said are gone."""
        if self.running or self.service.offline:
            return
        for one in noted_scratch():
            self.service.submit(f"{self.owner}:clean:{one['id']}", 0, one["place"], "zip_benchmark",
                                {"action": "clean", **one})

    def _event(self, request: IORequest, event: dict[str, Any]) -> None:
        if not request.owner.startswith(self.owner):
            return
        kind = event["kind"]
        if kind == "zip_benchmark_cleaned":
            if event["gone"]:
                note_scratch([one for one in noted_scratch() if one["id"] != str(event["id"])])
            return
        if request.owner != self.owner or request.generation != self._generation or not self.running:
            return
        if kind == "zip_benchmark_sample":
            self.sample = event
        elif kind == "zip_benchmark_started":
            self.now = str(event["compression"])
        elif kind == "zip_benchmark_result":
            self.measured.append(Measured(**event["measured"]))
        elif kind in ("done", "error", "cancelled"):
            self.running, self.now = False, ""
            self.finished_at = time.time()
            self.error = str(event.get("message") or "") if kind == "error" else ""
            self.clean_leftover()
        self.changed.emit()

    def presets(self, everywhere: bool) -> Presets | None:
        """What would be saved now (None before anything can be picked)."""
        choices = pick(self.measured, everywhere)
        if not choices or self.running:
            return None
        return Presets(choices, tuple(self.measured), everywhere, self.finished_at, name_of(self.source), self.place)


def speed(value: float) -> str:
    return f"{byte_size(value, 'disk')}/s"


def pack_time(item: Measured, sample: dict[str, Any]) -> float:
    """Seconds to pack the whole run: read and packed at the slower of the two speeds, then read back once."""
    slower = min(filter(None, (item.pack_speed, float(sample["source_speed"]))), default=0.0)
    if not slower or not item.read_speed:
        return 0.0
    return float(sample["run_bytes"]) / slower + float(sample["run_bytes"]) / item.read_speed


class ZipBenchmarkDialog(QDialog):
    """Not modal. Closing it stops a comparison that runs."""
    COLUMNS = ("Method", "Size", "Packs", "Reads", "This run would be", "Pack in about", "Opens in Explorer, macOS",
               "Preset")

    def __init__(self, copies: FolderCopies, source: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.benchmark = benchmark_of(copies)
        self.source = source
        self.setWindowTitle("Compare zip settings")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(900, 520)
        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        run = QLabel(source)
        run.setWordWrap(True)
        run.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("Run", run)
        self.place = identify(QLineEdit(str(read_setting(app_settings(), COPY_DESTINATION_SETTING))), "zip_benchmark_place",
                              "Test zips go in", "A folder on the drive your zips go to; the test zips are deleted again")
        self.browse = identify(QPushButton("Choose…"), "zip_benchmark_choose", description="Choose the folder for test zips")
        self.browse.clicked.connect(self._choose)
        row = QHBoxLayout()
        row.addWidget(self.place, 1)
        row.addWidget(self.browse)
        form.addRow("Test on", row)
        self.sample_size = identify(QSpinBox(), "zip_benchmark_sample", "Sample size", "How much of the run to measure with")
        self.sample_size.setRange(8, SAMPLE_MOST_MB)
        self.sample_size.setValue(SAMPLE_MB)
        self.unit, unit = byte_unit(2, "disk")
        self.sample_size.setSuffix(f" {unit}")
        self.start_button = identify(QPushButton("Compare"), "zip_benchmark_start",
                                     description="Measure each method on a sample of the run")
        self.start_button.clicked.connect(self._start)
        self.stop_button = identify(QPushButton("Stop"), "zip_benchmark_stop", description="Stop and delete the test zips")
        self.stop_button.clicked.connect(self.benchmark.cancel)
        row = QHBoxLayout()
        row.addWidget(self.sample_size)
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        form.addRow("Sample", row)
        layout.addLayout(form)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.tree = identify(QTreeWidget(), "zip_benchmark_results", "Results", "Each method's size and speeds")
        self.tree.setHeaderLabels(list(self.COLUMNS))
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.tree, 1)
        self.everywhere = identify(QCheckBox("Presets: only methods that Windows Explorer and macOS open by themselves"),
                                   "zip_benchmark_everywhere",
                                   description="Leave out methods that need 7-Zip or HeLab to open")
        self.everywhere.setChecked(True)
        self.everywhere.toggled.connect(self._choice_changed)
        layout.addWidget(self.everywhere)
        self.uses = identify(QComboBox(), "zip_benchmark_uses", "Packing uses", "The preset Pack into zip… starts with")
        self.uses.activated.connect(self._choice_changed)
        self.save_button = identify(QPushButton("Save presets"), "zip_benchmark_save",
                                    description="Save the three presets, and which one packing uses")
        self.save_button.clicked.connect(self._save)
        close = identify(QPushButton("Close"), "zip_benchmark_close")
        close.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addWidget(QLabel("Packing uses"))
        row.addWidget(self.uses)
        row.addWidget(self.save_button)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
        guard_wheel(self)
        self.benchmark.changed.connect(self.refresh)
        self.finished.connect(self._closed)
        self._saved = False  # What is chosen now is saved.
        self.saved_any = False
        self.benchmark.clean_leftover()
        self.refresh()

    def _choose(self) -> None:
        if chosen := folder_dialog.choose_folder(self, "Test zips go in"):
            self.place.setText(os.path.normpath(chosen))

    def _say(self, text: str, warn: bool = False) -> None:
        self.message.setText(text)
        self.message.setStyleSheet(f"color: {AMBER};" if warn else "")

    def _start(self) -> None:
        self._saved = False
        place = self.place.text().strip()
        why = "Choose a full folder path to test on" if not os.path.isabs(place) else self.benchmark.start(
            self.source, os.path.normpath(place), self.sample_size.value() * self.unit)
        if why:
            self._say(f"{why}.", warn=True)

    def _mine(self) -> bool:
        """Whether the numbers kept are this run's."""
        return self.benchmark.source == self.source

    def refresh(self, *_: object) -> None:
        benchmark = self.benchmark
        mine, running = self._mine(), benchmark.running
        measured = benchmark.measured if mine else []
        presets = pick(measured, self.everywhere.isChecked())
        sample = benchmark.sample if mine else None
        self.tree.clear()
        for item in measured:
            size = f"{item.packed / item.bytes:.0%}" if item.bytes else ""
            texts = [item.choice.label, f"{size} ({item.ratio:.2f}× smaller)", speed(item.pack_speed), speed(item.read_speed),
                     "", "", "yes" if item.choice.kind.everywhere else "may not",
                     ", ".join(PRESETS[name] for name, choice in presets.items() if choice == item.compression)]
            if sample is not None and item.bytes:
                texts[4] = byte_size(int(sample["run_bytes"] * item.packed / item.bytes), "disk")
                texts[5] = span(pack_time(item, sample))
            self.tree.addTopLevelItem(QTreeWidgetItem(texts))
        for column in range(len(self.COLUMNS)):
            self.tree.resizeColumnToContents(column)
        self._message(sample if mine else None, running and mine)
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        chosen = self.uses.currentData() or str(read_setting(app_settings(), ZIP_PRESET_SETTING)) or "smallest"
        self.uses.clear()
        for name, choice in presets.items():
            self.uses.addItem(f"{PRESETS[name]}: {Compression.parse(choice).label}", name)
        self.uses.setCurrentIndex(max(0, self.uses.findData(chosen)))
        ready = bool(presets) and not running and mine
        self.uses.setEnabled(ready)
        self.save_button.setEnabled(ready and not self._saved)

    def _message(self, sample: dict[str, Any] | None, running: bool) -> None:
        benchmark = self.benchmark
        if benchmark.error and self._mine():
            self._say(benchmark.error, warn=True)
            return
        if sample is None:
            self._say("Reading the sample…" if running else "")
            return
        text = (f"Sample: {sample['files']:,} of {sample['run_files']:,} files, {byte_size(int(sample['bytes']), 'disk')} of "
                f"{byte_size(int(sample['run_bytes']), 'disk')}, read from the run's drive at {speed(sample['source_speed'])}. "
                f"Packing used {sample['cores']} core{'' if sample['cores'] == 1 else 's'}, reading one.")
        if running and benchmark.now:
            text += f"\nMeasuring {Compression.parse(benchmark.now).label}…"
        elif benchmark.measured and not all(item.from_disk for item in benchmark.measured):
            text += "\nThis computer may have read the zips from its memory, so reading may look faster than the drive is."
        if self._saved:
            text += "\nSaved: Pack into zip… offers these presets."
        self._say(text)

    def _choice_changed(self, *_: object) -> None:
        self._saved = False
        self.refresh()

    def _save(self) -> None:
        presets = self.benchmark.presets(self.everywhere.isChecked()) if self._mine() else None
        if presets is None:
            return
        app_settings().setValue(ZIP_PRESETS_SETTING, presets.to_json())
        app_settings().setValue(ZIP_PRESET_SETTING, str(self.uses.currentData() or ""))
        self._saved = self.saved_any = True
        self.refresh()

    def _closed(self, _result: int) -> None:
        self.benchmark.changed.disconnect(self.refresh)
        if self._mine():
            self.benchmark.cancel()

    def closeEvent(self, a0: Any) -> None:
        self.done(0)
        super().closeEvent(a0)


__all__ = ["ZipBenchmark", "ZipBenchmarkDialog", "benchmark_of", "pack_time", "saved_presets", "speed"]

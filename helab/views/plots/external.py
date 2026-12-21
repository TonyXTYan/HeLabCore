"""Modeless manual runs for trusted local MATLAB and Wolfram scripts."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSlot
from PyQt6.QtWidgets import (QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QPushButton, QSpinBox, QVBoxLayout, QWidget)

from helab.analysis.dataset_view import DatasetView
from helab.analysis.results import AnalysisResult
from helab.analysis.runner import get_external_runner
from helab.scripts import external as runtime
from helab.scripts.external import ExternalAnalysis, LANGUAGES, MAX_SCRIPT, PROGRAMS
from helab.utils.accessible import identify
from helab.utils.settings_defaults import EXTERNAL_TIME_LIMIT, MATLAB_PATH, WOLFRAM_PATH, read_setting
from helab.utils.settings_store import app_settings


class ExternalScriptDialog(QDialog):
    """Run only on request. Each click captures the current tab and script revision."""

    def __init__(self, path: Path, current: Callable[[], DatasetView | None], parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.path, self.current = path, current
        self.runner = get_external_runner()
        self.runner.finished.connect(self._finished)
        self.finished.connect(self.cancel)
        self.job = ""
        self.script: ExternalAnalysis | None = None
        self.plot: QWidget | None = None
        suffix = path.suffix.lower()
        self.key = MATLAB_PATH if suffix == ".m" else WOLFRAM_PATH
        self.setWindowTitle(f"{path.name} · {LANGUAGES[suffix]}")
        self.resize(630, 480)
        layout = QVBoxLayout(self)
        title = QLabel(str(path))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(title)
        hint = QLabel("Run only trusted code. Each run reads the saved script and sends selected events "
                      "from the current tab to a local process with your user permissions.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        layout.addLayout(form)
        row = QHBoxLayout()
        self.program = identify(QLineEdit(), "external_runtime", "Runtime executable")
        self.program.setPlaceholderText(f"Detect {PROGRAMS[suffix]} automatically")
        self.program.setText(str(read_setting(app_settings(), self.key)))
        row.addWidget(self.program)
        self.browse = identify(QPushButton("Browse…"), "external_browse")
        self.browse.clicked.connect(self._choose)
        row.addWidget(self.browse)
        form.addRow("Executable", row)
        shots = QHBoxLayout()
        self.first = identify(QSpinBox(), "external_first", "First shot")
        self.last = identify(QSpinBox(), "external_last", "Last shot")
        for field, text in ((self.first, "First"), (self.last, "Last")):
            field.setRange(0, 1_000_000_000)
            field.setSpecialValueText(text)
        shots.addWidget(self.first)
        shots.addWidget(QLabel("through"))
        shots.addWidget(self.last)
        form.addRow("Shots", shots)
        self.limit = identify(QSpinBox(), "external_time_limit", "Time limit")
        self.limit.setRange(runtime.MIN_TIMEOUT, runtime.MAX_TIMEOUT)
        self.limit.setSingleStep(60)
        self.limit.setSuffix(" s")
        self.limit.setToolTip("Stop a run that takes longer. MATLAB alone can take 10–30 s to start.")
        self.limit.setValue(int(runtime.timeout_seconds(read_setting(app_settings(), EXTERNAL_TIME_LIMIT))))
        form.addRow("Time limit", self.limit)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.run_button = identify(QPushButton("Run on current tab"), "external_run")
        self.run_button.clicked.connect(self.run)
        self.cancel_button = identify(QPushButton("Cancel"), "external_cancel")
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.setEnabled(False)
        controls.addWidget(self.run_button)
        controls.addWidget(self.cancel_button)
        self.status = identify(QLabel("Save edits in your editor, then click Run."), "external_status")
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(115)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.area = QVBoxLayout()
        layout.addLayout(self.area, 1)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)

    def _choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a local runtime executable")
        if path:
            self.program.setText(path)

    def _busy(self, running: bool) -> None:
        for widget in (self.run_button, self.program, self.browse, self.first, self.last, self.limit):
            widget.setEnabled(not running)
        self.cancel_button.setEnabled(running)

    @pyqtSlot()
    def run(self) -> None:
        if self.job:
            return
        self.status.setToolTip("")
        view = self.current()
        if view is None:
            self.status.setText("Load data in the current tab first.")
            return
        first, last = self.first.value(), self.last.value()
        if last and first > last:
            self.status.setText("The first shot must be at or before the last shot.")
            return
        values = {"shots": "range", "first_shot": first, "last_shot": last}
        override = self.program.text().strip()
        try:
            # Capture a bounded local file once so edits while queued cannot change this run.
            if not self.path.is_file() or self.path.is_symlink():
                raise ValueError("Choose a regular local script file.")
            with self.path.open("rb") as stream:
                source = stream.read(MAX_SCRIPT + 1)
            if not source.strip() or len(source) > MAX_SCRIPT:
                raise ValueError("Choose a nonempty script up to 1 MiB.")
            script = ExternalAnalysis(self.path, source, override, runtime.timeout_seconds(self.limit.value()))
            ctx = self.runner.prepare(script, script.get_metadata(), "Run", view, values)
            # Job counters are per runner. Activity combines both queues.
            ctx = replace(ctx, job_id="external-" + ctx.job_id)
            self.runner.enqueue(script, ctx)
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        self.script = script
        self.job = ctx.job_id
        self._busy(True)
        self.status.setText(f"Submitted · {view.key.short()} · {ctx.analysis.file_hash[:12]}")

    @pyqtSlot()
    def cancel(self) -> None:
        if self.job:
            self.runner.cancel(self.job)
            self.status.setText("Cancelling…")
            self.cancel_button.setEnabled(False)

    @pyqtSlot(object)
    def _finished(self, result: AnalysisResult) -> None:
        if result.job_id != self.job or self.script is None:
            return
        self.job = ""
        self._busy(False)
        if result.state != "completed":
            note = " Previous plot retained." if self.plot is not None else ""
            error = result.error or "Cancelled."
            self.status.setText(note.strip() + (" " if note else "") + error[-350:])
            self.status.setToolTip(error)
            return
        try:
            pane = self.script.render(result, self)
        except Exception as error:
            self.status.setText(f"Could not draw the result. {error}")
            return
        if self.plot is not None:
            self.area.removeWidget(self.plot)
            self.plot.deleteLater()
        self.plot = pane
        self.area.addWidget(pane)
        app_settings().setValue(self.key, self.script.override)
        app_settings().setValue(EXTERNAL_TIME_LIMIT, int(self.script.timeout))
        self.status.setText(f"Completed in {result.finished_at - result.started_at:.1f} s · {result.data.executable}")
        self.caption.setText(f"{result.input.short()} · shots {self.first.text()}–{self.last.text()} · "
                             f"script {result.analysis.file_hash[:12]}")

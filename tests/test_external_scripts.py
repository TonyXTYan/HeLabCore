"""External scripts use a local stand-in executable unless the real runtimes are requested."""
from __future__ import annotations

from collections.abc import Iterator
import os
import subprocess
from pathlib import Path
import sys

import numpy as np
import pytest
import pyqtgraph as pg
from PyQt6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from helab.analysis.dataset_view import DatasetView, build_view
from helab.analysis.results import AnalysisContext
from helab.analysis.runner import AnalysisRunner
from helab.scripts import external, templates
from helab.utils import file_manager
from helab.utils.constants import SYNTHETIC_SHOTS
from helab.utils import settings_defaults
from helab.utils.settings_defaults import read_setting
from helab.utils.settings_store import app_settings
from helab.views.plots import external as ui
from helab.views.plots.script_tree import TreePanelWidget
from test_analysis import dataset


@pytest.fixture
def view() -> DatasetView:
    folder = Path(SYNTHETIC_SHOTS)
    return build_view(dataset(shots={i: np.loadtxt(folder / f"d_txy_forc{i}.txt", delimiter=",")
                                     for i in (1, 2, 3)}))


@pytest.fixture
def window(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, view: DatasetView) -> Iterator[TreePanelWidget]:
    panel = TreePanelWidget()
    qtbot.addWidget(panel)
    runner = AnalysisRunner()
    monkeypatch.setattr(ui, "get_external_runner", lambda: runner)
    yield panel
    runner.stop()  # (Its worker thread, whatever the test left running.)


def open_script(panel: TreePanelWidget, view: DatasetView, path: Path) -> ui.ExternalScriptDialog:
    panel.add_file(str(path))
    dialog = panel.findChild(ui.ExternalScriptDialog)
    assert dialog is not None
    dialog.current = lambda: view
    return dialog


def wait(qtbot: QtBot, dialog: ui.ExternalScriptDialog, timeout: int = 15000) -> None:
    qtbot.waitUntil(lambda: not dialog.job, timeout=timeout)


def check_plot(dialog: ui.ExternalScriptDialog, first: int) -> None:
    assert isinstance(dialog.plot, pg.PlotWidget), dialog.status.text()
    line, = dialog.plot.listDataItems()
    x, y = line.getData()
    np.testing.assert_array_equal(x, list(range(first, 4)))
    np.testing.assert_allclose(y, [100, 120, 110][first-1:], atol=0.001, rtol=0)
    assert dialog.plot.getAxis("left").labelText == "Mean T (ms)"


# The child checks exactly what it receives. No installation or licence is needed.
FAKE = """
from pathlib import Path
import csv
rows = list(csv.reader(Path("selected.csv").read_text().splitlines()))
ids = list(csv.reader(Path("shots.csv").read_text().splitlines()))
assert ids == [['2','24'],['3','18']]
assert len(rows) == 42 and len(rows[0]) == 4 and rows[0][0] == '2'
assert all(row[0] in ('2','3') for row in rows)
assert not Path('neighbour.py').exists()
Path('curve.csv').write_text('2,120\\n3,110\\n')
Path('labels.txt').write_text('Shot number\\nMean T (ms)\\n')
"""


@pytest.mark.parametrize(("suffix", "action", "source"), [
    (".m", "new_script_matlab", templates.MATLAB), (".wls", "new_script_wolfram", templates.WOLFRAM)
], ids=["matlab", "wolfram"])
def test_manual_run_and_recovery(window: TreePanelWidget, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
                                 tmp_path: Path, view: DatasetView, suffix: str, action: str, source: str) -> None:
    path = tmp_path / ("two words" + suffix)
    (tmp_path / "neighbour.py").write_text("raise AssertionError")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    monkeypatch.setattr(file_manager, "launch", lambda *a: True)
    window._fill_folders_menu()
    next(a for a in window.folders_menu.actions() if a.objectName() == action).trigger()
    dialog = window.findChild(ui.ExternalScriptDialog)
    assert dialog is not None and path.read_text() == source
    assert not dialog.job and not window.script_manager.folders()
    dialog.run_button.click()
    assert "Load data" in dialog.status.text()
    dialog.current = lambda: view
    dialog.first.setValue(2)
    dialog.program.setText(str(tmp_path / "missing"))
    dialog.run_button.click()
    wait(qtbot, dialog)
    assert "Cannot find" in dialog.status.text()
    assert not read_setting(app_settings(), dialog.key)
    dialog.program.setText(sys.executable)
    work_dirs: list[Path] = []

    def command(program: str, ext: str, work: Path) -> list[str]:
        work_dirs.append(work)
        assert program == sys.executable and ext == suffix
        return [program, "-I", "helab_analysis" + ext]

    monkeypatch.setattr(external, "_command", command)
    path.write_text(FAKE)
    dialog.run_button.click()
    assert dialog.job and not dialog.run_button.isEnabled()
    path.write_text("raise ValueError('later revision')")
    wait(qtbot, dialog)
    check_plot(dialog, 2)
    assert read_setting(app_settings(), dialog.key) == sys.executable
    assert not work_dirs[0].exists()
    previous = dialog.plot
    dialog.run_button.click()
    wait(qtbot, dialog)
    assert "later revision" in dialog.status.text()
    assert dialog.plot is previous
    path.write_text(FAKE)
    dialog.run_button.click()
    wait(qtbot, dialog)
    assert dialog.plot is not previous
    check_plot(dialog, 2)
    dialog.close()
    assert dialog.runner.stop()


@pytest.mark.parametrize("data", ["1,2,3", "1,nan", "not a number", "1,inf", "1"])
def test_reject_bad_output(tmp_path: Path, data: str) -> None:
    (tmp_path / "curve.csv").write_text(data)
    with pytest.raises(ValueError, match="curve.csv"):
        external._curve(tmp_path, "runtime")


def test_commands_and_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert external._command("wolframscript", ".wls", tmp_path) == [
        "wolframscript", "-local", "-file", "helab_analysis.wls"]
    matlab = external._command("matlab", ".m", tmp_path)
    assert matlab[-4:] == ["-sd", str(tmp_path), "-batch", "helab_analysis"]
    assert ("-wait" in matlab) == (sys.platform == "win32")
    monkeypatch.setattr(external, "_installed", lambda suffix: [Path(sys.executable)])
    monkeypatch.setenv("PATH", "")
    assert external.executable(".m", "") == sys.executable
    with pytest.raises(ValueError, match="full executable"):
        external.executable(".wls", "relative.exe")


@pytest.mark.parametrize("stop", ["cancel", "timeout", "close"])
def test_stopping_a_runtime(window: TreePanelWidget, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
                            tmp_path: Path, view: DatasetView, stop: str) -> None:
    path = tmp_path / "slow.m"
    path.write_text("import time; time.sleep(60)")
    work_dirs: list[Path] = []

    def command(program: str, ext: str, work: Path) -> list[str]:
        work_dirs.append(work)
        return [program, "-I", "helab_analysis.m"]

    monkeypatch.setattr(external, "_command", command)
    dialog = open_script(window, view, path)
    runner = dialog.runner
    if stop == "timeout":
        monkeypatch.setattr(external, "timeout_seconds", lambda value: 0.3)
    dialog.program.setText(sys.executable)
    dialog.run_button.click()
    qtbot.waitUntil(lambda: bool(work_dirs) and (work_dirs[0] / "console.txt").exists())
    if stop == "close":
        dialog.close()
    else:
        if stop == "cancel":
            dialog.cancel_button.click()
        wait(qtbot, dialog)
        assert ("Cancelled" if stop == "cancel" else "exceeded its 0.3 s time limit") in dialog.status.text()
    qtbot.waitUntil(lambda: not runner.in_flight(), timeout=10_000)
    assert not work_dirs[0].exists()
    assert runner.stop()


def test_event_limits(view: DatasetView, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = external.ExternalAnalysis(tmp_path / "plot.m", b"trial", sys.executable)
    meta = script.get_metadata()
    for first, message in [(1, "fewer shots"), (4, "No events")]:
        monkeypatch.setattr(external, "MAX_EVENTS", 4)
        ctx = AnalysisContext("job", "Run", view, {"first_shot": first}, meta.identity())
        with pytest.raises(ValueError, match=message):
            script.compute("Run", ctx)


@pytest.mark.skipif(os.environ.get("HELAB_TEST_EXTERNAL_RUNTIMES") != "1", reason="requires local runtime licences")
@pytest.mark.parametrize(("suffix", "source"), [(".m", templates.MATLAB), (".wls", templates.WOLFRAM)],
                         ids=["matlab", "wolfram"])
def test_installed_runtime(window: TreePanelWidget, view: DatasetView, qtbot: QtBot, tmp_path: Path,
                           suffix: str, source: str) -> None:
    path = tmp_path / ("mean time" + suffix)
    path.write_text(source)
    dialog = open_script(window, view, path)
    for first in (1, 2):
        dialog.first.setValue(first)
        dialog.run_button.click()
        wait(qtbot, dialog, 140_000)
        check_plot(dialog, first)
    dialog.close()
    assert dialog.runner.stop()


def test_time_limit_defaults_long_enough_for_matlab_and_clamps() -> None:
    assert external.timeout_seconds(None) == external.TIMEOUT >= 300  # (MATLAB's start alone: 10–30 s.)
    assert external.timeout_seconds("900") == 900
    assert external.timeout_seconds(5) == external.MIN_TIMEOUT
    assert external.timeout_seconds(10 ** 9) == external.MAX_TIMEOUT
    assert external.timeout_seconds("soon") == external.timeout_seconds(float("nan")) == external.TIMEOUT


def test_the_runs_time_limit_reaches_the_process(view: DatasetView, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    def execute(command: list[str], work: Path, context: AnalysisContext, timeout: float) -> None:
        seen.append(timeout)
        (work / "curve.csv").write_text("1,2\n")

    monkeypatch.setattr(external, "_execute", execute)
    script = external.ExternalAnalysis(tmp_path / "plot.m", b"trial", sys.executable, 1234.0)
    meta = script.get_metadata()
    script.compute("Run", AnalysisContext("job", "Run", view, {}, meta.identity()))
    assert seen == [1234.0]


def test_the_dialog_reads_and_saves_the_time_limit(window: TreePanelWidget, view: DatasetView, qtbot: QtBot,
                                                   tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_settings().setValue(settings_defaults.EXTERNAL_TIME_LIMIT, 1800)
    path = tmp_path / "mean.m"
    path.write_text("% stand-in")
    monkeypatch.setattr(external, "_command", lambda program, ext, work: [program, "-I", "-c", (
        "from pathlib import Path; Path('curve.csv').write_text('1,100\\n')")])
    dialog = open_script(window, view, path)
    assert dialog.limit.value() == 1800
    dialog.limit.setValue(2400)
    dialog.program.setText(sys.executable)
    dialog.run_button.click()
    wait(qtbot, dialog)
    assert "Completed" in dialog.status.text(), dialog.status.text()
    assert int(read_setting(app_settings(), settings_defaults.EXTERNAL_TIME_LIMIT)) == 2400
    dialog.close()


def test_a_process_that_wont_stop_keeps_the_runs_own_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_stop`` runs in ``_execute``'s finally: its own failure must not replace Cancelled or the time limit."""
    class Stubborn:
        pid = 2 ** 22

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            raise PermissionError("access denied")

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("runtime", timeout)

    class Unreaped(Stubborn):
        def kill(self) -> None:
            pass  # (Killed, but never reaped: the wait times out.)

    monkeypatch.setattr(os, "killpg", lambda pid, sig: None, raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    external._stop(Stubborn())  # type: ignore[arg-type]
    external._stop(Unreaped())  # type: ignore[arg-type]


def test_escape_deletes_the_run_window(window: TreePanelWidget, view: DatasetView, qtbot: QtBot,
                                       tmp_path: Path) -> None:
    path = tmp_path / "mean.m"
    path.write_text("% stand-in")
    dialog = open_script(window, view, path)
    dialog.reject()  # (What Esc does. Qt 6 deletes a WA_DeleteOnClose dialog here too.)
    qtbot.waitUntil(lambda: window.findChild(ui.ExternalScriptDialog) is None, timeout=5_000)

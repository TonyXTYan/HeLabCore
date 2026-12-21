"""Single-file selection, editable templates and the ordinary plot/reload pipeline."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import pyqtgraph as pg
from PyQt6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from helab.analysis.dataset_view import build_view
from helab.analysis.parameters import effective
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.scripts import templates
from helab.scripts.base import DatasetAnalysis
from helab.scripts.quick import Shot, quickplot
from helab.utils import file_manager
from helab.utils.constants import SYNTHETIC_SHOTS
from helab.views.plots import script_tree
from helab.views.plots.script_tree import TreePanelWidget, read_script_folders
from test_analysis import dataset
from test_scripts_reload import restored_imports  # noqa: F401


def trust(monkeypatch: pytest.MonkeyPatch, yes: bool = True) -> None:
    choice = QMessageBox.StandardButton.Yes if yes else QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox, "question", lambda *args: choice)


@pytest.mark.usefixtures("restored_imports")
@pytest.mark.parametrize(("key", "source"), [("function", templates.FUNCTION), ("class", templates.CLASS)],
                         ids=["function", "class"])
def test_template_and_probe(key: str, source: str, qtbot: QtBot, tmp_path: Path,
                            monkeypatch: pytest.MonkeyPatch) -> None:
    # A real subprocess check and the subsequent GUI load must both skip this sibling.
    marker = tmp_path / "unwanted"
    (tmp_path / "other.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    path = tmp_path / "my analysis.py"
    panel = TreePanelWidget()
    qtbot.addWidget(panel)
    # HeLab's own template, just written: loaded without asking to trust it.
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("asked to trust HeLab's template"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    launched: list[str] = []
    def launch(program: str, args: list[str]) -> bool:
        launched.extend(args)
        return True

    monkeypatch.setattr(file_manager, "launch", launch)
    panel._fill_folders_menu()
    next(a for a in panel.folders_menu.actions() if a.objectName() == f"new_script_{key}").trigger()
    assert launched[-1] == str(path) and path.read_text() == source
    manager = panel.script_manager
    folder = str(tmp_path)
    qtbot.waitUntil(lambda: bool(manager.script_ids(folder) or manager.errors()), timeout=60_000)
    assert not manager.errors() and not marker.exists()
    assert panel.group_selector.currentText() == "Quick Scripts"
    assert read_script_folders() == []
    meta, = manager.get_scripts_in_group("Quick Scripts")
    cls = manager.get_script(meta.script_id)
    assert cls is not None and meta.file_hash
    script = cls()
    assert isinstance(script, DatasetAnalysis)
    inputs = {i: np.loadtxt(Path(SYNTHETIC_SHOTS) / f"d_txy_forc{i}.txt", delimiter=",") for i in (1, 2, 3)}
    view = build_view(dataset(shots=inputs))
    for first, expected in ((1, [100, 120, 110]), (2, [120, 110]), (4, [])):
        params = effective(script.parameters("Plot"), {"first_shot": first})
        ctx = AnalysisContext("example", "Plot", view, params, meta.identity())
        result = AnalysisResult.of(ctx, "completed", script.compute("Plot", ctx))
        pane = script.render(result)
        qtbot.addWidget(pane)
        if expected:
            assert isinstance(pane, pg.PlotWidget)
            assert pane.getAxis("left").labelText == "Mean T (ms)"
            curve, = pane.listDataItems()
            x, y = curve.getData()
            np.testing.assert_array_equal(x, list(range(first, 4)))
            np.testing.assert_allclose(y, expected, atol=0.001, rtol=0)
        else:
            assert pane.objectName() == "plot_empty"
    panel.remove_folder(folder)


@pytest.mark.usefixtures("restored_imports")
def test_selected_files_only(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script_tree, "PROBING", False)
    folder = str(tmp_path)
    panel = TreePanelWidget()
    qtbot.addWidget(panel)
    manager = panel.script_manager
    first = tmp_path / "one.py"
    second = tmp_path / "two.py"
    sibling = tmp_path / "unrelated.py"
    sibling.write_text("raise RuntimeError('must not run')")
    first.write_text(templates.FUNCTION)
    second.write_text(templates.CLASS)
    trust(monkeypatch, False)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(first), ""))
    panel._choose_script()
    assert not manager.folders()
    trust(monkeypatch)
    panel._choose_script()
    panel.set_auto_reload(True)
    assert set(panel.watched()) == {folder, str(first)}
    sibling.write_text("raise RuntimeError('still must not run')")
    assert not panel._folder_changed(folder)
    panel.add_file(str(second))
    assert len(manager.script_ids(folder)) == 2 and not manager.errors()
    other = tmp_path / "whole"
    other.mkdir()
    panel.add_folder(str(other))
    assert read_script_folders() == [str(other)]
    panel.reload_scripts()
    assert len(manager.script_ids(folder)) == 2 and not manager.errors()
    panel.remove_folder(folder)
    assert manager.selected_files(folder) == () and read_script_folders() == [str(other)]
    panel.remove_folder(str(other))


def test_quickplot_worker_contract() -> None:
    view = build_view(dataset())
    @quickplot("Position")
    def positions(shots: tuple[Shot, ...]) -> list[tuple[float, float]]:
        assert [s.id for s in shots] == [1, 2]
        assert all(not a.flags.writeable for s in shots for a in (s.x_metres, s.y_metres, s.t_seconds))
        return [(s.id, float(s.x_metres.mean())) for s in shots]

    script = positions()
    context = AnalysisContext("plot", "Plot", view, {}, script.get_metadata().identity())
    np.testing.assert_allclose(script.compute("Plot", context), [[1, 0], [2, 1]])
    def bad_shape(shots: tuple[Shot, ...]) -> Any:
        return [(1, 2, 3)]

    broken = quickplot("Bad shape")(bad_shape)
    with pytest.raises(ValueError, match="numeric"):
        broken().compute("Plot", context)


def test_pending_probe_keeps_selection_after_removal(qtbot: QtBot, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    panel = TreePanelWidget()
    qtbot.addWidget(panel)
    trust(monkeypatch)
    monkeypatch.setattr(panel._probes, "_start_more", lambda: None)
    panel.add_file(str(tmp_path / "one.py"))
    panel.remove_folder(str(tmp_path))
    item, = panel._probes._queue
    assert item.selected == ("one.py",)


def test_a_refused_file_is_refused_before_the_trust_question(qtbot: QtBot, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script_tree, "PROBING", False)
    panel = TreePanelWidget()
    qtbot.addWidget(panel)
    (tmp_path / "one.py").write_text(templates.FUNCTION)
    panel.add_folder(str(tmp_path))
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: told.append(title))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("asked before refusing"))
    panel.add_file(str(tmp_path / "one.py"))
    assert told == ["Folder already listed"]
    panel.remove_folder(str(tmp_path))


def test_a_quick_plot_updates_in_place_and_keeps_the_view(qtbot: QtBot) -> None:
    view = build_view(dataset())

    @quickplot("Position")
    def positions(shots: tuple[Shot, ...]) -> list[tuple[float, float]]:
        return [(s.id, float(s.x_metres.mean())) for s in shots]

    script = positions()
    context = AnalysisContext("plot", "Plot", view, {}, script.get_metadata().identity())
    first = AnalysisResult.of(context, "completed", script.compute("Plot", context))
    pane = script.render(first)
    qtbot.addWidget(pane)
    assert isinstance(pane, pg.PlotWidget)
    pane.getViewBox().setXRange(-5, 5, 0)
    newer = AnalysisResult.of(context, "completed", np.array([[1.0, 3.0], [2.0, 4.0], [3.0, 5.0]]))
    assert script.update(pane, newer)
    curve, = pane.listDataItems()
    np.testing.assert_array_equal(curve.getData()[1], [3, 4, 5])
    np.testing.assert_allclose(pane.getViewBox().viewRange()[0], [-5, 5])
    empty = AnalysisResult.of(context, "completed", np.empty((0, 2)))
    assert not script.update(pane, empty)  # (Drawn anew: the empty-plot message.)

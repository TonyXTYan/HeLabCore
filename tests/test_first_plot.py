"""Exercise the standalone path through the folder helper, analysis runner and plot dock."""
from __future__ import annotations

import csv
from io import BytesIO
import os
from pathlib import Path
import runpy
import subprocess
import sys
from zipfile import ZipFile

import numpy as np
import pytest
import pyqtgraph as pg
from pytestqt.qtbot import QtBot
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QPushButton

from helab.analysis.parameters import effective
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.convert.profile import builtin_profile
from helab.convert.user_profiles import ProfileLibrary
from helab.scripts.base import DatasetAnalysis
from helab.utils.constants import DEFAULT_DATA_PATH, SYNTHETIC_SHOTS
from helab.views.FolderExplorer import FolderExplorer
from helab.views.HelabMainWindow import HelabMainWindow


def test_first_plot(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    # Only the bundled data. New tabs normally use an empty temp folder under pytest.
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", DEFAULT_DATA_PATH)
    directory = Path(SYNTHETIC_SHOTS)
    before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
    window = HelabMainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.tab_widget.count() == 1)
    original = window.current_explorer()
    assert original is not None and original.target_path == DEFAULT_DATA_PATH
    qtbot.waitUntil(lambda: "Synthetic shots" in window.plots.central_placeholder.text())
    assert not original.place_root_state(DEFAULT_DATA_PATH)[0]
    hint = window.plots.central_placeholder
    assert hint.try_example.isVisible() and hint.open_data.isVisible()
    hint.try_example.click()
    assert window.tab_widget.count() == 2
    example = window.current_explorer()
    assert example is not None and example is not original
    qtbot.waitUntil(lambda: example.folder_opened_path == SYNTHETIC_SHOTS, timeout=20_000)
    assert example.live is None
    assert not example.place_root_state(SYNTHETIC_SHOTS)[0]
    assert not example.place_root(SYNTHETIC_SHOTS)
    assert "Counts per shot" in window.central_hint(example)[0]
    qtbot.waitUntil(hint.plot_example.isVisible)
    assert not hint.try_example.isVisible()
    hint.plot_example.click()
    instance, = window.panel_right_bottom_script_selector.instances()
    assert instance.metadata.script_id  # (The registered Counts per shot: its row counts the plot.)
    qtbot.waitUntil(lambda: instance.result is not None, timeout=10_000)
    result = instance.result
    assert result is not None and result.state == "completed"
    np.testing.assert_array_equal(result.data.axis.shots, [1, 2, 3])
    np.testing.assert_array_equal(result.data.counts, [12, 24, 18])
    assert window.plots.dock_widgets
    assert original.target_path == DEFAULT_DATA_PATH
    window.close()
    assert before == {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


def test_example_respects_cache_only_mode(qtbot: QtBot) -> None:
    window = HelabMainWindow()
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: window.tab_widget.count() == 1)
    window.set_work_offline(True)
    assert not window.action_example.isEnabled()
    window.set_work_offline(False)
    assert window.action_example.isEnabled()
    window.close()


def test_work_offline_hides_the_example_buttons_at_once(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", DEFAULT_DATA_PATH)
    window = HelabMainWindow()
    qtbot.addWidget(window)
    window.show()
    hint = window.plots.central_placeholder
    qtbot.waitUntil(hint.try_example.isVisible, timeout=10_000)
    window.set_work_offline(True)
    assert not hint.try_example.isVisible() and not hint.open_data.isVisible()
    window.set_work_offline(False)
    window.close()


def test_downloaded_example(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh copy works with the public app alone, including the documented analysis and units."""
    hook = Path(__file__).resolve().parents[1] / "docs/hooks/first_plot.py"
    build = runpy.run_path(str(hook))["example_zip"]
    with ZipFile(BytesIO(build())) as archive:
        assert sorted(archive.namelist()) == sorted("HeLab-example/" + path for path in [
            "README.md", "reference.csv", "profiles/tutorial-detector.json", "scripts/mean_t.py",
            "Synthetic shots/d_txy_forc1.txt", "Synthetic shots/d_txy_forc2.txt", "Synthetic shots/d_txy_forc3.txt"])
        archive.extractall(tmp_path)
    root = (tmp_path / "HeLab-example").rename(tmp_path / "My working copy")
    profile = ProfileLibrary.read_file(str(root / "profiles/tutorial-detector.json"))
    assert not profile.calibrated and not profile.tag
    assert profile.content_hash() == builtin_profile("matlab-2019").content_hash()
    library = ProfileLibrary(str(tmp_path / "profiles"))
    library.save(profile)
    assert library.profiles()[profile.name] == profile
    with (root / "reference.csv").open(encoding="utf-8") as stream:
        reference = list(csv.DictReader(stream))
    assert [(int(r["shot_id"]), int(r["events"]), float(r["mean_t_ms"])) for r in reference] == [
        (1, 12, 100), (2, 24, 120), (3, 18, 110)]

    window = HelabMainWindow()
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: window.tab_widget.count() == 1)
    window.add_new_folder_explorer_tab(target_path=str(root / "Synthetic shots"))
    qtbot.waitUntil(lambda: window.plots.current_dataset_view() is not None, timeout=20_000)
    view = window.plots.current_dataset_view()
    assert view is not None and view.shot_numbers == (1, 2, 3)
    assert [len(view.shots[i]) for i in view.shot_numbers] == [12, 24, 18]
    scripts = str(root / "scripts")
    panel = window.panel_right_bottom_script_selector
    manager = panel.script_manager
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: scripts)
    try:
        panel.load_dir_button.click()
        qtbot.waitUntil(lambda: bool(manager.script_ids(scripts) or manager.errors()), timeout=60_000)
        assert not manager.errors()
        panel.group_selector.setCurrentText("My scripts")
        group = panel.tree_widget.topLevelItem(0)
        assert group is not None and group.child(0) is not None
        plot = panel.tree_widget.itemWidget(group.child(0), 1)
        assert isinstance(plot, QPushButton) and plot.text() == "Plot"
        plot.click()
        instance, = panel.instances()
        qtbot.waitUntil(lambda: instance.result is not None, timeout=20_000)
        assert instance.result is not None and instance.result.state == "completed"
        np.testing.assert_allclose(instance.result.data.mean_t, [0.100, 0.120, 0.110], atol=1e-6, rtol=0)
        script_id, = manager.script_ids(scripts)
        cls = manager.get_script(script_id)
        assert cls is not None
        script = cls()
        assert isinstance(script, DatasetAnalysis)
        identity = script.get_metadata().identity()
        cases: list[tuple[dict[str, str | int], list[int], list[int]]] = [
            ({}, [1, 2, 3], [100, 120, 110]),
            ({"shots": "range", "first_shot": 2, "last_shot": 3}, [2, 3], [120, 110]),
            ({"min_events": 20}, [2], [120]),
        ]
        pane = None
        for params, shots, times in cases:
            context = AnalysisContext("example", "Plot", view, effective(script.parameters("Plot"), params), identity)
            result = AnalysisResult.of(context, "completed", script.compute("Plot", context))
            if pane is None:
                pane = script.render(result)
                qtbot.addWidget(pane)
            else:
                assert script.update(pane, result)
            assert isinstance(pane, pg.PlotWidget)
            assert pane.getAxis("left").labelText == "Mean T (ms)"
            curve, = pane.listDataItems()
            x, y = curve.getData()
            np.testing.assert_array_equal(x, shots)
            np.testing.assert_allclose(y, times, atol=0.001, rtol=0)
        params = {"min_events": 25}
        context = AnalysisContext("example", "Plot", view, effective(script.parameters("Plot"), params), identity)
        result = AnalysisResult.of(context, "completed", script.compute("Plot", context))
        assert pane is not None and not script.update(pane, result)
        empty = script.render(result)
        qtbot.addWidget(empty)
        assert empty.objectName() == "plot_empty"
    finally:
        panel.remove_folder(scripts)
        window.close()


def test_share_from_source_never_replaces_an_archive(tmp_path: Path) -> None:
    hook = Path(__file__).resolve().parents[1] / "docs/hooks/first_plot.py"
    archive = tmp_path / "shared example.zip"
    command = [sys.executable, str(hook), str(archive)]
    subprocess.run(command, cwd=tmp_path, check=True, timeout=20)
    assert archive.read_bytes() == runpy.run_path(str(hook))["example_zip"]()
    archive.write_bytes(b"previous revision")
    assert subprocess.run(command, cwd=tmp_path, timeout=20).returncode != 0
    assert archive.read_bytes() == b"previous revision"


def test_switch_to_own_folder_and_manual_loading(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", DEFAULT_DATA_PATH)
    source = tmp_path / "other shots"
    source.mkdir()
    (source / "d_txy_forc9.txt").write_text("0.125,0,0\n", encoding="utf-8")
    # A marker catches a top-level import even if the script manager swallows the error.
    (source / "unexpected.py").write_text(
        "from pathlib import Path\nPath(__file__).with_suffix('.ran').touch()\n", encoding="utf-8")
    window = HelabMainWindow()
    qtbot.addWidget(window)
    window.show()
    window.view_toggle_auto_load_ram.setChecked(False)
    window.toggle_auto_load_ram()
    hint = window.plots.central_placeholder
    qtbot.waitUntil(hint.try_example.isVisible)
    window.action_example.trigger()
    qtbot.waitUntil(hint.load_example.isVisible)
    hint.load_example.click()
    qtbot.waitUntil(hint.plot_example.isVisible, timeout=20_000)
    assert not window.view_toggle_auto_load_ram.isChecked()
    window.tab_widget.setCurrentIndex(0)
    qtbot.waitUntil(hint.open_data.isVisible)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: (str(source), True))
    window.view_toggle_auto_load_ram.setChecked(True)
    window.toggle_auto_load_ram()
    hint.open_data.click()
    explorer = window.current_explorer()
    assert explorer is not None and explorer.target_path == str(source)
    qtbot.waitUntil(lambda: not hint.open_data.isVisible())
    assert not hint.plot_example.isVisible() and not hint.load_example.isVisible()
    qtbot.waitUntil(lambda: explorer.folder_opened_path == str(source), timeout=20_000)
    view = window.plots.current_dataset_view()
    assert view is not None and view.shot_numbers == (9,)
    assert window.panel_right_bottom_script_selector.script_manager.folders() == []
    assert not (source / "unexpected.ran").exists()
    window.close()


def test_broken_example_can_be_repaired(qtbot: QtBot, tmp_path: Path) -> None:
    hook = Path(__file__).resolve().parents[1] / "docs/hooks/first_plot.py"
    with ZipFile(BytesIO(runpy.run_path(str(hook))["example_zip"]())) as archive:
        script = Path(archive.extract("HeLab-example/scripts/mean_t.py", tmp_path))
    contents = script.read_bytes()
    script.write_bytes(b"import nonexistent_helab_example_helper\n" + contents)
    folder = str(script.parent)
    window = HelabMainWindow()
    qtbot.addWidget(window)
    panel = window.panel_right_bottom_script_selector
    manager = panel.script_manager
    try:
        panel.add_folder(folder)
        qtbot.waitUntil(lambda: bool(manager.errors()), timeout=60_000)
        assert "nonexistent_helab_example_helper" in manager.errors()[0].details
        assert not manager.script_ids(folder)
        assert "Basic Plots" in [panel.group_selector.itemText(i) for i in range(panel.group_selector.count())]
        script.write_bytes(contents)
        panel.reload_scripts()
        qtbot.waitUntil(lambda: bool(manager.script_ids(folder)), timeout=60_000)
        assert not manager.errors()
        metadata, = manager.get_scripts_in_group("My scripts")
        assert metadata.identity().analysis_id == "mylab.mean_arrival_time"
    finally:
        panel.remove_folder(folder)
        window.close()


def test_a_new_tab_opens_the_lab_data_folder_before_the_example(
        qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lab computer keeps opening its data folder; the example is only the fallback."""
    lab = tmp_path / "dld_output"
    lab.mkdir()
    missing = str(tmp_path / "not mounted")
    monkeypatch.setattr("helab.views.FolderTabWidget.DEV_POTENTIAL_DATA_PATHS", [missing, str(lab)])
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", DEFAULT_DATA_PATH)
    window = HelabMainWindow()
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: window.tab_widget.count() == 1)
    explorer = window.current_explorer()
    assert explorer is not None
    qtbot.waitUntil(lambda: explorer.target_path == str(lab), timeout=10_000)
    window.close()


def test_a_new_tab_falls_back_to_the_example_without_lab_data(
        qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The working directory always exists: it must not hide the example (as in the real list).
    monkeypatch.setattr("helab.views.FolderTabWidget.DEV_POTENTIAL_DATA_PATHS",
                        [str(tmp_path / "not mounted"), os.getcwd()])
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", DEFAULT_DATA_PATH)
    resolved: list[str] = []
    open_to_path = FolderExplorer.open_to_path

    def record(self: FolderExplorer, path: str) -> None:
        resolved.append(path)
        open_to_path(self, path)

    monkeypatch.setattr(FolderExplorer, "open_to_path", record)
    window = HelabMainWindow()
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: window.tab_widget.count() == 1)
    explorer = window.current_explorer()
    assert explorer is not None
    # (The tab shows the example while the lab paths are checked: wait for that check's answer.)
    qtbot.waitUntil(lambda: bool(resolved), timeout=10_000)
    assert resolved == [DEFAULT_DATA_PATH]
    assert explorer.target_path == DEFAULT_DATA_PATH
    assert explorer.selected_path_globally == DEFAULT_DATA_PATH
    window.close()

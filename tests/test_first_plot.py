"""Exercise the standalone path through the folder helper, analysis runner and plot dock."""
from __future__ import annotations

import csv
from io import BytesIO
from pathlib import Path
import runpy
from zipfile import ZipFile

import numpy as np
import pytest
from pytestqt.qtbot import QtBot

from helab.analysis.backends import MatplotlibPane
from helab.analysis.parameters import effective
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.convert.profile import builtin_profile
from helab.convert.user_profiles import ProfileLibrary
from helab.scripts.base import DatasetAnalysis
from helab.scripts.scripts_manager import ScriptsManager
from helab.scripts.standard_v2.counts_per_shot import CountsPerShot
from helab.utils.constants import DEFAULT_DATA_PATH, SYNTHETIC_SHOTS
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
    window.action_example.trigger()
    assert window.tab_widget.count() == 2
    example = window.current_explorer()
    assert example is not None and example is not original
    qtbot.waitUntil(lambda: example.folder_opened_path == SYNTHETIC_SHOTS, timeout=20_000)
    assert example.live is None
    assert not example.place_root_state(SYNTHETIC_SHOTS)[0]
    assert not example.place_root(SYNTHETIC_SHOTS)
    assert "Counts per shot" in window.central_hint(example)[0]
    script = CountsPerShot()
    instance = window.panel_right_bottom_script_selector.run_analysis(script.get_metadata(), script, "Plot")
    assert instance is not None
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


def test_downloaded_example(qtbot: QtBot, tmp_path: Path) -> None:
    """A fresh copy works with the public app alone, including the documented analysis and units."""
    hook = Path(__file__).resolve().parents[1] / "docs/hooks/first_plot.py"
    build = runpy.run_path(str(hook))["example_zip"]
    with ZipFile(BytesIO(build())) as archive:
        assert sorted(archive.namelist()) == sorted("HeLab-example/" + path for path in [
            "README.md", "reference.csv", "profiles/tutorial-detector.json", "scripts/mean_t.py",
            "Synthetic shots/d_txy_forc1.txt", "Synthetic shots/d_txy_forc2.txt", "Synthetic shots/d_txy_forc3.txt"])
        archive.extractall(tmp_path)
    root = tmp_path / "HeLab-example"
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
    manager = ScriptsManager()
    try:
        assert manager.add_folder(scripts) and not manager.errors()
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
        for params, shots, times in cases:
            context = AnalysisContext("example", "Plot", view, effective(script.parameters("Plot"), params), identity)
            data = script.compute("Plot", context)
            pane = script.render(AnalysisResult.of(context, "completed", data))
            assert isinstance(pane, MatplotlibPane)
            qtbot.addWidget(pane)
            axes = pane.figure.axes[0]
            assert axes.get_ylabel() == "Mean T (ms)"
            np.testing.assert_array_equal(axes.lines[0].get_xdata(), shots)
            np.testing.assert_allclose(axes.lines[0].get_ydata(), times, atol=0.001, rtol=0)
    finally:
        manager.remove_folder(scripts)
        window.close()

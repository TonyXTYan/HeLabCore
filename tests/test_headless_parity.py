"""A headless run gives the window's numbers: the same run in HeLab's real main window (its helpers, disk cache and
settings) and through ``helab.headless``, result ID against result ID and number against number. Synthetic data."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import numpy as np
import pytest
from pytestqt.qtbot import QtBot

from headless_data import cloud_run, snapshot
from helab.analysis.outputs import ResultGrid, ResultTable
from helab.analysis.parameter_tree import parameter_of
from helab.analysis.result_cache import result_id
from helab.analysis.result_outputs import outputs_of
from helab.analysis.results import AnalysisResult
from helab.headless.session import Headless, Limits, RunRequest
from helab.scripts.base import DatasetAnalysis, ScriptMetadata
from helab.utils.lab_parameters import write_lab_constants
from helab.utils.settings_store import app_settings
from helab.views.HelabMainWindow import HelabMainWindow
from helab.views.plots.instance import AnalysisInstance

# The slowest ones (a bootstrap, pair counting), apart so CI's groups share the time.
SLOW = ("helab.release_time", "helab.correlations")
# Settings changed from their defaults, and constants that matter to them.
CHANGED: Mapping[str, dict[str, Any]] = {
    "helab.v2.txy_histograms": {"shots": "last N", "last_shots": 5, "keep_percent": 97.0},
    "helab.v2.transfer_fractions": {"orders_mode": "manual", "centre": 0.4178, "orders_each_side": 1},
    "helab.velocity_distributions": {"shots": "range", "first_shot": 3, "last_shot": 9}}


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> Iterator[tuple[HelabMainWindow, Path]]:
    """The main window with the run loaded: constants set for the folder above it and in the lab's settings, shots
    of both kinds of file (TXY, and raw files that are converted as they are read)."""
    run = cloud_run(tmp_path / "data" / "day" / "run 1", shots=16, raw=2)
    settings = app_settings()
    write_lab_constants(settings, {"g": 9.795})
    settings.sync()
    made = HelabMainWindow()
    qtbot.addWidget(made)
    qtbot.waitUntil(lambda: made.tab_widget.count() == 1)
    made.add_new_folder_explorer_tab(target_path=str(run))
    qtbot.waitUntil(lambda: made.plots.current_dataset_view() is not None, timeout=30_000)
    explorer = made.current_explorer()
    assert explorer is not None
    cache = explorer.model.cache
    saved: list[str] = []
    cache.cacheAdminDone.connect(lambda owner, action, error: saved.append(f"{action}:{error}"))
    qtbot.waitUntil(lambda: cache.root_of(str(run)) is not None, timeout=10_000)
    assert cache.set_folder_constants(str(run.parent), {"fall_distance": 0.852})
    qtbot.waitUntil(lambda: "constants:" in saved, timeout=20_000)
    qtbot.waitUntil(lambda: not cache.jobs, timeout=20_000)
    yield made, run
    made.close()


def ran_in(window: HelabMainWindow, qtbot: QtBot, metadata: ScriptMetadata, action: str,
           values: Mapping[str, Any]) -> tuple[AnalysisInstance, AnalysisResult]:
    """The analysis run in a new plot of the window, with ``values`` set on its settings page."""
    panel = window.panel_right_bottom_script_selector
    script_class = panel.script_manager.get_script(metadata.script_id)
    assert script_class is not None
    script = script_class()
    assert isinstance(script, DatasetAnalysis)
    instance = panel.run_analysis(metadata, script, action)
    assert instance is not None
    qtbot.waitUntil(lambda: instance.result is not None or bool(instance.error), timeout=60_000)
    if values:
        before = instance.result
        root = instance.parameter_root
        assert root is not None
        for spec in script.parameters(action):
            if spec.name in values:
                parameter_of(root, spec).setValue(values[spec.name])
        instance.run()
        qtbot.waitUntil(lambda: instance.result is not before and not instance.job_id, timeout=60_000)
    assert not instance.error and instance.result is not None and instance.result.state == "completed"
    return instance, instance.result


def compare(window: tuple[HelabMainWindow, Path], qtbot: QtBot, wanted: Callable[[str], bool]) -> int:
    """Every bundled analysis ``wanted`` in the window and headless; how many."""
    main, run = window
    manager = main.panel_right_bottom_script_selector.script_manager
    count = 0
    with Headless(Limits(seconds=120)) as headless:
        for group in manager.get_groups():
            for metadata in manager.get_scripts_in_group(group):
                if not wanted(metadata.analysis_id):
                    continue
                script_class = manager.get_script(metadata.script_id)
                assert script_class is not None
                for action in script_class().get_actions():
                    values = CHANGED.get(metadata.analysis_id, {})
                    instance, result = ran_in(main, qtbot, metadata, action, values)
                    used = {name: value for name, value in result.parameters.items() if name not in result.unused}
                    # (Changed: the window's whole settings, since its first run fills boxes in, like an order's spacing.)
                    outcome = headless.run(RunRequest(str(run), metadata.analysis_id, action, settings=used if values else {}))
                    answer = outcome.answer
                    assert not headless.refused, "; ".join(headless.refused)
                    assert answer["settings"] == used and used.items() >= values.items()
                    assert answer["result_id"] == result_id(result), (metadata.analysis_id, action)
                    script = script_class()
                    assert isinstance(script, DatasetAnalysis)
                    outputs = outputs_of(script, metadata.analysis_id, action, result.data)
                    for output in outputs:
                        if isinstance(output, ResultTable):
                            for column in output.columns:
                                np.testing.assert_array_equal(outcome.column(output.name, column.name), column.values)
                        elif isinstance(output, ResultGrid):
                            np.testing.assert_array_equal(outcome.arrays[outcome.output(output.name)["z"]["array"]],
                                                          output.z.values)
                    # What Plot info shows is what the headless run says.
                    assert not any(text.startswith("Result ID") for text in instance.plot_info.lines())  # (Closed.)
                    instance.plot_info.set_open(True)
                    line = next(text for text in instance.plot_info.lines() if text.startswith("Result ID"))
                    assert line == f"Result ID: {answer['result_id']} · numbers SHA-256 {answer['data_sha256'][:16]}"
                    from_folder = {item["name"]: item for item in answer["constants"]}
                    if "fall_distance" in from_folder:
                        assert from_folder["fall_distance"]["value"] == 0.852
                        assert from_folder["fall_distance"]["from"] == "a folder above"
                    count += 1
    return count


def test_the_quick_analyses_match_the_window(window: tuple[HelabMainWindow, Path], qtbot: QtBot) -> None:
    run = window[1]
    before = snapshot(run.parent)
    assert compare(window, qtbot, lambda name: name not in SLOW) == 21
    assert snapshot(run.parent) == before


@pytest.mark.parametrize("name", SLOW)
def test_the_slow_analyses_match_the_window(window: tuple[HelabMainWindow, Path], qtbot: QtBot, name: str) -> None:
    assert compare(window, qtbot, lambda wanted: wanted == name) == 1


def test_the_shared_settings_are_read_as_the_window_reads_them(window: tuple[HelabMainWindow, Path]) -> None:
    """The lab's and the folder's constants, the TXY options and the RAM limits a headless run uses are those the
    window sends with its own load."""
    from helab.headless.folder import read_folder
    from helab.headless.settings import RunSettings, read_run_settings
    from helab.convert.profile import DetectorProfile
    from helab.utils import txy_choice
    main, run = window
    explorer = main.current_explorer()
    assert explorer is not None
    cache = explorer.model.cache
    settings = RunSettings.from_json(json.loads(json.dumps(read_run_settings().to_json())))
    folder = read_folder(str(run), settings)
    assert dict(settings.lab_constants) == cache.lab_constants == {"g": 9.795}
    assert folder.layer() == cache.effective_folder_constants(str(run)) == {"fall_distance": 0.852}
    root = cache.root_of(str(run))
    assert root is not None and folder.root is not None and folder.root[:2] == root[:2]
    choices = txy_choice.TxyChoices(settings.txy_list, DetectorProfile.from_dict(dict(settings.profile)), {},
                                    folder.txy_list, settings.backend, bool(settings.policy))
    ours = txy_choice.load_options(choices, store=settings.store, temps=settings.temps, key=folder.key)
    assert ours == cache.with_txy(str(run), {})["txy"]
    assert settings.ram_budget == cache.max_data_bytes and settings.total_ram == cache.total_ram
    assert os.path.isdir(settings.store)

"""The analysis core stays Qt-free, for a headless runner (``roadmaps/analysis-job-runner.md``).

The script contract (``helab.scripts.base``), the science modules in ``helab.analysis``, the
follow logic (``follow``), the RAM budget's pure parts (``budget_core``) and the runner's queue
and worker (``runner_core``) import no PyQt6, pyqtgraph, Matplotlib, Dash or Plotly, nor
``helab.utils.constants`` (which imports Qt). The Qt parts live apart: ``live_feed``,
``budget``, ``runner`` and the drawing modules. A new ``helab.analysis`` module must be listed
as one or the other here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import pkgutil
import subprocess
import sys

import helab.analysis

HEAVY = ("PyQt6", "pyqtgraph", "matplotlib", "dash", "plotly", "helab.utils.constants")

PURE = (
    "helab.scripts.base",
    "helab.scripts.quick",
    "helab.scripts.external",
    *(f"helab.headless.{name}" for name in (
        "access", "barrier", "browse", "compute", "errors", "folder", "lines", "reader", "session", "settings")),
    "helab.utils.dataset", "helab.utils.txy_choice",
    "helab.plugins.api", "helab.plugins.registry",
    *(f"helab_agent.{name}" for name in ("jobs", "log", "pages", "plugin", "replies", "scripts", "service")),
    "helab.scripts.folders",
    "helab.scripts.probe",  # (Qt only inside its main: Q49.3 (b).)
    *(f"helab.convert.{name}" for name in (
        "backends.cython", "backends.mlx_gpu", "backends.numba_backend", "backends.numpy_backend", "backends.reference",
        "backends.rust", "check", "fastio", "pipeline", "profile", "provenance", "raw", "raw_layer", "reconstruct",
        "samples", "split", "timing", "txy", "txy_layer", "user_profiles")),
    "helab.updates.github", "helab.updates.updater", "helab.updates.versions",  # (App updates' pure parts.)
    "helab.utils.activity",  # (The Activity window's model, Q62.)
    "helab.utils.folder_info",  # (The Folder info window's model, Q64.)
    "helab.utils.hlb",
    "helab.utils.ram_buffers",
    *(f"helab.analysis.{name}" for name in (
        "bec", "bec_readout", "bootstrap", "budget_core", "constant_layers", "correlations",
        "dataset_view", "display_units", "estimates", "fits", "follow", "histogram2d", "hotspots", "identity",
        "image_filters", "bundled_outputs", "outputs", "result_outputs",
        "masks", "orders", "parameters", "peaks", "physics", "planes", "presets", "profiles", "release", "result_cache",
        "result_codec", "result_types", "results", "runner_core", "selection", "shot_axis", "spectrum", "stats",
        "trends", "velocity")),
)
# Modules of helab.analysis that use Qt (signals, timers or drawing).
QT = {"backends", "budget", "empty", "live_feed", "overlay", "panes", "parameter_tree", "plot_axes", "plot_text", "runner"}

SCRIPT = """
import importlib, json, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(name for name in %r if name in sys.modules)))
""" % (HEAVY,)

ROOT = Path(__file__).resolve().parents[1]


def test_every_analysis_module_is_listed_as_pure_or_qt() -> None:
    modules = {info.name for info in pkgutil.iter_modules(helab.analysis.__path__)}
    pure = {name.rsplit(".", 1)[1] for name in PURE if name.startswith("helab.analysis.")}
    assert not pure & QT
    assert modules == pure | QT, f"Unlisted: {sorted(modules - pure - QT)}; gone: {sorted((pure | QT) - modules)}"


def test_the_analysis_core_imports_no_qt_or_plotting_library() -> None:
    done = subprocess.run([sys.executable, "-c", SCRIPT, *PURE], capture_output=True, text=True,
                          timeout=120, env=dict(os.environ), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    heavy = json.loads(done.stdout.splitlines()[-1])
    assert heavy == [], f"Imported by the analysis core: {heavy}"

"""Manual local MATLAB and Wolfram runs. Only the selected script and shot data enter the job directory."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, TYPE_CHECKING

import numpy as np
import numpy.typing as npt

from helab.analysis.dataset_view import txy
from helab.analysis.parameters import ParameterSpec
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.analysis.selection import SHOT_SPECS, select_shots
from helab.scripts.base import DatasetAnalysis, ScriptMetadata
from helab.scripts.quick import series_plot

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget

LANGUAGES = {".m": "MATLAB", ".wls": "Wolfram Language"}
PROGRAMS = {".m": "matlab", ".wls": "wolframscript"}
# A run's time limit in seconds (the run window's Time limit, saved as EXTERNAL_TIME_LIMIT). MATLAB
# alone can take 10–30 s to start, and an analysis of many shots minutes more.
TIMEOUT = 600.0
MIN_TIMEOUT = 30
MAX_TIMEOUT = 24 * 3600
MAX_POINTS = 100_000
MAX_SCRIPT = 1024 * 1024
MAX_EVENTS = 2_000_000


@dataclass(frozen=True)
class Curve:
    points: npt.NDArray[np.float64]
    executable: str
    xlabel: str
    ylabel: str


def _installed(suffix: str) -> list[Path]:
    """Fallbacks for desktop launches with a minimal PATH."""
    candidates: list[Path] = []
    if sys.platform == "darwin":
        root = Path("/Applications")
        if suffix == ".m":
            candidates.extend(root.glob("MATLAB_R*.app/bin/matlab"))
        else:
            candidates.append(Path("/usr/local/bin/wolframscript"))
            candidates.extend(root.glob("Wolfram*.app/Contents/MacOS/wolframscript"))
            candidates.extend(root.glob("Mathematica*.app/Contents/MacOS/wolframscript"))  # (Before 14.1.)
    elif sys.platform == "win32":
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        if suffix == ".m":
            candidates.extend(root.glob("MATLAB/R*/bin/matlab.exe"))
        else:
            candidates.extend(root.glob("Wolfram Research/*/*/wolframscript.exe"))
            candidates.append(root / "Wolfram Research/WolframScript/wolframscript.exe")
    elif suffix == ".m":
        candidates.extend(Path("/usr/local/MATLAB").glob("R*/bin/matlab"))
    else:
        candidates.append(Path("/usr/local/bin/wolframscript"))
    return sorted(candidates, reverse=True)


def timeout_seconds(value: Any) -> float:
    """A saved or entered time limit as seconds within MIN_TIMEOUT–MAX_TIMEOUT; TIMEOUT if unreadable."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return TIMEOUT
    if seconds != seconds:  # NaN
        return TIMEOUT
    return float(min(max(seconds, MIN_TIMEOUT), MAX_TIMEOUT))


def executable(suffix: str, override: str) -> str:
    """Resolve an explicit executable or search installed locations off the GUI thread."""
    program = PROGRAMS[suffix] + (".exe" if sys.platform == "win32" else "")
    if override:
        choices = [Path(override)]
    else:
        choices = [Path(d) / program for d in os.get_exec_path() if os.path.isabs(d)]
        choices += _installed(suffix)
    for path in choices:
        if (path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
                and (sys.platform != "win32" or path.suffix.lower() == ".exe")):
            return str(path)
    raise ValueError(f"Cannot find {program}. Select its full executable path or install the local runtime.")


def _command(program: str, suffix: str, work: Path) -> list[str]:
    if suffix == ".m":
        wait = ["-wait"] if sys.platform == "win32" else []
        return [program, *wait, "-sd", str(work), "-batch", "helab_analysis"]
    return [program, "-local", "-file", "helab_analysis.wls"]


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop the worker and its local children on cancellation or timeout."""
    if process.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
            subprocess.run([str(tool), "/PID", str(process.pid), "/T", "/F"], timeout=3,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    # In _execute's finally: a process that won't die or be reaped must not replace the run's own
    # outcome (Cancelled, the time limit, or its result) with this error.
    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        logging.warning("Could not stop the external runtime (pid %s)", process.pid)


def _execute(command: list[str], work: Path, context: AnalysisContext, timeout: float = TIMEOUT) -> None:
    context.check()
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        # Do not ask the external program to load the bundle's shared libraries.
        for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            env.pop(key, None)
            if key + "_ORIG" in env:
                env[key] = env[key + "_ORIG"]
    log = work / "console.txt"
    # Runtime helper processes can inherit pipes and keep communicate() waiting after exit.
    with log.open("wb") as output:
        child = subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=subprocess.STDOUT, start_new_session=sys.platform != "win32",
                                 creationflags=0x08000000 if sys.platform == "win32" else 0)
        try:
            deadline = time.monotonic() + timeout
            while child.poll() is None:
                if context.cancel_event.wait(0.1):
                    context.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Runtime exceeded its {timeout:g} s time limit. "
                                       "Raise Time limit if the script needs longer.")
        finally:
            _stop(child)
    context.check()
    if child.returncode or not (work / "curve.csv").is_file():
        with log.open("rb") as console:
            console.seek(max(0, log.stat().st_size - 1600))
            tail = console.read(1600).decode(errors="replace").strip()
        reason = f"Runtime exited with code {child.returncode}" if child.returncode else "Missing curve.csv"
        raise ValueError(f"{reason}. {tail or 'Check the script and local runtime licence.'}")


def _curve(work: Path, program: str) -> Curve:
    path = work / "curve.csv"
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8 * 1024 * 1024:
        raise ValueError("Expected a regular curve.csv up to 8 MiB")
    try:
        points = np.loadtxt(path, delimiter=",", ndmin=2, comments=None, max_rows=MAX_POINTS + 1)
    except ValueError as exc:
        raise ValueError("curve.csv must contain numeric x,y rows without a header") from exc
    if points.shape[-1] != 2 or not 1 <= len(points) <= MAX_POINTS or not np.isfinite(points).all():
        raise ValueError(f"Expected 1–{MAX_POINTS:,} finite x,y pairs in curve.csv")
    labels = work / "labels.txt"
    x, y = "X", "Y"
    if labels.exists():
        if labels.is_symlink() or not labels.is_file() or labels.stat().st_size > 512:
            raise ValueError("Expected a short labels.txt")
        lines = labels.read_text(encoding="utf-8").splitlines()
        if len(lines) != 2 or not all(s.strip() for s in lines):
            raise ValueError("labels.txt requires one X and one Y label on separate lines")
        x, y = lines
    return Curve(points, program, x, y)


def _export(work: Path, context: AnalysisContext) -> None:
    selected = select_shots(context.view, context.parameters)
    total = sum(len(context.view.shots[n]) for n in selected)
    if not total:
        raise ValueError("No events in the selected shots")
    if total > MAX_EVENTS:
        raise ValueError(f"Select fewer shots. CSV export supports up to {MAX_EVENTS:,} events.")
    with (work / "selected.csv").open("w", newline="") as stream, (work / "shots.csv").open("w", newline="") as ids:
        events = csv.writer(stream)
        counts = csv.writer(ids)
        for number in selected:
            data = txy(context.view.shots[number])
            context.check()
            counts.writerow((number, len(data)))
            for index in range(0, len(data), 4096):
                context.check()
                events.writerows((number, *row) for row in data[index:index + 4096])


class ExternalAnalysis(DatasetAnalysis):
    """One explicit run of a reviewed source snapshot, with no live reload or disk reuse."""

    def __init__(self, path: Path, source: bytes, override: str, timeout: float = TIMEOUT) -> None:
        self.path, self.source, self.override = path, source, override
        self.timeout = timeout
        self.suffix = path.suffix.lower()
        self.language = LANGUAGES[self.suffix]

    def get_metadata(self) -> ScriptMetadata:
        meta = self.create_metadata(self.path.stem, self.language, "External scripts", str(self.path),
                                    f"external{self.suffix}.{self.path.stem}", "1")
        meta.file_hash = hashlib.sha256(self.source).hexdigest()
        return meta

    def get_actions(self) -> list[str]:
        return ["Run"]

    def parameters(self, action_name: str) -> list[ParameterSpec]:
        return list(SHOT_SPECS)

    def compute(self, action_name: str, context: AnalysisContext) -> Curve:
        context.check()
        program = executable(self.suffix, self.override)
        with tempfile.TemporaryDirectory(prefix="helab_analysis_", ignore_cleanup_errors=True) as folder:
            work = Path(folder)
            (work / ("helab_analysis" + self.suffix)).write_bytes(self.source)
            _export(work, context)
            _execute(_command(program, self.suffix, work), work, context, self.timeout)
            return _curve(work, program)

    def result_found(self, action_name: str, data: Curve) -> dict[str, Any]:
        return {"runtime": data.executable, "xlabel": data.xlabel, "ylabel": data.ylabel}

    def render(self, result: AnalysisResult, parent: QWidget | None = None) -> QWidget:
        curve: Curve = result.data
        return series_plot(curve.points, curve.xlabel, curve.ylabel, parent)

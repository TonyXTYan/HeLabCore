"""The process that computes: it runs one analysis at a time on a copy of a run (``helab.headless.reader`` made
it) and leaves its outputs in the private temporary folder.

Any script may run here, so the process is closed in before anything else is imported
(``helab.headless.barrier``): it may write only to its own temporary folder, read only Python's own files, that
folder, the run's copy and the script folders it was given, start no program and use no network. It is told the
run's name, never where the run is.

    python -P -m helab.headless.compute CONFIG.json

``CONFIG.json`` (removed once read): ``temp``, its own folder; ``runs``, where the copies are; ``folders``, the script folders to load; ``need_barrier``, whether
to stop when the operating system can't close the process in. Requests: ``{"id", "catalogue": true}`` and
``{"id", "run": folder, "out": folder, "analysis", "action", "settings", "picture": bool, "print": characters}``.
Answers: ``{"id", "done": …}`` or ``{"id", "error": …}``.

An analysis runs through the same queue as the window's (``helab.analysis.runner_core.AnalysisQueue``), always as
a new plot's first run.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import re
import sys
import traceback
from typing import Any, Callable, Iterator, Mapping, TYPE_CHECKING

from helab.headless import barrier, lines
from helab.headless.errors import HeadlessError

if TYPE_CHECKING:
    from helab.analysis.outputs import Column, Output
    from helab.analysis.results import AnalysisResult
    from helab.scripts.base import DatasetAnalysis, ScriptMetadata
    from helab.scripts.scripts_manager import ScriptsManager

BUNDLED = "bundled"
OUTPUTS_FILE = "outputs.json"
COLUMNS_FILE = "columns.npz"
PICTURE_FILE = "picture.png"
PICTURE_SIZE = (900, 600)
MESSAGE_LENGTH = 300


class Limited(io.TextIOBase):
    """Where a script's ``print`` goes: the first ``limit`` characters are kept, the rest counted."""

    def __init__(self, limit: int) -> None:
        self.limit, self.size = limit, 0
        self.parts: list[str] = []

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if self.size < self.limit:
            self.parts.append(text[:self.limit - self.size])
        self.size += len(text)
        return len(text)

    def text(self) -> str:
        more = self.size - self.limit
        return "".join(self.parts) + (f"\n… {more:,} more characters" if more > 0 else "")


class Analyses:
    """The analyses this process can run: HeLab's bundled ones, and those of the script folders it was given."""

    def __init__(self, folders: list[str]) -> None:
        import logging
        from helab.scripts import dld, standard, standard_v2
        from helab.scripts.scripts_manager import ScriptsManager
        logging.disable(logging.INFO)
        self.manager: ScriptsManager = ScriptsManager()
        for module in (*standard_v2.MODULES, *standard.MODULES, *dld.MODULES):
            self.manager.load_module(module)
        self.origins = {metadata.script_id: BUNDLED for metadata in self._all()}
        for folder in folders:
            self.manager.add_folder(folder)
            self.origins.update({script_id: folder for script_id in self.manager.script_ids(folder)})

    def _all(self) -> list[ScriptMetadata]:
        manager = self.manager
        return [metadata for group in manager.get_groups() for metadata in manager.get_scripts_in_group(group)]

    def catalogue(self) -> list[dict[str, Any]]:
        """Every analysis with its actions and their settings."""
        found = []
        for metadata in self._all():
            try:
                script = self.instance(metadata)
            except HeadlessError:
                continue  # (Not an analysis of a loaded run: ``errors`` names it.)
            identity = metadata.identity()
            found.append({"analysis": identity.analysis_id, "title": metadata.name, "about": metadata.description,
                          "group": metadata.group, "version": metadata.version, "file_sha256": metadata.file_hash,
                          "file": identity.file_name, "origin": self.origins.get(metadata.script_id, BUNDLED),
                          "actions": {action: describe_settings(script, action) for action in script.get_actions()}})
        return found

    def errors(self) -> list[dict[str, str]]:
        """What of the script folders didn't load: the file's name, the message and its traceback."""
        from helab.scripts.base import DatasetAnalysis
        found = [{"file": os.path.basename(error.path), "message": error.message, "details": own_lines(error.details)}
                 for error in self.manager.errors()]
        for metadata in self._all():
            script = self.manager.get_script(metadata.script_id)
            if not (isinstance(script, type) and issubclass(script, DatasetAnalysis) or isinstance(script, DatasetAnalysis)):
                found.append({"file": metadata.identity().file_name, "message": f"{metadata.name} isn't an analysis of a loaded "
                              "run (DatasetAnalysis), so it runs only in HeLab's window", "details": ""})
        return found

    def instance(self, metadata: ScriptMetadata) -> DatasetAnalysis:
        """A new instance of a script's class. ``HeadlessError`` for a script that isn't an analysis of a run."""
        from helab.scripts.base import DatasetAnalysis
        script = self.manager.get_script(metadata.script_id)
        made = script() if isinstance(script, type) else script
        if not isinstance(made, DatasetAnalysis):
            raise HeadlessError("bad_request", f"{metadata.name} isn't an analysis of a loaded run.")
        return made

    def find(self, analysis: str, action: str, own: bool = False) -> tuple[DatasetAnalysis, ScriptMetadata, str, str]:
        """The script for an analysis ID, its metadata, the action (its only one when ``action`` is "") and origin."""
        matches = [metadata for metadata in self._all() if analysis in ("", metadata.identity().analysis_id)
                   and (not (own or not analysis) or self.origins.get(metadata.script_id, BUNDLED) != BUNDLED)]
        if not matches and not analysis:
            errors = self.errors()
            raise HeadlessError("failed", "The script gives no analysis" + (f": {_cut(errors[0]['message'])}" if errors else "."),
                                {"errors": errors})
        if not analysis and len(matches) > 1:
            raise HeadlessError("bad_request", "There is more than one analysis here: name one.",
                                {"analyses": sorted(metadata.identity().analysis_id for metadata in matches)})
        if not matches:
            raise HeadlessError("bad_request", f"There is no analysis {analysis!r}.",
                                {"analyses": sorted({metadata.identity().analysis_id for metadata in self._all()}),
                                 "errors": self.errors()})
        if len(matches) > 1:
            raise HeadlessError("bad_request", f"{len(matches)} scripts share the analysis ID {analysis!r}: give each its own.")
        script = self.instance(matches[0])
        actions = script.get_actions()
        if not action and len(actions) == 1:
            action = actions[0]
        if action not in actions:
            raise HeadlessError("bad_request", f"{analysis} has no action {action!r}.", {"actions": actions})
        return script, matches[0], action, self.origins.get(matches[0].script_id, BUNDLED)


def describe_settings(script: DatasetAnalysis, action: str) -> list[dict[str, Any]]:
    """An action's settings as plain values. A limit or default that is no finite number is None."""
    def plain(value: Any) -> Any:
        return None if isinstance(value, float) and not math.isfinite(value) else value
    found = []
    for spec in script.parameters(action):
        item: dict[str, Any] = {"name": spec.name, "title": spec.title, "type": spec.kind, "default": plain(spec.default)}
        if spec.suffix.strip():
            item["unit"] = spec.suffix.strip()
        if spec.kind == "choice":
            item["choices"] = list(spec.choices)
        elif spec.limits is not None:
            item["limits"] = [plain(limit) for limit in spec.limits]
        if spec.when is not None:
            item["when"] = {spec.when[0]: spec.when[1]}
        if spec.tip:
            item["about"] = spec.tip
        found.append(item)
    return found


_FRAME = re.compile(r'([\s|+]*)File "([^"]*)"(.*)')
_CODE = re.compile(r"[\s|]{4,}\S")


def own_lines(text: str) -> str:
    """A traceback with each file by its name alone, HeLab's and Python's own frames left out."""
    kept: list[str] = []
    skipping = False
    for line in text.splitlines():
        if matched := _FRAME.match(line):
            path, rest = matched[2], matched[3]
            folder = os.path.realpath(os.path.dirname(path)) if os.path.isabs(path) else ""
            skipping = any(folder == root or folder.startswith(root + os.sep) for root in _HELAB_AND_PYTHON)
            if not skipping:
                kept.append(f'{matched[1]}File "{os.path.basename(path)}"{rest}')
        elif not (skipping and _CODE.match(line)):
            skipping = False
            kept.append(line)
    return "\n".join(kept[-40:])


_HELAB_AND_PYTHON = tuple(os.path.realpath(root) for root in (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.__file__)))


def view_from(folder: str) -> tuple[Any, dict[str, Any]]:
    """The copied run as an analysis's input, and its record."""
    from dataclasses import replace

    import numpy as np

    from helab.analysis.dataset_view import build_view
    from helab.headless.reader import RECORD
    from helab.utils.dataset import Dataset
    with open(os.path.join(folder, RECORD), encoding="utf-8") as file:
        record = json.load(file)
    metadata = dict(record["metadata"])
    data = {int(shot): np.load(os.path.join(folder, f"{shot}.npy"), allow_pickle=False) for shot in record["shots"]}
    view = build_view(Dataset(record["name"], str(metadata.get("signature", "")), data, metadata, 0))
    # (A key of its own for each folder, for a script that tells folders apart by it. The real one holds the names of the
    # folders above the run, and no result ID uses it.)
    key = hashlib.sha256(record["key"].encode()).hexdigest()[:16] if record["key"] else ""
    return replace(view, identity=replace(view.identity, root_key=key and f"root://{key}")), record


@contextlib.contextmanager
def printed(limit: int) -> Iterator[Limited]:
    """A script's ``print`` in here is kept."""
    kept = Limited(limit)
    with contextlib.redirect_stdout(kept):
        yield kept


def run(analyses: Analyses, request: Mapping[str, Any]) -> dict[str, Any]:
    """One run: its answer, with the outputs' numbers in ``out``."""
    import threading

    from helab.analysis.parameters import SettingError, checked
    from helab.analysis.runner_core import AnalysisQueue
    from helab.utils.ram_limits import RamLimits, analysis_refused
    script, metadata, action, origin = analyses.find(str(request["analysis"]), str(request.get("action") or ""), bool(request.get("own")))
    given = dict(request.get("settings") or {})
    try:
        values, moved = checked(script.parameters(action), given)
    except SettingError as error:
        raise HeadlessError("bad_request", str(error), {"setting": error.name}) from error
    view, record = view_from(str(request["run"]))
    ram = record["ram"]
    limits = RamLimits.checked(ram["limits"])
    estimate = script.estimated_bytes(action, values)
    if analysis_refused(estimate, int(ram["total"]), limits):
        raise HeadlessError("too_large", f"With these settings the analysis would take about {estimate / 2 ** 30:.1f} GiB, over "
                                         f"HeLab's stop at {limits.analysis_stop} % of this computer's RAM.")
    results: list[AnalysisResult] = []
    done = threading.Event()

    def finished(result: AnalysisResult) -> None:
        results.append(result)
        done.set()
    queue = AnalysisQueue(None, None, finished)
    with printed(int(request.get("print", 2000))) as output:
        with failures() as failed:
            queue.submit(script, metadata, action, view, given, record["constants"], ram_budget=int(ram["budget"]),
                         ram_limits=limits)
            done.wait()
            queue.stop()
        result = results[0]
        if result.state != "completed":
            raise HeadlessError("failed", _cut(result.error) or "The analysis failed.",
                                {"traceback": own_lines(failed[-1]) if failed else "", "printed": output.text(), "origin": origin})
        answer = answer_of(script, metadata, action, origin, result, record, view, moved, str(request["out"]))
        if request.get("picture"):
            try:
                answer["picture"] = picture(script, result, os.path.join(str(request["out"]), PICTURE_FILE))
            except Exception as error:
                traceback.print_exc()
                # (A web page's server or program, refused here: a Plotly plot in a script with no other library.)
                why = "this plot needs HeLab's window" if isinstance(error, PermissionError) else _cut(error)
                answer["notes"].append(f"No picture: {why}")
    answer["printed"] = output.text()
    return answer


@contextlib.contextmanager
def failures() -> Iterator[list[str]]:
    """The tracebacks logged meanwhile (the queue logs why an analysis failed)."""
    import logging
    found: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.exc_info:
                found.append("".join(traceback.format_exception(*record.exc_info)))
    handler = Keep()
    logging.getLogger().addHandler(handler)
    try:
        yield found
    finally:
        logging.getLogger().removeHandler(handler)


def _cut(error: object) -> str:
    text = str(error) or type(error).__name__
    return text if len(text) <= MESSAGE_LENGTH else text[:MESSAGE_LENGTH] + "…"


def answer_of(script: DatasetAnalysis, metadata: ScriptMetadata, action: str, origin: str, result: AnalysisResult,
              record: Mapping[str, Any], view: Any, moved: tuple[str, ...], out: str) -> dict[str, Any]:
    """A completed run as plain values; its columns' numbers go to ``out`` at full precision."""
    from helab.analysis.outputs import OutputError, digest
    from helab.analysis.result_cache import result_id
    from helab.analysis.result_outputs import outputs_of
    notes = [*record["notes"], *moved]
    outputs: tuple[Output, ...] = ()
    try:
        outputs = outputs_of(script, result.analysis.analysis_id, action, result.data)
    except OutputError as error:
        raise HeadlessError("failed", f"The script's outputs can't be used: {_cut(error)}", {"origin": origin}) from error
    except Exception as error:
        raise HeadlessError("failed", f"The script's result_outputs failed: {_cut(error)}",
                            {"traceback": own_lines(traceback.format_exc()), "origin": origin}) from error
    hooks: tuple[Callable[[], list[str]], ...] = (
        lambda: script.parameter_warnings(action, result.parameters),
        lambda: [script.describe_result(action, result)], lambda: script.result_record(action, result))
    for hook in hooks:
        try:
            notes += [str(line) for line in hook() if line]
        except Exception:  # (As in the window: a hook that raises is logged and the result stands.)
            traceback.print_exc()
    os.makedirs(out, exist_ok=True)
    coverage = result.coverage
    specs = script.parameters(action)
    problematic = set(view.provenance.problematic)
    return {
        "result_id": result_id(result, view.provenance.txy_reader), "data_sha256": digest(outputs),
        "run": {"name": record["name"], "shots": coverage.text(), "shots_used": len(coverage.shots),
                "shots_loaded": len(view.shots), "events": view.event_count, "txy": view.txy_text(),
                "left_out": {"unsettled": view.provenance.unsettled_files, "failed": view.provenance.failed_files,
                             "raw_without_txy": record["raw_without_txy"]},
                "with_unreadable_rows": sorted(problematic & set(coverage.shots))},
        "analysis": {"id": result.analysis.analysis_id, "title": metadata.name, "version": result.analysis.version,
                     "file": result.analysis.file_name, "file_sha256": result.analysis.file_hash, "origin": origin},
        "action": action,
        "settings": {name: value for name, value in result.parameters.items() if name not in result.unused},
        "settings_changed": [spec.name for spec in specs if result.parameters.get(spec.name) != spec.default],
        "constants": constants_of(result, record), "outputs": save_outputs(outputs, out, notes),
        "notes": list(dict.fromkeys(notes)), "seconds": round(result.finished_at - result.started_at, 3)}


def constants_of(result: AnalysisResult, record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The constants the run used, each with its unit and where it came from."""
    from helab.analysis.physics import TABLE
    resolved = result.resolved_constants
    if resolved is None:
        return []
    found = []
    for name in result.constant_keys:
        source: str = resolved.origins[name]
        item: dict[str, Any] = {"name": name, "value": resolved.value(name) if resolved.is_set(name) else None,
                                "unit": TABLE[name].unit, "from": source}
        if source == "folder" and name in record["inherited"]:
            item["from"] = "a folder above"
        if name in resolved.unconfirmed:
            item["unconfirmed"] = True
        found.append(item)
    return found


def save_outputs(outputs: tuple[Output, ...], out: str, notes: list[str]) -> list[dict[str, Any]]:
    """Each output described; the numbers of tables and grids in ``columns.npz``, and the figures (a script's own,
    else drawn from the tables) in ``outputs.json``. One too large to draw is left out and said in ``notes``: its
    numbers are there."""
    import numpy as np

    from helab.analysis.outputs import ResultFigure, ResultGrid, ResultTable, figures_of
    arrays: dict[str, Any] = {}
    described: list[dict[str, Any]] = []

    def column(place: str, item: Column) -> dict[str, Any]:
        arrays[f"c{len(arrays)}"] = item.values
        return {"name": item.name, "unit": item.unit, "meaning": item.meaning, "array": f"c{len(arrays) - 1}"}
    for item in outputs:
        if isinstance(item, ResultTable):
            described.append({"kind": "table", "name": item.name, "meaning": item.meaning, "rows": item.rows,
                              "columns": [column(item.name, entry) for entry in item.columns]})
        elif isinstance(item, ResultGrid):
            described.append({"kind": "grid", "name": item.name, "meaning": item.meaning,
                              "shape": list(item.z.values.shape), "x": column(item.name, item.x),
                              "y": column(item.name, item.y), "z": column(item.name, item.z)})
        elif not isinstance(item, ResultFigure):
            described.append({"kind": "value", "name": item.name, "meaning": item.meaning, "type": item.type,
                              "unit": item.unit, "value": item.value})
    figures, too_large = figures_of(outputs)
    notes += [f"No interactive figure of {name}: it has too many points" for name in too_large]
    described += [{"kind": "figure", "name": figure.name, "meaning": figure.meaning, "traces": len(figure.figure["data"])}
                  for figure in figures]
    np.savez(os.path.join(out, COLUMNS_FILE), **arrays)
    with open(os.path.join(out, OUTPUTS_FILE), "w", encoding="utf-8") as file:
        json.dump({"figures": [{"name": figure.name, "meaning": figure.meaning, "figure": figure.figure}
                               for figure in figures]}, file)
    return described


_APPLICATION: list[object] = []  # (The process's QApplication, kept while it lives.)


def picture(script: DatasetAnalysis, result: AnalysisResult, path: str) -> str:
    """The plot the window would draw, as a PNG in ``path``; its file's name."""
    from PyQt6.QtWidgets import QApplication

    from helab.analysis.backends import MATPLOTLIB, PLOTLY
    if not _APPLICATION:
        _APPLICATION.append(QApplication.instance() or QApplication(["HeLab headless"]))
    # (Plotly draws in a web page, served over the network, which isn't there. Its plots, the 3D ones among them, are
    # Matplotlib's here: PyQtGraph's 3D needs a display.)
    backends = tuple(script.backends(result.action))
    if backends and backends[0] == PLOTLY and MATPLOTLIB not in backends:
        raise HeadlessError("failed", "this plot is drawn by Plotly, which needs the window")
    widget = script.draw(result, MATPLOTLIB) if backends and backends[0] == PLOTLY else script.render(result)
    try:
        if "QtWebEngine" in type(widget).__module__:
            raise HeadlessError("failed", "this plot is a web page, which needs the window")
        widget.resize(*PICTURE_SIZE)
        widget.show()
        QApplication.processEvents()
        if not widget.grab().save(path, "PNG"):
            raise HeadlessError("failed", "it couldn't be drawn")
    finally:
        widget.close()
        widget.deleteLater()
    return os.path.basename(path)


def main(argv: list[str]) -> int:
    """The process: close in, load the analyses, then answer requests until the caller closes the stream."""
    requests, answers = lines.child_streams()
    with open(argv[0], encoding="utf-8") as file:
        config = json.load(file)
    os.remove(argv[0])
    temp, folders = config["temp"], [str(folder) for folder in config["folders"]]
    barrier.private_environment(temp)
    try:
        held, why = barrier.close_in([temp], barrier.readable_here(config["runs"], *folders)), ""
    except barrier.BarrierUnavailable as error:
        held, why = barrier.Barrier(), str(error)
    if config["need_barrier"] and not held.writes:
        lines.send(answers, {"ready": False, "error": HeadlessError(
            "barrier", f"This computer can't close a script in ({why}), so only HeLab's bundled analyses run here.").to_json()})
        return 0
    if config.get("need_whole") and not held.whole:
        lines.send(answers, {"ready": False, "error": HeadlessError(
            "barrier", "Scripts written by agents don't run on this computer: its operating system can't keep one from every "
                       "other file, network drives included. HeLab's own analyses run.").to_json()})
        return 0
    refused: list[str] = []
    barrier.install_guard([temp], refused.append)
    asked = lines.messages(requests)  # (Before a script's own import runs, which may never end.)
    analyses = Analyses(folders)
    lines.send(answers, {"ready": True, "barrier": held.system, "why": why, "reads": held.reads, "network": held.network})
    for request in asked:
        number = request["id"]
        refused.clear()
        try:
            done = ({"analyses": analyses.catalogue(), "errors": analyses.errors()} if request.get("catalogue")
                    else run(analyses, request))
            lines.send(answers, {"id": number, "done": done, "refused": refused})
        except HeadlessError as error:
            lines.send(answers, {"id": number, "error": error.to_json(), "refused": refused})
        except Exception as error:
            traceback.print_exc()
            failure = HeadlessError("failed", f"HeLab couldn't run this analysis ({type(error).__name__}).",
                                    {"traceback": own_lines(traceback.format_exc())})
            lines.send(answers, {"id": number, "error": failure.to_json(), "refused": refused})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

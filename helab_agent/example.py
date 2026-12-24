"""An example analysis to start from (``read_script("example")``): a setting, a table with units, errors and a plot."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from helab.analysis.dataset_view import txy
from helab.analysis.outputs import Column, Output, PlotHint, ResultTable, ResultValue
from helab.analysis.parameters import ParameterSpec
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.analysis.selection import SHOT_SPECS, select_shots
from helab.scripts.base import DatasetAnalysis, ScriptMetadata


class WidthPerShot(DatasetAnalysis):
    """The spread of the atoms along one axis, shot by shot."""

    def get_metadata(self) -> ScriptMetadata:
        return self.create_metadata("Width per shot", self.__doc__ or "", "Agent", __file__, "agent.width_per_shot", "1")

    def get_actions(self) -> list[str]:
        return ["Width"]

    def parameters(self, action_name: str) -> list[ParameterSpec]:
        # (name, title, kind, default, limits, …): kinds are int, float, bool, str and choice.
        return [*SHOT_SPECS, ParameterSpec("axis", "Axis", "choice", "t", choices=("t", "x", "y"))]

    def compute(self, action_name: str, context: AnalysisContext) -> dict[str, Any]:
        column = ("t", "x", "y").index(context.parameters["axis"])
        shots, widths, errors = [], [], []
        for shot in select_shots(context.view, context.parameters):
            context.check()  # (Raises when the run is cancelled.)
            values = txy(context.view.shots[shot])[:, column]  # (Columns: t in s, x and y in m. Read-only.)
            if len(values) < 2:
                continue
            width = float(np.std(values, ddof=1))
            shots.append(shot)
            widths.append(width)
            errors.append(width / np.sqrt(2 * (len(values) - 1)))
        return {"shots": shots, "widths": widths, "errors": errors, "unit": "s" if column == 0 else "m"}

    def result_outputs(self, action_name: str, data: Any) -> Sequence[Output]:
        table = ResultTable("widths", (
            Column("shot", data["shots"]), Column("width", data["widths"], data["unit"], "standard deviation of the atoms"),
            Column("error", data["errors"], data["unit"], "standard error of the width, for a normal shape")),
            meaning="One row per shot", plot=PlotHint("shot", ("width",), errors={"width": "error"}))
        mean = float(np.mean(data["widths"])) if data["widths"] else None
        return table, ResultValue("mean_width", mean, unit=data["unit"], meaning="Mean over the shots")

    def render(self, result: AnalysisResult, parent: Any = None) -> Any:
        from helab.scripts.quick import series_plot
        data = result.data
        return series_plot(np.column_stack([data["shots"], data["widths"]]), "Shot", f"Width ({data['unit']})", parent)

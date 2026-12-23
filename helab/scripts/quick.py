"""Small one-series Python analyses using the usual worker, shot selection and plot dock."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import inspect
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
import numpy.typing as npt

from helab.analysis.dataset_view import txy
from helab.analysis.outputs import Column, Output, PlotHint, ResultTable
from helab.analysis.parameters import ParameterSpec
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.analysis.selection import SHOT_SPECS, select_shots
from helab.scripts.base import DatasetAnalysis, ScriptMetadata

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget

_Vector = npt.NDArray[np.float64]


@dataclass(frozen=True)
class Shot:
    """One selected shot with read-only event columns in SI units.

    Attributes:
        id: Shot number.
        t_seconds: Arrival times since the trigger.
        x_metres: Detector X coordinates.
        y_metres: Detector Y coordinates.
    """

    id: int
    t_seconds: _Vector
    x_metres: _Vector
    y_metres: _Vector


def _shots(context: AnalysisContext) -> tuple[Shot, ...]:
    selected = []
    for number in select_shots(context.view, context.parameters):
        context.check()
        events = txy(context.view.shots[number]).view()
        events.flags.writeable = False
        selected.append(Shot(number, events[:, 0], events[:, 1], events[:, 2]))
    return tuple(selected)


def series_plot(points: _Vector, xlabel: str, ylabel: str, parent: QWidget | None = None) -> QWidget:
    """Draw a two-column array as a line with markers, or show an empty plot message."""
    import pyqtgraph as pg
    from helab.analysis.empty import empty_pane

    if not len(points):
        return empty_pane("No points for the selected shots", parent)
    plot = pg.PlotWidget(parent)
    plot.setBackground("w")
    plot.setLabel("bottom", xlabel)
    plot.setLabel("left", ylabel)
    plot.showGrid(x=True, y=True, alpha=0.3)
    plot.plot(points[:, 0], points[:, 1], pen=pg.mkPen("#285aaa", width=1.5),
              symbol="o", symbolSize=6, symbolBrush="#285aaa", symbolPen=None)
    return cast("QWidget", plot)


def update_series(widget: QWidget, points: _Vector) -> bool:
    """Show new points in a plot ``series_plot`` drew, keeping the user's zoom and pan; False (draw
    anew) when the widget isn't that plot or there are no points."""
    import pyqtgraph as pg

    if not isinstance(widget, pg.PlotWidget) or not len(points):
        return False
    items = widget.listDataItems()
    if len(items) != 1:
        return False
    items[0].setData(points[:, 0], points[:, 1])
    return True


_Series = Callable[[tuple[Shot, ...]], Iterable[tuple[float, float]]]


def quickplot(title: str, *, xlabel: str = "Shot number", ylabel: str = "Value",
              group: str = "Quick Scripts", analysis_id: str = "", version: str = "1"
              ) -> Callable[[_Series], type[DatasetAnalysis]]:
    """Turn a function of selected shots into a one-series HeLab analysis.

    The function receives a tuple of Shot objects in ascending shot order and
    returns numeric (x, y) pairs. It runs on the worker thread without widgets.
    An empty selection skips the function and displays an empty plot.

    Args:
        title: Name in the Scripts panel and plot dock.
        xlabel: Horizontal axis label including units when applicable.
        ylabel: Vertical axis label including units when applicable.
        group: Scripts panel group.
        analysis_id: Stable identifier. Defaults to the file stem and function name.
        version: Analysis version for result records.

    Returns:
        A decorator that registers the function as a DatasetAnalysis class.
    """
    def decorate(function: _Series) -> type[DatasetAnalysis]:
        source = inspect.getfile(function)
        identity = analysis_id or f"quick.{Path(source).stem}.{function.__name__}"

        class QuickPlot(DatasetAnalysis):
            def get_metadata(self) -> ScriptMetadata:
                return self.create_metadata(title, function.__doc__ or title, group, source,
                                            identity, version)

            def get_actions(self) -> list[str]:
                return ["Plot"]

            def parameters(self, action_name: str) -> list[ParameterSpec]:
                return list(SHOT_SPECS)

            def compute(self, action_name: str, context: AnalysisContext) -> _Vector:
                shots = _shots(context)
                rows = []
                if shots:
                    for point in function(shots):
                        context.check()
                        rows.append(point)
                if not rows:
                    return np.empty((0, 2), dtype=np.float64)
                points = np.asarray(rows)
                if points.ndim != 2 or points.shape[-1] != 2 or points.dtype.kind not in "iuf":
                    raise ValueError("A quick plot must return a sequence of numeric (x, y) pairs")
                return points.astype(np.float64, copy=False)

            def result_outputs(self, action_name: str, data: _Vector) -> tuple[Output, ...]:
                return (ResultTable("series", (Column("x", data[:, 0], meaning=xlabel),
                                               Column("y", data[:, 1], meaning=ylabel)), title,
                                    PlotHint("x", ("y",))),)

            def render(self, result: AnalysisResult, parent: QWidget | None = None) -> QWidget:
                return series_plot(result.data, xlabel, ylabel, parent)

            def update(self, widget: QWidget, result: AnalysisResult) -> bool:
                return update_series(widget, result.data)

        # The ordinary loader discovers classes defined in the selected module.
        QuickPlot.__module__ = function.__module__
        QuickPlot.__name__ = function.__name__
        QuickPlot.__qualname__ = function.__qualname__
        return QuickPlot

    return decorate

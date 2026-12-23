"""What an analysis found, in a form that can leave HeLab: tables with units, images on a grid,
interactive figures and named values (``ResultTable``, ``ResultGrid``, ``ResultFigure``, ``ResultValue``).

An analysis's own ``data`` is whatever its ``compute`` returns, for its own ``render`` to draw. These types
are for everything else that reads a result: a headless run, an AI agent, an export. A script gives them from
``DatasetAnalysis.result_outputs``; HeLab's bundled analyses have theirs in ``helab.analysis.bundled_outputs``.

Every number is in SI units (s, m, m/s), whatever the plot shows, and every column says its unit. An
uncertainty's ``meaning`` says what it is (a fit's standard error, a bootstrap over shots…).

``digest`` is the SHA-256 of a result's outputs at full precision, so two runs can be compared by eye.

No Qt, no plotting library and no I/O: a figure is plain data in Plotly's figure format.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Any, Iterable, Literal, Mapping, Sequence

import numpy as np
import numpy.typing as npt

PlotKind = Literal["line", "steps", "points"]
"""How a table's values are drawn: joined, as a histogram's steps, or as points."""
# A figure's or value's JSON may be at most this long (characters).
MAX_JSON = 4_000_000
# The trace types a ``ResultFigure`` may hold, all drawn from numbers in the figure itself.
TRACE_TYPES = frozenset({"scatter", "scattergl", "bar", "histogram", "heatmap", "contour", "scatter3d", "surface", "box",
                         "violin", "histogram2d", "histogram2dcontour"})


class OutputError(ValueError):
    """An output that breaks its type's rules (unequal columns, an unknown trace…); says which."""


class TooLarge(OutputError):
    """A figure or value longer than HeLab keeps (``MAX_JSON``)."""


@dataclass(frozen=True, eq=False)
class Column:
    """One named column of numbers (or short texts) with its unit.

    Attributes:
        name: A short name without spaces, unique in its table ("t", "counts", "t_r_error").
        values: The values, one per row: a 1-D array of numbers, booleans or texts.
        unit: The SI unit ("s", "m", "m/s"); "" for a pure number.
        meaning: What it is, where the name doesn't say ("standard error of the fit").
    """
    name: str
    values: npt.NDArray[Any]
    unit: str = ""
    meaning: str = ""

    def __post_init__(self) -> None:
        values = np.asarray(self.values)
        if values.dtype.kind not in "biufUS":
            raise OutputError(f"Column {self.name!r} holds {values.dtype}: only numbers, booleans and texts can be kept")
        if not self.name or any(character.isspace() for character in self.name):
            raise OutputError(f"Column name {self.name!r}: give a name without spaces")
        object.__setattr__(self, "values", values)


@dataclass(frozen=True, eq=False)
class PlotHint:
    """How to draw a table as an interactive figure: ``x`` and each of ``y`` against it.

    Attributes:
        x: The column along x.
        y: The columns drawn, one trace each.
        kind: How (``PlotKind``).
        errors: For a column of ``y``, the column with its uncertainty (one standard deviation).
        by: A column whose values split the rows into traces (e.g. the axis); "" for none.
        log_y: Whether y starts on a logarithmic axis.
    """
    x: str
    y: tuple[str, ...]
    kind: PlotKind = "line"
    errors: Mapping[str, str] | None = None
    by: str = ""
    log_y: bool = False


@dataclass(frozen=True, eq=False)
class ResultTable:
    """Rows of named columns with units.

    Example:
        ``ResultTable("fit", (Column("t_r", [0.00123], "s"), Column("t_r_error", [2e-6], "s", "standard error")))``

    Attributes:
        name: A short name, unique among the result's outputs.
        columns: The columns, all of one length.
        meaning: One sentence on what a row is.
        plot: How to draw it (``PlotHint``); None for a table that isn't a curve.
    """
    name: str
    columns: tuple[Column, ...]
    meaning: str = ""
    plot: PlotHint | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        names = [column.name for column in self.columns]
        if not names or len(set(names)) != len(names):
            raise OutputError(f"Table {self.name!r}: give at least one column, each with its own name")
        if any(column.values.ndim != 1 for column in self.columns):
            raise OutputError(f"Table {self.name!r}: every column is a 1-D array")
        lengths = {len(column.values) for column in self.columns}
        if len(lengths) != 1:
            raise OutputError(f"Table {self.name!r}: its columns have different lengths ({sorted(lengths)})")
        if self.plot is not None:
            wanted = {self.plot.x, *self.plot.y, *(self.plot.errors or {}), *(self.plot.errors or {}).values()}
            if missing := sorted((wanted | ({self.plot.by} if self.plot.by else set())) - set(names)):
                raise OutputError(f"Table {self.name!r}: its plot names columns it lacks ({', '.join(missing)})")

    @property
    def rows(self) -> int:
        """How many rows it has."""
        return len(self.columns[0].values)

    def column(self, name: str) -> Column:
        """The column called ``name`` (``KeyError`` if none is)."""
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)


@dataclass(frozen=True, eq=False)
class ResultGrid:
    """Values on a rectangular grid (an image, a 2D histogram).

    Attributes:
        name: A short name, unique among the result's outputs.
        x: The bins' centres along x.
        y: The bins' centres along y.
        z: The values, shape (y's length, x's length); its ``name``, unit and meaning describe them.
        meaning: One sentence on what it shows.
    """
    name: str
    x: Column
    y: Column
    z: Column
    meaning: str = ""

    def __post_init__(self) -> None:
        if self.x.values.ndim != 1 or self.y.values.ndim != 1 or self.z.values.shape != (
                len(self.y.values), len(self.x.values)):
            raise OutputError(f"Grid {self.name!r}: z has shape {self.z.values.shape}, not (len(y), len(x)) = "
                              f"({self.y.values.size}, {self.x.values.size})")
        if any(column.values.dtype.kind in "US" for column in (self.x, self.y, self.z)):
            raise OutputError(f"Grid {self.name!r} holds texts: only numbers can be on a grid")


@dataclass(frozen=True, eq=False)
class ResultFigure:
    """An interactive figure as plain data, in Plotly's figure format: ``{"data": [traces], "layout": {…}}``.

    Only traces drawn from the figure's own numbers are allowed (``TRACE_TYPES``): no images, maps or links to
    elsewhere, and no ``frames``. NumPy arrays may stand where Plotly takes lists.

    Attributes:
        name: A short name, unique among the result's outputs.
        figure: The figure.
        meaning: One sentence on what it shows.
    """
    name: str
    figure: Mapping[str, Any]
    meaning: str = ""

    def __post_init__(self) -> None:
        plain = plain_json(self.figure, f"Figure {self.name!r}")
        if not isinstance(plain, dict) or not set(plain) <= {"data", "layout"} or not isinstance(plain.get("data"), list):
            raise OutputError(f"Figure {self.name!r}: give {{'data': [traces], 'layout': {{…}}}}")
        for trace in plain["data"]:
            kind = trace.get("type", "scatter") if isinstance(trace, dict) else None
            if kind not in TRACE_TYPES:
                raise OutputError(f"Figure {self.name!r}: trace type {kind!r} isn't one of {', '.join(sorted(TRACE_TYPES))}")
        layout = plain.get("layout") or {}
        if not isinstance(layout, dict) or layout.get("images"):
            raise OutputError(f"Figure {self.name!r}: its layout may hold no images")
        object.__setattr__(self, "figure", plain)


@dataclass(frozen=True, eq=False)
class ResultValue:
    """Any other finding as plain JSON values, under a name and a type of the script's own.

    Attributes:
        name: A short name, unique among the result's outputs.
        value: Numbers, texts, booleans, None, and lists and dicts of them (NumPy ones too).
        type: What kind of thing it is, in the script's own words ("peak list").
        unit: Its unit when it is one number or a list of them.
        meaning: One sentence on what it is.
    """
    name: str
    value: Any
    type: str = ""
    unit: str = ""
    meaning: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", plain_json(self.value, f"Value {self.name!r}"))


Output = ResultTable | ResultGrid | ResultFigure | ResultValue
"""Anything a result can give out."""


def plain_json(value: Any, what: str) -> Any:
    """``value`` as plain JSON values: NumPy arrays and scalars converted, NaN and infinity ``None`` (JSON has
    neither). ``OutputError`` naming ``what`` for anything else, or beyond ``MAX_JSON`` characters."""
    def convert(item: Any, depth: int) -> Any:
        if depth > 40:
            raise OutputError(f"{what} is nested too deep")
        if item is None or isinstance(item, (bool, str)):
            return item
        if isinstance(item, np.generic):
            item = item.item()
        if isinstance(item, (bool, str)):
            return item
        if isinstance(item, int):
            return item
        if isinstance(item, float):
            return item if math.isfinite(item) else None
        if isinstance(item, np.ndarray):
            if item.dtype.kind not in "biufUS":
                raise OutputError(f"{what} holds an array of {item.dtype}")
            return convert(item.tolist(), depth + 1)
        if isinstance(item, Mapping):
            if not all(isinstance(key, (str, int, np.integer)) for key in item):
                raise OutputError(f"{what} has a key that isn't text")
            return {str(key): convert(entry, depth + 1) for key, entry in item.items()}
        if isinstance(item, (list, tuple)):
            return [convert(entry, depth + 1) for entry in item]
        raise OutputError(f"{what} holds {type(item).__name__}, which isn't a plain value")
    plain = convert(value, 0)
    if len(json.dumps(plain)) > MAX_JSON:
        raise TooLarge(f"{what} is over {MAX_JSON:,} characters")
    return plain


def checked(outputs: Iterable[Any]) -> tuple[Output, ...]:
    """The outputs a script gave, each of a known type and with its own name; ``OutputError`` otherwise."""
    found = tuple(outputs)
    for item in found:
        if not isinstance(item, (ResultTable, ResultGrid, ResultFigure, ResultValue)):
            raise OutputError(f"{type(item).__name__} isn't an output: give ResultTable, ResultGrid, ResultFigure or "
                              "ResultValue")
        if not item.name:
            raise OutputError("An output has no name")
    names = [item.name for item in found]
    if len(set(names)) != len(names):
        raise OutputError(f"Outputs share a name ({', '.join(sorted({name for name in names if names.count(name) > 1}))})")
    return found


def _feed(digest: hashlib._Hash, column: Column) -> None:
    values = column.values
    digest.update(json.dumps([column.name, column.unit, values.dtype.kind, list(values.shape)]).encode())
    if values.dtype.kind in "US":
        digest.update(json.dumps([str(value) for value in values.ravel()]).encode())
        return
    # (One byte order and width per kind, so the same numbers give the same digest whatever made them. Adding
    # zero makes -0.0 0.0; every NaN is one NaN.)
    wide = values.astype({"b": "<i8", "i": "<i8", "u": "<u8", "f": "<f8"}[values.dtype.kind])
    if values.dtype.kind == "f":
        wide = np.where(np.isnan(wide), np.nan, wide + 0.0)
    digest.update(np.ascontiguousarray(wide).tobytes())


def digest(outputs: Sequence[Output]) -> str:
    """SHA-256 of the outputs at full precision: their names, units, shapes and values, in order. Titles and
    meanings aren't in it: rewording one doesn't change what was found."""
    found = hashlib.sha256()
    for item in outputs:
        found.update(json.dumps([type(item).__name__, item.name]).encode())
        if isinstance(item, ResultTable):
            for column in item.columns:
                _feed(found, column)
        elif isinstance(item, ResultGrid):
            for column in (item.x, item.y, item.z):
                _feed(found, column)
        elif isinstance(item, ResultFigure):
            found.update(json.dumps(item.figure, sort_keys=True).encode())
        else:
            found.update(json.dumps([item.unit, item.value], sort_keys=True).encode())
    return found.hexdigest()


def _label(column: Column) -> str:
    return f"{column.name} ({column.unit})" if column.unit else column.name


def figure_of(item: ResultTable | ResultGrid) -> ResultFigure | None:
    """An interactive figure of a table with a ``PlotHint``, or of a grid (a heat map); None for a table
    without one."""
    if isinstance(item, ResultGrid):
        return ResultFigure(item.name, {
            "data": [{"type": "heatmap", "x": item.x.values, "y": item.y.values, "z": item.z.values,
                      "colorscale": "Viridis", "colorbar": {"title": {"text": _label(item.z)}}}],
            "layout": {"title": {"text": item.name}, "xaxis": {"title": {"text": _label(item.x)}},
                       "yaxis": {"title": {"text": _label(item.y)}}}}, item.meaning)
    hint = item.plot
    if hint is None:
        return None
    x = item.column(hint.x)
    groups: list[tuple[str, npt.NDArray[Any]]] = [("", np.ones(item.rows, dtype=bool))]
    if hint.by:
        values = item.column(hint.by).values
        groups = [(str(value), values == value) for value in dict.fromkeys(values.tolist())]
    traces: list[dict[str, Any]] = []
    for group, rows in groups:
        for name in hint.y:
            trace: dict[str, Any] = {
                "type": "scatter", "x": x.values[rows], "y": item.column(name).values[rows],
                "name": " ".join(part for part in (group, name if len(hint.y) > 1 or not group else "") if part),
                "mode": "markers" if hint.kind == "points" else "lines"}
            if hint.kind == "steps":
                trace["line"] = {"shape": "hvh"}
            if error := (hint.errors or {}).get(name):
                trace["error_y"] = {"type": "data", "array": item.column(error).values[rows]}
            traces.append(trace)
    y = [item.column(name) for name in hint.y]
    title = _label(y[0]) if len(y) == 1 else y[0].unit if len({column.unit for column in y}) == 1 else ""
    return ResultFigure(item.name, {"data": traces, "layout": {
        "title": {"text": item.name}, "xaxis": {"title": {"text": _label(x)}},
        "yaxis": {"title": {"text": title}, **({"type": "log"} if hint.log_y else {})}}}, item.meaning)


def figures_of(outputs: Sequence[Output]) -> tuple[tuple[ResultFigure, ...], tuple[str, ...]]:
    """The interactive figures of a result (those it gives itself, else one for each table with a plot hint and
    each grid), and the names of the outputs too large to draw."""
    own = tuple(item for item in outputs if isinstance(item, ResultFigure))
    if own:
        return own, ()
    drawn: list[ResultFigure] = []
    too_large: list[str] = []
    for item in outputs:
        if isinstance(item, (ResultTable, ResultGrid)):
            try:
                figure = figure_of(item)
            except TooLarge:
                too_large.append(item.name)
            else:
                drawn += [figure] if figure is not None else []
    return tuple(drawn), tuple(too_large)

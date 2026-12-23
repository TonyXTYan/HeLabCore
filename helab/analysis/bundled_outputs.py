"""The outputs of HeLab's bundled analyses (``helab.analysis.outputs``): tables with units and images.

``OUTPUTS`` gives, for each bundled analysis ID, the function that turns what its ``compute`` returned into
plain outputs, so that a run without a window can report the numbers its plot shows. The numbers are the plot's
own: nothing is counted or fitted again here, only taken over and, where the plot works in ms, mm or kHz,
converted to SI units.

What every analysis gives:

- ``events``: one row with the shots and events the run used. It is there even when there was nothing to draw.
- ``view_range``: the box over T, X and Y the events were taken from, when the analysis has one.
- Per-shot rows start with the column ``shot``. A histogram has its bins' centres and widths beside the counts.
- A column whose name ends in ``_error`` is the uncertainty of the column before it, and its meaning says what
  kind. Errors NaN beside a value: the analysis has none for it.
- A part that is off, failed or empty is left out.
- 3D scatters hold single events, which are never given out: only how many were drawn.

No Qt, plotting library or I/O: an analysis's data is read by its attributes, and no script is imported.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import numpy.typing as npt

from helab.analysis.estimates import Estimate
from helab.analysis.fits import condensate_fraction
from helab.analysis.outputs import Column, Output, PlotHint, ResultGrid, ResultTable
from helab.analysis.profiles import RATE
from helab.analysis.trends import EDGES
from helab.analysis.velocity import VELOCITY_AXES

Outputs = Callable[[str, Any], Sequence[Output]]
Array = npt.NDArray[Any]
Cell = tuple[str, Any, str, str]
"""One value of a one-row table: its column's name, the value, its unit and its meaning."""

AXES = (("t", "s"), ("x", "m"), ("y", "m"))  # T, X and Y: the columns' names and units
MM = 1e-3  # m
PER_MILLI = 1e3  # a rate per ms, or per mm, as one per s or per m
PER_MILLI2 = 1e6  # … per mm², or per mm·ms, as one per m² or per m·s
CURVE_POINTS = 400  # a fitted curve given at points (as many as the plots draw)

EPOCH = "when the shot was taken, in seconds since 1970-01-01 UTC (its raw file's modification time)"
FROM_TXY = "whether the time is the TXY file's (no raw file): when it was converted, not taken"
POISSON_SE = "standard error from the covariance of the Poisson maximum-likelihood fit to the counts"
SMOOTHED_SE = ("standard error from the fit's covariance, with the correlation that smoothing gives neighbouring "
               "bins counted")
TEMPERATURE = "temperature m σ_v² / k_B of an ideal gas in pure expansion (the initial cloud size neglected)"
G2_FIT_SE = ("standard error from the fit's covariance alone; too small, since neighbouring bins share shots and "
             "events")


# Building blocks


def _row(name: str, meaning: str, cells: Iterable[Cell]) -> ResultTable:
    """A table of one row."""
    return ResultTable(name, tuple(Column(column, np.asarray([value]), unit, text)
                                   for column, value, unit, text in cells), meaning)


def _estimate(name: str, estimate: Estimate, unit: str, meaning: str, error: str) -> list[Cell]:
    """The cells of a value and its uncertainty; none when there is no value."""
    if not math.isfinite(estimate.value):
        return []
    return [(name, float(estimate.value), unit, meaning), (f"{name}_error", float(estimate.se), unit, error)]


def _events(meaning: str, used: int, loaded: int, *cells: Cell) -> ResultTable:
    """The ``events`` row: the shots chosen and loaded, then ``cells``."""
    return _row("events", meaning, (("shots_used", int(used), "", "shots chosen by the Shots settings"),
                                    ("shots_loaded", int(loaded), "", "shots loaded"), *cells))


def _view_range(lower: Sequence[float], upper: Sequence[float], meaning: str) -> list[Output]:
    """The box over T, X and Y, or nothing without one (no events)."""
    if len(lower) != len(AXES) or not all(math.isfinite(end) for end in (*lower, *upper)):
        return []
    cells: list[Cell] = []
    for (name, unit), low, high in zip(AXES, lower, upper):
        cells += [(f"{name}_low", float(low), unit, f"lowest {name.upper()} in the box"),
                  (f"{name}_high", float(high), unit, f"highest {name.upper()} in the box")]
    return [_row("view_range", meaning, cells)]


def _box(box: Any, meaning: str = "The box over T, X and Y whose events were used.") -> list[Output]:
    return [] if box is None else _view_range(box.lower, box.upper, meaning)


def _centres(edges: Array) -> Array:
    return np.asarray((edges[:-1] + edges[1:]) / 2)


def _histogram(name: str, axis: str, unit: str, edges: Array, meaning: str, columns: Sequence[Column],
               drawn: tuple[str, ...] = ("counts",)) -> ResultTable:
    """A 1D histogram: bin centres and widths, then ``columns`` (one value per bin)."""
    return ResultTable(name, (Column(axis, _centres(edges), unit, "bin centre"),
                              Column("bin_width", np.diff(edges), unit, "bin width"), *columns),
                       meaning, PlotHint(axis, drawn, "steps"))


def _counts(counts: Array, meaning: str = "events in the bin") -> Column:
    return Column("counts", counts, "", meaning)


def _grid(name: str, across: tuple[str, str], up: tuple[str, str], edges: tuple[Array, Array], image: Array,
          value: Column, meaning: str) -> ResultGrid:
    """An image held as (across bins, up bins), as every bundled analysis holds it, on a grid (up, across).
    ``value``: the name, unit and meaning of its values (its own values are not used)."""
    return ResultGrid(name, Column(across[0], _centres(edges[0]), across[1], "bin centre, across"),
                      Column(up[0], _centres(edges[1]), up[1], "bin centre, up"),
                      Column(value.name, np.asarray(image).T, value.unit, value.meaning), meaning)


def _value(name: str, unit: str, meaning: str) -> Column:
    """A grid's value column without its values (``_grid``)."""
    return Column(name, np.empty(0), unit, meaning)


def _curve(name: str, x: Column, y: Column, meaning: str) -> ResultTable:
    return ResultTable(name, (x, y), meaning, PlotHint(x.name, (y.name,), "line"))


# A fit's parameters, named for a reader who doesn't have the model at hand.
_FIT_NAMES = {"thermal": "thermal_amplitude", "condensate": "condensate_amplitude", "ratio": "radius_over_sigma"}


def _fit_cells(fit: Any, unit: str, error: str, heights: str = "in events per bin") -> list[Cell]:
    """A fit that worked: its model's key, every parameter and extra ± SE, and χ². ``unit`` is the x axis's."""
    cells: list[Cell] = [("model", str(fit.model.key), "", f"the fitted model: {fit.model.title}")]
    for parameter in fit.model.parameters:
        width = parameter.role in ("position", "width")
        meaning = f"{parameter.title}{f', {heights}' if parameter.role == 'height' else ''}"
        name = _FIT_NAMES.get(parameter.name) or str(parameter.name)
        cells += _estimate(name, fit.estimates[parameter.name], unit if width else "", meaning, error)
    for extra in fit.model.extras:  # (Lengths along x: a bimodal fit's Thomas–Fermi radius.)
        cells += _estimate(extra.name, fit.estimates[extra.name], unit,
                           f"{extra.title}, from the fitted parameters", f"{error}, propagated to first order")
    return cells + [("chi2", float(fit.chi2), "", "χ² of the fit"),
                    ("degrees_of_freedom", int(fit.dof), "", "bins fitted less parameters"),
                    ("reduced_chi2", float(fit.reduced_chi2), "", "χ² per degree of freedom")]


# Counts per shot


def _shot_time_columns(axis: Any) -> list[Column]:
    """The shots' times, when a per-shot plot of Basic plots v2 has them along x."""
    return [Column("time", axis.x, "s", EPOCH), Column("time_from_txy", axis.fallback, "", FROM_TXY)] \
        if axis.by_time else []


def _shot_counts(action: str, data: Any) -> list[Output]:
    """Counts per shot (Basic plots v1 and the DLD port)."""
    cells: list[Cell] = [("events", int(data.counts.sum()), "", "events in the chosen shots")]
    if hasattr(data, "masked"):
        cells.append(("events_masked", int(data.masked), "", "events the mask took out (not counted)"))
    return [_events("The shots and events counted.", len(data.shots), data.total_shots or len(data.shots), *cells),
            ResultTable("counts", (Column("shot", data.shots, "", "shot number"),
                                   Column("counts", data.counts, "", "events in the shot")),
                        "One row per shot: its events.", PlotHint("shot", ("counts",)))]


def _shot_counts_v2(action: str, data: Any) -> list[Output]:
    """Counts per shot (Basic plots v2): by shot number, or by time, when shots without one are left out."""
    axis = data.axis
    return [_events("The shots and events counted.", data.chosen, data.total_shots,
                    ("events", int(data.counts.sum()), "", "events in the shots listed"),
                    ("shots_without_time", len(axis.untimed), "", "chosen shots left out for having no time")),
            ResultTable("counts", (Column("shot", axis.shots, "", "shot number"), *_shot_time_columns(axis),
                                   Column("counts", data.counts, "", "events in the shot")),
                        "One row per shot, in the plot's order: its events.",
                        PlotHint("time" if axis.by_time else "shot", ("counts",)))]


def _shot_times(action: str, data: Any) -> list[Output]:
    """Shot times: each shot's time and events, and the gap since the previous shot."""
    shot = Column("shot", data.shots, "", "shot number")
    time = Column("time", data.times, "s", EPOCH)
    return [_events("The shots and events used.", data.chosen, data.total_shots,
                    ("shots_without_time", int(data.untimed), "", "chosen shots left out for having no time"),
                    ("events", int(data.counts.sum()), "", "events in the shots listed"),
                    ("events_masked", int(data.masked), "", "events the mask took out (not counted)")),
            ResultTable("counts", (shot, time, Column("time_from_txy", data.fallback, "", FROM_TXY),
                                   Column("counts", data.counts, "", "events in the shot")),
                        "One row per shot: when it was taken and its events.",
                        PlotHint("time", ("counts",), "points")),
            ResultTable("gaps", (shot, time,
                                 Column("gap", data.gaps, "s", "time since the previous shot by number (NaN for the "
                                                               "first; negative: taken before it)"),
                                 Column("gap_from_txy", data.gap_fallback, "",
                                        "whether either end of the gap is a TXY file's time")),
                        "One row per shot: the time since the shot before it.",
                        PlotHint("time", ("gap",), "points"))]


# T, X, Y histograms


def _histogram_events(data: Any) -> ResultTable:
    cells: list[Cell] = []
    for (name, _), item in zip(AXES, data.items):
        cells += [(f"{name}_events", int(item.total), "", f"events the {name.upper()} histogram was given"),
                  (f"{name}_outside", int(item.outside), "", "of them, outside its range")]
    if hasattr(data, "masked"):
        cells.append(("events_masked", int(data.masked), "", "events the mask took out (not counted)"))
    return _events("The shots and events used, per histogram.", len(data.shots), data.total_shots, *cells)


def _newest(shot: int | None, counts: Array | None) -> list[Column]:
    """The highlighted newest shot's own counts in a histogram's bins, when it has them."""
    return [] if shot is None or counts is None else [
        Column("newest_shot_counts", counts, "", f"events of shot {shot} alone in the bin")]


def _newest_columns(data: Any, index: int) -> list[Column]:
    return _newest(data.newest_shot, data.newest[index] if index < len(data.newest) else None)


def _histograms(action: str, data: Any) -> list[Output]:
    """T, X, Y histograms (Basic plots v1 and v2)."""
    found: list[Output] = [_histogram_events(data)]
    for index, ((name, unit), item) in enumerate(zip(AXES, data.items)):
        if item.total:  # (Without events its one bin is a placeholder.)
            found.append(_histogram(f"histogram_{name}", name, unit, item.edges,
                                    f"Histogram of {name.upper()} over the chosen shots, one row per bin.",
                                    [_counts(item.counts), *_newest_columns(data, index)]))
    return found


def _histograms_dld(action: str, data: Any) -> list[Output]:
    """T, X, Y histograms of the DLD port: as rates and smoothed when set so, their fits and the condensate's
    properties."""
    found: list[Output] = [_histogram_events(data)]
    for index, ((name, unit), item) in enumerate(zip(AXES, data.items)):
        if not item.total:
            continue
        columns, drawn = [_counts(item.counts)], ["counts"]
        if data.units == RATE:
            # (The plot's rate is per ms or per mm.)
            columns.append(Column("rate", item.counts * data.factor(index) * PER_MILLI, f"1/{unit}",
                                  "counts / bin width / number of shots"))
            drawn = ["rate"]
        if index < len(data.smoothed):
            columns.append(Column("smoothed", data.smoothed[index], "",
                                  f"counts per bin smoothed with a Gaussian of σ = {data.smoothing[index]:g} {unit}"))
            if data.units != RATE:
                drawn.append("smoothed")
        found.append(_histogram(f"histogram_{name}", name, unit, item.edges,
                                f"Histogram of {name.upper()} over the chosen shots, one row per bin.",
                                [*columns, *_newest_columns(data, index)], tuple(drawn)))
        fit = data.fit(index)
        if fit is not None and fit.ok:
            found += _axis_fit(name, unit, fit)
    if data.bec is not None and data.bec.properties is not None:
        found += _condensate(data.bec)
    return found


def _axis_fit(name: str, unit: str, fit: Any) -> list[Output]:
    error = SMOOTHED_SE if fit.on_smoothed else POISSON_SE
    cells = _fit_cells(fit.fit, unit, error)
    cells += _estimate("sigma_v", fit.sigma_v, "m/s", "velocity spread from the (thermal) σ: g σ along T, σ / fall "
                                                      "time along X and Y",
                       f"σ's {error}, scaled; the constants taken as exact")
    cells += _estimate("temperature", fit.temperature, "K", TEMPERATURE,
                       f"σ's {error}, propagated to first order; the constants taken as exact")
    part = " in the slice (not the whole cloud's)" if fit.fit.model.slice else ""
    if "condensate" in fit.fit.model.names:
        cells += _estimate("condensate_fraction", condensate_fraction(fit.fit), "",
                           f"N0/N{part}, from the fitted parts' areas",
                           f"{error}, propagated to first order")
    return [_row(f"fit_{name}", f"The fit of the {name.upper()} histogram.", cells),
            _curve(f"fit_curve_{name}", Column(name, fit.x, unit),
                   Column("counts", fit.y, "", "the fitted model, in events per bin of the histogram"),
                   f"The fitted curve over the {name.upper()} histogram.")]


def _condensate(readout: Any) -> list[Output]:
    """The BEC properties read from one axis's fit, and what its Thomas–Fermi radius says on its own."""
    found = readout.properties
    error = ("standard error propagated to first order from the fit's covariance (counting noise only: the "
             "constants' own uncertainty isn't in it)")
    radial, _, axial = found.radii
    cells: list[Cell] = [("axis", str(readout.axis), "", "the histogram whose fit the properties come from"),
                         ("model", str(readout.model), "", "that fit's model")]
    for name, estimate, unit, meaning in (
            ("atoms", found.atoms, "", "atoms per shot N: events / shots / detector quantum efficiency"),
            ("condensed_atoms", found.condensed, "", "condensed atoms per shot N0 (0: the fit has no condensate)"),
            ("condensate_fraction", found.fraction, "", "N0/N"),
            ("temperature", found.temperature, "K", TEMPERATURE),
            ("tc_ideal", found.tc_ideal, "K", "critical temperature of N ideal atoms in the trap"),
            ("tc_finite_size", found.tc_finite_size, "K", "critical temperature with the finite-size shift"),
            ("tc", found.tc, "K", "critical temperature with the finite-size and interaction shifts"),
            ("t_over_tc", found.t_over_tc, "", "temperature over tc"),
            ("t_over_tc_from_fraction", found.t_over_tc_ideal, "", "(1 − N0/N)^(1/3): T/Tc of an ideal gas"),
            ("chemical_potential", found.chemical_potential, "J", "Thomas–Fermi chemical potential μ from N0"),
            ("mu_over_kt", found.mu_over_kt, "", "μ / k_B T"),
            ("radius_radial", radial, "m", "in-trap Thomas–Fermi radius along the trap's radial axes"),
            ("radius_axial", axial, "m", "in-trap Thomas–Fermi radius along the trap's long axis"),
            ("peak_density", found.peak_density, "1/m^3", "in-trap peak density of the condensate"),
            ("saturated_thermal_atoms", found.saturated_thermal, "", "thermal atoms a saturated ideal cloud holds at "
                                                                     "this temperature"),
            ("efficiency_from_thermal", found.implied_qe_thermal, "", "the detector quantum efficiency at which the "
                                                                      "counted thermal atoms are that many")):
        cells += _estimate(name, estimate, unit, meaning, error)
    outputs: list[Output] = [_row("condensate", "The cloud's properties per shot, from one fit and the trap's "
                                                "constants.", cells)]
    check = found.from_radius
    if check is not None:
        cells = [("axis", str(check.axis), "", "the histogram the radius was fitted on")]
        for name, estimate, unit, meaning in (
                ("radius_at_detector", check.at_detector, "m", "fitted Thomas–Fermi radius after the fall"),
                ("radius_in_trap", check.in_trap, "m", "the same radius in the trap"),
                ("chemical_potential", check.chemical_potential, "J", "chemical potential that radius implies"),
                ("condensed_atoms", check.condensed, "", "condensed atoms that radius implies (no efficiency needed)"),
                ("implied_efficiency", check.implied_qe, "", "counted condensed atoms over those the radius implies: "
                                                             "the detector quantum efficiency")):
            cells += _estimate(name, estimate, unit, meaning, error if name != "implied_efficiency" else
                               f"{error}; it takes the counted atoms and the radius as independent, though one fit "
                               "gave both")
        outputs.append(_row("condensate_from_radius", "What the fitted Thomas–Fermi radius says without the detector "
                                                      "quantum efficiency.", cells))
    return outputs


# 2D histograms


def _plane_histograms(action: str, data: Any) -> list[Output]:
    """XY, XT and YT histograms: each plane's counts, and its image when that is filtered or a rate per shot."""
    grids: list[Output] = []
    rows: list[tuple[str, int, int, int, int, int]] = []
    for plane in data.items:
        item = plane.histogram
        rows.append((item.plane, item.total, item.summed, item.inside, item.outside,
                     plane.dots.drawn if plane.dots is not None else 0))
        if not item.inside:
            continue
        key = item.plane.lower()
        across, up = ((name.lower(), "s" if name == "T" else "m") for name in item.axes[:2])
        edges = (item.h_edges, item.v_edges)
        what = f"over the chosen shots, {item.axes[0]} across and {item.axes[1]} up, {item.axes[2]} summed"
        grids.append(_grid(f"counts_{key}", across, up, edges, item.counts,
                           _value("counts", "", "events in the bin"), f"Events per bin {what}."))
        if not plane.per_shot and not plane.filters:
            continue
        filtered = f", after the filters: {' → '.join(plane.filters)}" if plane.filters else ""
        if plane.per_shot:
            # (The plot's rate is per mm² or per mm·ms.)
            value = _value("rate", "1/m^2" if key == "xy" else "1/(m·s)",
                           f"events / bin area / number of shots{filtered}")
            image = plane.image * PER_MILLI2
        else:
            value, image = _value("counts", "", f"events per bin{filtered}"), plane.image
        grids.append(_grid(f"image_{key}", across, up, edges, image, value, f"The image shown {what}."))
    # (Plain columns, so that no planes on still has the right types.)
    names = ("events", "events_summed", "events_in_image", "events_outside", "events_drawn")
    meanings = ("events in the chosen shots", "of them, inside the summed axis's bounds",
                "of them, in the image's bins", "of the summed events, outside the image",
                "events drawn as single dots (0: drawn as an image)")
    planes = [ResultTable("planes", (Column("plane", np.asarray([row[0] for row in rows], dtype=np.str_)),
                                     *(Column(name, np.asarray([row[index] for row in rows], dtype=np.int64), "", text)
                                       for index, (name, text) in enumerate(zip(names, meanings), start=1))),
                          "One row per plane shown: its events.")] if rows else []
    return [_events("The shots used.", len(data.shots), data.total_shots), *planes, *grids]


def _plane_projections(action: str, data: Any) -> list[Output]:
    """Plane projections: each plane's histogram of the velocities flattened onto it. Of the 3D view, only how
    many events it draws."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.events), "", "events in the chosen shots"),
        ("events_in_range", int(data.converted), "", "of them, inside the view range"),
        ("events_with_velocity", int(data.valid), "", "of them, with a velocity (arrived after the release)"),
        ("events_drawn", len(data.points), "", "events drawn in the 3D view (a random sample beyond its cap)"))]
    images = data.images
    if not images:
        return found
    planes = [image.plane for image in images]
    angles = np.radians(np.asarray([plane.angles() for plane in planes], dtype=np.float64))  # (Set in degrees.)
    centres = np.asarray([plane.centre for plane in planes], dtype=np.float64)
    found.append(ResultTable("planes", (
        Column("plane", np.asarray([plane.label for plane in planes])),
        Column("orientation", np.asarray([plane.preset for plane in planes]), "",
               "XY, XT (v_x, v_z) or YT (v_y, v_z), or custom: set by the angles"),
        Column("across_angle", angles[:, 0], "rad", "direction of the across axis, from v_x towards v_y"),
        Column("tilt", angles[:, 1], "rad", "tilt up from horizontal about the across axis"),
        Column("spin", angles[:, 2], "rad", "rotation of the two in-plane axes about the normal"),
        *(Column(f"centre_v_{axis}", centres[:, index], "m/s", "a point of the plane: the image's axes start there")
          for index, axis in enumerate("xyz")),
        Column("thickness", np.asarray([plane.thickness for plane in planes], dtype=np.float64), "m/s",
               "full thickness of the slice flattened onto the plane (0: every event)"),
        Column("events_in_slice", np.asarray([image.kept for image in images], dtype=np.int64), "",
               "events within the thickness"),
        Column("events_in_image", np.asarray([image.inside for image in images], dtype=np.int64), "",
               "of them, in the image's bins")), "One row per plane: where it lies and its events."))
    for image in images:
        across, up = image.plane.axis_names()
        name = image.plane.label.lower().replace(" ", "_")
        found.append(_grid(f"counts_{name}", (across, "m/s"), (up, "m/s"), (image.h_edges, image.v_edges),
                           image.counts, _value("counts", "", "events in the bin"),
                           f"Events per bin on {image.plane.label}, {across} across and {up} up, measured from the "
                           "plane's centre."))
    return found


def _density(data: Any) -> list[Output]:
    """One density image with its events and view range."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.total), "", "events in the chosen shots, less the masked ones"),
        ("events_masked", int(data.masked), "", "events the mask took out (not counted)"),
        ("events_in_range", int(data.events), "", "events inside the view range: those in the image")),
        *_box(data.box)]
    if not data.events:
        return found
    across, up = (AXES[axis] for axis in data.axes)
    edges = (data.edges_h, data.edges_v)
    blurred = f", blurred with a Gaussian of σ = {data.blur:g} bins" if data.blur else ""
    what = f"{across[0].upper()} across and {up[0].upper()} up, the third axis summed"
    if data.per_shot:
        # (The plot's rate is per mm² or per mm·ms.)
        value = _value("rate", "1/m^2" if data.projection == "XY" else "1/(m·s)",
                       f"events / bin area / number of shots{blurred}")
        image = data.image * PER_MILLI2
    else:
        value, image = _value("counts", "", f"events per bin{blurred}"), data.image
    found.append(_grid(f"density_{data.projection.lower()}", across, up, edges, image, value,
                       f"Density image of the chosen shots, {what}."))
    if data.newest_shot is not None and data.newest.shape == data.image.shape:
        found.append(_grid("newest_shot", across, up, edges, data.newest,
                           _value("counts", "", "events per bin, blurred by at least 2 bins (one shot is sparse)"),
                           f"Shot {data.newest_shot} alone on the same bins, {what}."))
    return found


def _density_images(action: str, data: Any) -> list[Output]:
    """Density images: the image, or what Find hot spots found on it."""
    if not hasattr(data, "density"):
        return _density(data)
    found, search = _density(data.density), data.search
    if search is None:
        return found
    found.append(_grid("background", AXES[1], AXES[2], (search.edges_x, search.edges_y), search.background,
                       _value("counts", "", "expected events per bin (NaN outside the detector's filled area)"),
                       "The local background each bin was compared with."))
    found.append(_row("search", "How the spots were searched for.", (
        ("spots", len(search.spots), "", "spots listed"),
        ("spots_not_listed", int(search.left_out), "", "weaker spots beyond the most that are listed"),
        ("spots_dropped", int(search.dropped), "", "single bins with too small an excess to be offered"),
        ("bins_tested", int(search.tested), "", "bins of the filled area tested"),
        ("p_limit", float(search.p_limit), "", "a bin is significant below this probability"),
        ("background_sigma", float(search.scale), "m", "σ of the Gaussian that smooths the background"))))
    spots = search.spots
    if spots:
        def listed(function: Callable[[Any], float]) -> Array:
            return np.asarray([function(spot) for spot in spots], dtype=np.float64)

        found.append(ResultTable("spots", (
            Column("x", listed(lambda spot: spot.circle.x), "m", "centre of the circle offered"),
            Column("y", listed(lambda spot: spot.circle.y), "m", "centre of the circle offered"),
            Column("radius", listed(lambda spot: spot.circle.r), "m", "radius of the circle offered"),
            Column("bins", np.asarray([spot.bins for spot in spots], dtype=np.int64), "", "bins in the spot"),
            Column("events", np.asarray([spot.counts for spot in spots], dtype=np.int64), "", "events in its bins"),
            Column("excess", listed(lambda spot: spot.excess), "", "of them, above the local background"),
            Column("p_value", listed(lambda spot: spot.p_value), "",
                   "chance that background alone fills its most significant bin as much")),
            "One row per hot spot, strongest first: a circle to review and mask."))
    return found


# 3D scatters


def _scatter(action: str, data: Any) -> list[Output]:
    """3D scatters: how many events the plot draws and the box it crops to, never the events."""
    crop = data.crop
    cells: list[Cell] = [("events", int(crop.total), "", "events in the chosen shots")]
    if hasattr(data, "masked"):
        cells = [("events", int(crop.total), "", "events in the chosen shots, less the masked ones"),
                 ("events_masked", int(data.masked), "", "events the mask took out (not counted)")]
    cells += [("events_in_range", int(crop.kept), "", "events inside the box shown"),
              ("events_drawn", int(data.shown), "", "events drawn (a random sample beyond the display cap)")]
    if data.newest_shot is not None:
        cells += [("newest_shot", int(data.newest_shot), "", "the highlighted shot"),
                  ("newest_shot_drawn", len(data.newest), "", "its events drawn")]
    return [_events("The shots and events used; the events themselves aren't given.", len(data.shots),
                    data.total_shots, *cells),
            *_box(crop, "The box over T, X and Y that the scatter shows.")]


# Transfer fractions


def _transfer(data: Any, rows: Array | None, shots: Array, extra: Sequence[Column], x: str,
              untimed: int) -> list[Output]:
    """The fractions of the shots listed (``rows`` of the counted ones; None: all of them), the orders and the
    T histogram they were found in."""
    orders = data.orders
    counts, fractions = data.counts, data.fractions
    cells: list[Cell] = [
        ("events", int(data.events), "", "events in the chosen shots, before the XY box"),
        ("shots_counted", len(data.shots), "", "shots with more events in the XY box than the minimum"),
        ("minimum_counts", int(data.minimum), "", "shots with no more events than this are left out")]
    if hasattr(data, "masked"):
        cells.append(("events_masked", int(data.masked), "", "of those events, the ones the mask took out"))
    if untimed:
        cells.append(("shots_without_time", untimed, "", "counted shots not listed for having no time"))
    found: list[Output] = [_events("The shots and events used.", data.chosen, data.total_shots, *cells)]
    if not len(data.shots):
        return found
    middles = orders.centre + np.asarray(orders.numbers) * orders.spacing
    windows = np.asarray([orders.window(order) for order in orders.numbers], dtype=np.float64)
    found += [
        _row("orders_found", "Where the orders lie in T.", (
            ("centre", float(orders.centre), "s", "arrival time of order 0"),
            ("spacing", float(orders.spacing), "s", "time between neighbouring orders"),
            ("half_width", float(orders.half_width), "s", "half the width of each order's window"),
            ("detected", bool(data.detected), "", "whether order 0 was found in this run's events (else as set)"),
            ("jumped", int(data.jumped), "", "orders that order 0 moved since the last detection (0: none)"))),
        ResultTable("orders", (
            Column("order", np.asarray(orders.numbers, dtype=np.int64), "", "diffraction order (+1 arrives later)"),
            Column("t", middles, "s", "middle of its window"),
            Column("t_low", windows[:, 0], "s", "start of its window (included)"),
            Column("t_high", windows[:, 1], "s", "end of its window (not included)"),
            Column("counts", counts.sum(axis=0), "", "events in its window over the shots counted")),
            "One row per order: its window in T and its events.")]
    if len(shots):
        chosen = slice(None) if rows is None else rows
        names = tuple(f"fraction_{order:+d}" if order else "fraction_0" for order in orders.numbers)
        found.append(ResultTable("fractions", (
            Column("shot", shots, "", "shot number"), *extra,
            *(Column(name, fractions[chosen, index], "",
                     f"order {order}'s events over all the orders' in the shot (NaN: none in any window)")
              for index, (name, order) in enumerate(zip(names, orders.numbers))),
            *(Column(name.replace("fraction", "counts"), counts[chosen, index], "", f"events in order {order}'s window")
              for index, (name, order) in enumerate(zip(names, orders.numbers)))),
            "One row per shot counted: the share of its events in each order.", PlotHint(x, names)))
    edges, histogram = data.histogram
    if len(histogram):
        fresh = data.newest if data.newest_shot is not None and len(data.newest) == len(histogram) else None
        found.append(_histogram("histogram_t", "t", "s", edges,
                                "Histogram of T around the orders over the shots counted, one row per bin.",
                                [_counts(histogram), *_newest(data.newest_shot, fresh)]))
    return found


def _transfer_fractions(action: str, data: Any) -> list[Output]:
    """Transfer fractions (Basic plots v1 and the DLD port)."""
    return _transfer(data, None, data.shots, (), "shot", 0)


def _transfer_fractions_v2(action: str, data: Any) -> list[Output]:
    """Transfer fractions (Basic plots v2): by shot number, or by time, when shots without one are left out."""
    axis = data.axis
    return _transfer(data, data.rows, axis.shots, _shot_time_columns(axis), "time" if axis.by_time else "shot",
                     len(axis.untimed))


# Position against T, and spectra


def _spectrum(name: str, spectrum: Any, unit: str, scale: float, what: str) -> list[Output]:
    """A spectrum (without 0 Hz, where the mean was subtracted) and its peaks. ``scale`` turns the trace's unit
    into the SI ``unit``; a power spectrum's values are its square."""
    quantity = "power" if spectrum.power else "amplitude"
    power = 2 if spectrum.power else 1
    value_unit, factor = f"{unit}^2" if spectrum.power and unit else unit, scale ** power
    meaning = "amplitude squared (not per Hz)" if spectrum.power else "amplitude of a sine at this frequency"
    found: list[Output] = [
        _row(f"{name}_resolution", f"What the spectrum of {what} can tell apart.", (
            ("bin_spacing", float(spectrum.bin_spacing), "Hz", "1 over the trace's length"),
            ("resolution", float(spectrum.resolution), "Hz", "about how far apart two lines must be to be told apart"),
            ("nyquist", float(spectrum.nyquist), "Hz", "the highest frequency: half the sampling rate"))),
        ResultTable(name, (Column("frequency", spectrum.frequencies[1:], "Hz"),
                           Column(quantity, spectrum.values[1:] * factor, value_unit, meaning)),
                    f"One-sided spectrum of {what}, corrected for the averaging within its bins.",
                    PlotHint("frequency", (quantity,), log_y=True))]
    if spectrum.peaks:
        found.append(ResultTable(f"{name}_peaks", (
            Column("frequency", np.asarray([peak.frequency for peak in spectrum.peaks], dtype=np.float64), "Hz",
                   "refined between the frequencies computed"),
            Column(quantity, np.asarray([peak.value for peak in spectrum.peaks], dtype=np.float64) * factor,
                   value_unit, meaning),
            Column("prominence", np.asarray([peak.prominence for peak in spectrum.peaks], dtype=np.float64) * scale,
                   unit, "how far the peak stands out, in amplitude, before the correction for the bins' averaging")),
            f"One row per peak of the spectrum of {what}, most prominent first."))
    return found


def _mean_position(action: str, data: Any) -> list[Output]:
    """Mean X, Y against T: per T bin the mean position and SD, and their spectra when asked for."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.total), "", "events in the chosen shots, less the masked ones"),
        ("events_masked", int(data.masked), "", "events the mask took out (not counted)"),
        ("events_in_range", int(data.events), "", "events inside the view range"),
        ("minimum_events", int(data.minimum), "", "bins with fewer events have no mean or SD (NaN)")),
        *_box(data.box)]
    if not len(data.counts):
        return found
    bins = (Column("t", data.centres, "s", "bin centre"), Column("bin_width", np.diff(data.edges), "s", "bin width"),
            Column("counts", data.counts, "", "events in the bin"))
    for name, quantity, meaning, error in (
            ("mean_position", "mean", "mean {} of the bin's events",
             "standard error of the mean, SD / √n over the bin's n events, taken as independent (movement from shot "
             "to shot isn't in it)"),
            ("position_sd", "sd", "standard deviation of {} over the bin's events",
             "standard error of the SD, SD / √(2(n − 1)) for n independent, normally distributed events")):
        columns, drawn = [], []
        for trace in data.traces:
            column = f"{quantity}_{trace.axis.lower()}"
            drawn.append(column)
            # (The plot's traces are in mm.)
            columns += [Column(column, getattr(trace, quantity) * MM, "m", meaning.format(trace.axis)),
                        Column(f"{column}_error", getattr(trace, f"{quantity}_se") * MM, "m", error)]
        found.append(ResultTable(name, (*bins, *columns), "One row per T bin.",
                                 PlotHint("t", tuple(drawn), errors={column: f"{column}_error" for column in drawn})))
    for trace, spectrum in zip(data.traces, data.spectra):
        found += _spectrum(f"spectrum_{trace.axis.lower()}", spectrum, "m", MM, f"the mean {trace.axis} against T")
    return found


def _t_spectrum(action: str, data: Any) -> list[Output]:
    """T spectrum: the T profile summed over the shots, its spectrum and the spectrum's peaks."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.total), "", "events in the chosen shots, less the masked ones"),
        ("events_masked", int(data.masked), "", "events the mask took out (not counted)"),
        ("events_in_profile", int(data.events), "", "events in the profile's bins")), *_box(data.box)]
    if not len(data.counts):
        return found
    # (The plot's rate is in kHz per shot.)
    columns, drawn, unit, scale = [_counts(data.counts)], "counts", "", 1.0
    if data.per_shot:
        columns.append(Column("rate", data.profile * PER_MILLI, "1/s", "counts / bin width / number of shots"))
        drawn, unit, scale = "rate", "1/s", PER_MILLI
    found.append(ResultTable("profile", (Column("t", data.centres, "s", "bin centre"),
                                         Column("bin_width", np.full(len(data.counts), data.width), "s", "bin width"),
                                         *columns),
                             "T profile summed over the chosen shots, one row per bin.",
                             PlotHint("t", (drawn,), "steps")))
    if data.spectrum is not None:
        found += _spectrum("spectrum", data.spectrum, unit, scale,
                           "the T profile, in events per second per shot" if data.per_shot
                           else "the T profile, in events per bin")
    return found


# Release time and velocities


def _detection_error(found: Any) -> str:
    """What the SE of a detected release or arrival time is (``ReleaseTime.error``)."""
    if found.error == "shot bootstrap":
        return "shot bootstrap: the standard deviation of the detection over resamples of whole shots"
    if found.fit is not None and found.fit.ok:
        return (f"{POISSON_SE} of the arrival, within the run (the arrival's movement from shot to shot isn't in it; "
                "the fall time is taken as exact)")
    return ("standard error of the mean time of the peak's events, SD / √n, within the run (the arrival's movement "
            "from shot to shot isn't in it; the fall time is taken as exact)")


def _origin_error(found: Any) -> str:
    """What the SE of a detected trap origin is."""
    if found.error == "shot bootstrap":
        return "shot bootstrap: the standard deviation of the detection over resamples of whole shots"
    return ("standard error of the mean position, SD / √n over the events used, within the run (movement from shot "
            "to shot isn't in it)")


def _steps(name: str, axis: str, unit: str, histogram: tuple[Array, Array], meaning: str) -> list[Output]:
    """A histogram held as (edges, counts), when there is one."""
    edges, counts = histogram
    return [_histogram(name, axis, unit, edges, meaning, [_counts(counts)])] if len(counts) else []


def _release_time(action: str, data: Any) -> list[Output]:
    """Release time: t_r and the trap's origin, the arrival's fit, and the histograms they came from."""
    outputs: list[Output] = [_events("The shots and events used.", len(data.shots), data.total_shots,
                                     ("events", int(data.events), "", "events in the chosen shots"),
                                     ("events_searched", int(data.searched), "", "of them, inside Search T"))]
    found = data.release
    if found is not None and found.ok:
        cells = _estimate("release_time", found.value, "s", "when the atoms left the trap: the arrival less the fall "
                                                            "time", _detection_error(found))
        cells += [("release_time_error_within_run", float(found.within_run_se), "s",
                   "the arrival's own standard error within the run, without its movement from shot to shot"),
                  ("fall_time", float(found.fall_time), "s", "fall time from the trap to the detector (a constant)"),
                  ("arrival_time", float(found.arrival.value), "s", "arrival of the cloud released at rest")]
        cells += _estimate("arrival_sigma", found.width, "s", "the cloud's spread in arrival time",
                           POISSON_SE if math.isfinite(found.width.se) else "not known: it is the events' own SD")
        for axis, estimate in zip("xy", found.origin):
            cells += _estimate(f"origin_{axis}", estimate, "m", f"the trap's {axis.upper()} on the detector",
                               _origin_error(found))
        cells += [("origin_events", int(found.origin_events), "", "events the origin came from"),
                  ("origin_background", float(found.origin_background), "", "estimated share of them that is "
                                                                            "background (NaN: unknown)"),
                  ("unsure", bool(found.unsure), "", "whether another peak could be the cloud released at rest")]
        outputs.append(_row("release", "The release time and the trap's position above the detector.", cells))
        if found.peaks:
            peaks = found.peaks
            outputs.append(ResultTable("peaks", (
                Column("t", np.asarray([peak.position for peak in peaks], dtype=np.float64), "s",
                       "mean time of the events near the top"),
                Column("height", np.asarray([peak.height for peak in peaks], dtype=np.float64), "",
                       "smoothed events per bin at the top"),
                Column("fwhm", np.asarray([peak.fwhm for peak in peaks], dtype=np.float64), "s",
                       "full width at half maximum"),
                Column("events", np.asarray([peak.events for peak in peaks], dtype=np.int64), "",
                       "events within half that width of t")),
                "One row per peak found in T, tallest first (the first is taken for the cloud at rest)."))
        if found.fit is not None and found.fit.ok:
            outputs.append(_row("arrival_fit", "The fit of the arrival peak.",
                                _fit_cells(found.fit, "s", POISSON_SE, "in events per bin of the fit")))
    outputs += _steps("histogram_t", "t", "s", data.overview, "Histogram of T over the events searched.")
    outputs += _steps("arrival", "t", "s", data.zoom, "Histogram of T around the arrival.")
    x, y = data.curve
    if len(x):
        outputs.append(_curve("arrival_curve", Column("t", x, "s"),
                              Column("counts", y, "", "the fitted profile, in events per bin of the arrival histogram"),
                              "The fitted arrival over its fit window."))
    outputs += _steps("arrival_x", "x", "m", data.x_hist, "Histogram of X over the events around the arrival.")
    outputs += _steps("arrival_y", "y", "m", data.y_hist, "Histogram of Y over the events around the arrival.")
    return outputs


def _velocity_source(release: Any, release_from: str, origin: tuple[float, float], origin_from: str,
                     detection: Any) -> list[Output]:
    """What T, X and Y were converted to velocities with: the release time and the trap's origin. ``detection``:
    this run's own, where the origin's error comes from."""
    if release is None or not release.ok:
        return []
    cells: list[Cell] = [("release_time", float(release.value.value), "s", "when the atoms left the trap")]
    if math.isfinite(release.value.se):
        cells.append(("release_time_error", float(release.value.se), "s", _detection_error(release)))
    cells += [("release_from", release_from, "", "the settings layer that set it, or detected in this run"),
              ("fall_time", float(release.fall_time), "s", "fall time from the trap to the detector (a constant)")]
    detected = detection if origin_from.startswith("detected") and detection is not None else None
    for index, axis in enumerate("xy"):
        cells.append((f"origin_{axis}", float(origin[index]), "m", f"the trap's {axis.upper()} on the detector"))
        if detected is not None:
            cells.append((f"origin_{axis}_error", float(detected.origin[index].se), "m", _origin_error(detected)))
    cells.append(("origin_from", origin_from, "", "manual (set), detected in this run, or assumed at 0"))
    return [_row("velocity_source", "The release time and trap position the velocities were computed with.", cells)]


def _velocity(action: str, data: Any) -> list[Output]:
    """Velocity distributions: v_z, v_x and v_y histograms, their fits, and the 2D density. Always in m/s, whatever
    unit the plot shows."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.events), "", "events in the chosen shots, less the masked ones"),
        ("events_masked", int(data.masked), "", "events the mask took out (not counted)"),
        ("events_in_range", int(data.converted), "", "events inside the view range"),
        ("events_with_velocity", int(data.velocities), "", "of them, with a velocity (arrived after the release)"),
        *((f"{item.axis}_outside", int(item.outside), "", f"velocities outside the {item.axis} histogram's range")
          for item in data.axes)),
        *_box(data.box), *_velocity_source(data.release, data.release_source, data.origin, data.origin_how,
                                           data.detection)]
    for item in data.axes:
        name = item.axis
        found.append(_histogram(f"histogram_{name}", name, "m/s", item.edges,
                                f"Histogram of the velocities' {name} at release, one row per bin.",
                                [_counts(item.counts), *_newest(data.newest_shot, item.newest)]))
        if item.fit is None or not item.fit.ok:
            continue
        cells = _fit_cells(item.fit, "m/s", POISSON_SE)
        cells += _estimate("temperature", item.temperature, "K", TEMPERATURE,
                           f"σ's {POISSON_SE}, propagated to first order; the constants taken as exact")
        x = np.linspace(item.edges[0], item.edges[-1], CURVE_POINTS)
        found += [_row(f"fit_{name}", f"The Gaussian fit of the {name} histogram.", cells),
                  _curve(f"fit_curve_{name}", Column(name, x, "m/s"),
                         Column("counts", item.fit.evaluate(x), "", "the fitted model, in events per bin of the "
                                                                    "histogram"),
                         f"The fitted curve over the {name} histogram.")]
    density = data.density
    if density is not None:
        across, up = density.mode.split("–")
        found.append(_grid("density", (across, "m/s"), (up, "m/s"), (density.edges_h, density.edges_v), density.image,
                           _value("counts", "", "events in the bin"),
                           f"Events per bin over {across} across and {up} up."))
    return found


# Correlations


def _separation(spec: Any) -> str:
    """What a g² curve's x is, for the pair v₁, v₂."""
    back = spec.mode == "bb"
    if spec.geometry == "radial":
        return "|v₁ + v₂ − 2v₀|, v₀ the source's velocity" if back else "|v₁ − v₂|"
    axis = VELOCITY_AXES[spec.axis]
    return (f"{axis} of v₁ + v₂ − 2v₀, v₀ the source's velocity" if back else f"{axis} of v₁ − v₂") \
        + f", the other two components within ±{spec.window:g} m/s"


def _correlations(action: str, data: Any) -> list[Output]:
    """Correlations: g² against the pairs' separation, the pairs counted, the peak's fit and g²(0). Always in m/s,
    whatever unit the plot shows."""
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events", int(data.events), "", "events in the chosen shots"),
        ("events_masked", int(data.masked), "", "of them, taken out by the mask"),
        ("events_in_range", int(data.inside), "", "of the rest, inside the view range"),
        ("events_with_velocity", int(data.used), "", "of them, with a velocity: those paired")),
        *_box(data.box), *_velocity_source(data.release, data.release_how, data.origin, data.origin_how,
                                           data.release if data.release_how.startswith("detected") else None)]
    result = data.result
    if result is None or not result.ok:
        return found
    spec, edges = result.spec, result.edges
    separation = Column("separation", result.centres, "m/s",
                        _separation(spec) + ("; the shell's mean radius" if spec.geometry == "radial"
                                             else "; bin centre"))
    sides = (Column("separation_low", edges[:-1], "m/s", "the bin's lower edge"),
             Column("separation_high", edges[1:], "m/s", "the bin's upper edge"))
    errors = [Column("g2_error", result.se, "", f"standard error by {result.se_method}"),
              Column("g2_error_counting", result.counting_se, "",
                     "standard error by pair counting alone; too small, since pairs share events")]
    if len(result.jackknife_se) and np.isfinite(result.jackknife_se).any():
        errors.append(Column("g2_error_jackknife", result.jackknife_se, "",
                             "standard error by the jackknife that leaves out one shot at a time"))
    found += [ResultTable("g2", (separation, *sides,
                                 Column("g2", result.g2, "", "share of in-shot pairs over share of between-shot pairs"),
                                 *errors),
                          "One row per bin of separation: g².",
                          PlotHint("separation", ("g2",), "points", {"g2": "g2_error"})),
              ResultTable("pairs", (separation, *sides,
                                    Column("in_shot", result.in_counts, "", "pairs of events of one shot, each pair "
                                                                            "counted in both orders"),
                                    Column("between_shots", result.between_counts, "",
                                           "pairs of events of two different shots, each counted in both orders")),
                          "One row per bin of separation: the pairs counted.",
                          PlotHint("separation", ("in_shot", "between_shots"), "steps", log_y=True))]
    cells: list[Cell] = []
    if math.isfinite(result.g2_zero.value):
        cells += _estimate("g2_zero", result.g2_zero, "", "the fitted peak's top over its baseline: g²(0)",
                           f"standard error from {result.g2_zero_method}")
    near = ("standard deviation of the same number over resamples of whole shots (shot bootstrap)"
            if result.se_method == "shot bootstrap" else
            "standard error by pair counting alone; too small, since pairs share events")
    cells += _estimate("g2_near_zero", result.near_zero, "", "g² pooled over the few bins nearest 0, without a fit",
                       near)
    if result.baseline_mode == "free":
        cells += _estimate("baseline", result.baseline, "", "the fitted level far from the peak", G2_FIT_SE)
    cells += [("in_shot_pairs", int(result.in_pairs), "", "all pairs within shots, in both orders, at any separation"),
              ("between_shot_pairs", int(result.between_pairs), "", "all pairs between shots, likewise"),
              ("shots_paired", len(result.shots_used), "", "shots whose pairs were counted"),
              ("complete", bool(result.complete), "", "whether every chosen shot was counted (else the time budget "
                                                      "ran out)")]
    found.append(_row("g2_summary", "g² at zero separation and the pairs behind the curve.", cells))
    fit = result.fit
    if fit is not None and fit.ok:
        found.append(_row("g2_fit", "The fit of a Gaussian peak on a level to g².", [
            *_fit_cells(fit, "m/s", G2_FIT_SE),
            ("peak", math.isfinite(result.g2_zero.value), "", "whether the fit is a peak (else a slope as wide as "
                                                              "the range, which gives no g²(0))")]))
        x = np.linspace(float(edges[0]), float(edges[-1]), CURVE_POINTS)
        found.append(_curve("g2_curve", Column("separation", x, "m/s"),
                            Column("g2", result.curve(x), "", "the fitted model"),
                            "The fitted peak over the g² curve."))
    return found


# Shot trends


def _trends(action: str, data: Any) -> list[Output]:
    """Shot trends: per shot the events, centres, widths and temperatures, each with its moving mean and SD."""
    edges = data.method == EDGES
    lower, upper = ([bounds[end] for bounds in data.box] for end in (0, 1))
    found: list[Output] = [_events(
        "The shots and events used.", len(data.shots), data.total_shots,
        ("events_in_range", int(data.counts.sum()), "", "events inside the view range"),
        ("low_shots", int(data.low.count), "", "shots flagged as low in counts"),
        *((f"{name}_failures", int(failed), "", f"shots without a centre and width along {name.upper()}")
          for (name, _), failed in zip(AXES, data.failures))),
        *_view_range(lower, upper, "The box over T, X and Y whose events were used.")]
    if not len(data.shots):
        return found
    shot = Column("shot", data.shots, "", "shot number")

    def moving(series: Any, unit: str) -> tuple[Column, Column]:
        return (Column("moving_mean", series.mean, unit, f"mean over the last {data.window} shots, this one included"),
                Column("moving_sd", series.sd, unit, f"standard deviation over the last {data.window} shots (the "
                                                     "scatter of shots, not an error of the mean)"))

    found.append(ResultTable("counts", (
        shot, Column("time", data.times, "s", f"{EPOCH}; NaN: none"),
        Column("time_from_txy", data.fallback, "", FROM_TXY),
        Column("counts", data.counts, "", "events of the shot inside the view range"),
        *moving(data.counts_series, ""), Column("low", data.low.low, "", "flagged as low in counts")),
        "One row per shot: its events.", PlotHint("shot", ("counts", "moving_mean"))))
    width = f"full width at {data.fraction:g} of the highest bin" if edges else "σ of the Gaussian fitted"
    centre = (f"midpoint of the outermost crossings of {data.fraction:g} of the highest bin" if edges
              else "centre of the Gaussian fitted")
    error = f"{POISSON_SE} of the shot"
    quantities: list[tuple[str, str, str, str, Sequence[Any]]] = [
        ("centre", "", centre, error, data.centres),
        ("width", "", width, error, data.widths),
        ("temperature_from", "K", TEMPERATURE + (", σ being that of a Gaussian of the same width" if edges else ""),
         f"σ's {error}, propagated to first order; the constants taken as exact", data.temperatures)]
    for quantity, own_unit, meaning, error_meaning, group in quantities:
        for (axis, axis_unit), series in zip(AXES, group):
            if not np.isfinite(series.values).any():
                continue
            unit = own_unit or axis_unit
            # (The threshold method has no errors.)
            errors = [Column("value_error", series.se, unit, error_meaning)] if np.isfinite(series.se).any() else []
            name = f"{quantity}_{axis}"
            found.append(ResultTable(name, (shot, Column("value", series.values, unit, meaning), *errors,
                                            *moving(series, unit)),
                                     f"One row per shot: {name.replace('_', ' ')} (NaN: no estimate for the shot).",
                                     PlotHint("shot", ("value", "moving_mean"),
                                              errors={"value": "value_error"} if errors else None)))
    return found


OUTPUTS: Mapping[str, Outputs] = {
    # Basic plots v1
    "helab.counts_per_shot": _shot_counts,
    "helab.txy_histograms": _histograms,
    "helab.scatter_3d": _scatter,
    "helab.transfer_fractions": _transfer_fractions,
    # Basic plots v2
    "helab.v2.counts_per_shot": _shot_counts_v2,
    "helab.v2.txy_histograms": _histograms,
    "helab.v2.plane_histograms": _plane_histograms,
    "helab.v2.plane_projections": _plane_projections,
    "helab.v2.scatter_3d": _scatter,
    "helab.v2.transfer_fractions": _transfer_fractions_v2,
    # The DLD port
    "helab.dld.counts_per_shot": _shot_counts,
    "helab.dld.txy_histograms": _histograms_dld,
    "helab.dld.scatter_3d": _scatter,
    "helab.dld.transfer_fractions": _transfer_fractions,
    "helab.correlations": _correlations,
    "helab.density_images": _density_images,
    "helab.mean_position_vs_t": _mean_position,
    "helab.release_time": _release_time,
    "helab.shot_times": _shot_times,
    "helab.shot_trends": _trends,
    "helab.t_spectrum": _t_spectrum,
    "helab.velocity_distributions": _velocity,
}
"""Each bundled analysis's outputs, by its analysis ID: a function of the action that ran and the data its
``compute`` returned."""

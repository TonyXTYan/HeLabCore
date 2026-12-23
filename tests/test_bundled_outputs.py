"""The bundled analyses' outputs (``helab.analysis.bundled_outputs``): every analysis and action has them, in SI
units, with the numbers its ``compute`` found, and never a single event. The runs are on synthetic clouds made
here, in memory."""
from __future__ import annotations

import inspect
import math
import re
from types import ModuleType
from typing import Any, Iterator

import numpy as np
import numpy.typing as npt
import pytest

from helab.analysis.bundled_outputs import OUTPUTS
from helab.analysis.dataset_view import DatasetView, build_view
from helab.analysis.outputs import Column, Output, ResultGrid, ResultTable, checked, digest, figure_of
from helab.analysis.parameters import effective
from helab.analysis.physics import DEFAULTS
from helab.analysis.results import AnalysisContext
from helab.analysis.shot_axis import SHOT_TIME
from helab.analysis.trends import EDGES, METHODS
from helab.scripts import dld, standard, standard_v2
from helab.scripts.base import DatasetAnalysis
from helab.utils.folder_cache import Dataset

Array = npt.NDArray[np.float64]
Outcome = tuple[Any, dict[str, Output]]

NS = 1_000_000_000
START = 1_762_300_000.0  # s since the epoch
# A cloud unlike in every direction, so that axes swapped anywhere show.
T0, X0, Y0 = 0.4200, 0.0040, -0.0060
SIGMA_T, SIGMA_X, SIGMA_Y = 0.0006, 0.0030, 0.0010
SPACING = 0.015  # s, between the orders
FALLBACK, UNTIMED = 2, 3  # shot 2 has only its TXY file's time, shot 3 none

SI_UNITS = {"s", "m", "m/s", "Hz", "K", "J", "rad", "1/s", "1/s^2", "1/m", "1/m^2", "1/m^3", "1/(m·s)"}
# The columns that may have no unit: numbers of things, shares, flags and texts.
PURE_NUMBERS = re.compile(
    r"shots?_.*|.*shots?|shot|.*events.*|counts.*|newest_shot.*|.*_outside|.*_failures|smoothed|background|"
    r"order|jumped|detected|fraction_.*|condensate_fraction|model|axis|chi2|degrees_of_freedom|reduced_chi2|"
    r"(.*_)?amplitude|offset|radius_over_sigma|fugacity|atoms|condensed_atoms|saturated_thermal_atoms|t_over_tc.*|"
    r"mu_over_kt|efficiency_from_thermal|implied_efficiency|plane|orientation|spots.*|bins.*|p_.*|excess|height|"
    r"unsure|release_from|origin_from|origin_background|g2.*|baseline|peak|in_shot|between_shots|.*_pairs|complete|"
    r"low|minimum_counts|time_from_txy|gap_from_txy")
MOVING = ("moving_mean", "moving_sd")  # (Of the counts: no unit.)


# Runs


def cloud(seed: int, count: int = 600, share: float = 0.0) -> Array:
    """One shot: ``count`` events of the cloud, and ``share`` as many in order +1."""
    rng = np.random.default_rng(seed)
    parts = [np.column_stack((rng.normal(T0 + order * SPACING, SIGMA_T, number), rng.normal(X0, SIGMA_X, number),
                              rng.normal(Y0, SIGMA_Y, number)))
             for order, number in ((0, count), (1, round(count * share)))]
    events = np.concatenate(parts)
    events.setflags(write=False)
    return events


def view_of(shots: dict[int, Array]) -> DatasetView:
    fingerprint = [[shot, 100 + shot, int((START + 10 * shot + 600) * NS)] for shot in shots if shot != UNTIMED]
    raw = [[shot, int((START + 10 * shot) * NS)] for shot in shots if shot not in (FALLBACK, UNTIMED)]
    return build_view(Dataset("/data/root/run", "sig-1", shots, {
        "fingerprint": fingerprint, "raw_times": raw, "source": "files", "loaded_at": START}, 0))


def view(count: int = 8, share: float = 0.0) -> DatasetView:
    return view_of({shot: cloud(shot, share=share) for shot in range(1, count + 1)})


def analyses() -> Iterator[DatasetAnalysis]:
    """Every bundled analysis (the classes of each package's ``MODULES``)."""
    modules: tuple[ModuleType, ...] = (*standard_v2.MODULES, *standard.MODULES, *dld.MODULES)
    for module in modules:
        for _, found in inspect.getmembers(module, inspect.isclass):
            if issubclass(found, DatasetAnalysis) and found.__module__ == module.__name__:
                yield found()


SCRIPTS = {script.get_metadata().analysis_id: script for script in analyses()}
ACTIONS = [(key, action) for key, script in SCRIPTS.items() for action in script.get_actions()]
FEW = {"n_boot": 10}
# Every optional part turned on.
FULL: dict[str, dict[str, Any]] = {
    "helab.txy_histograms": {"highlight_newest": True},
    "helab.scatter_3d": {"highlight_newest": True, "display_cap": 1_000},
    "helab.transfer_fractions": {"highlight_newest": True},
    "helab.v2.counts_per_shot": {"x_axis": SHOT_TIME},
    "helab.v2.txy_histograms": {"highlight_newest": True, "bins": 30},
    "helab.v2.plane_histograms": {"quantity": "rate per shot", "blur_gaussian": True, "draw": "dots"},
    "helab.v2.plane_projections": {"plane4_on": True, "plane4_thickness": 0.005, "display_cap": 1_000},
    "helab.v2.scatter_3d": {"highlight_newest": True, "display_cap": 1_000},
    "helab.v2.transfer_fractions": {"x_axis": SHOT_TIME, "highlight_newest": True},
    "helab.dld.counts_per_shot": {"highlight_newest": True},
    "helab.dld.txy_histograms": {"highlight_newest": True, "units": "rate per shot", "smooth": True, "fit_t": True,
                                 "fit_x": True, "fit_y": True, "fit_x_model": "Bimodal TF² + Gaussian",
                                 "bec_properties": True},
    "helab.dld.scatter_3d": {"highlight_newest": True, "display_cap": 1_000},
    "helab.dld.transfer_fractions": {"highlight_newest": True},
    "helab.correlations": {**FEW, "corr_type": "radial", "corr_range": 0.02, "corr_bins": 20, "budget": 0.0},
    "helab.density_images": {"quantity": "rate per shot", "blur": 1.0, "highlight_newest": True},
    "helab.mean_position_vs_t": {"spectrum": True, "min_events": 2},
    "helab.release_time": FEW,
    "helab.shot_times": {"highlight_newest": True},
    "helab.shot_trends": {"show_temperatures": True, "method": "Gaussian fit"},
    "helab.t_spectrum": {"spectrum_scale": "power", "padding": 2},
    "helab.velocity_distributions": {"fit": True, "density": "v_x–v_y", "highlight_newest": True},
}
QUICK: dict[str, dict[str, Any]] = {  # (The defaults, less the time their bootstraps take.)
    "helab.correlations": {**FEW, "budget": 0.0}, "helab.release_time": FEW}


def run(key: str, data: DatasetView, values: dict[str, Any] | None = None, action: str = "Plot") -> Outcome:
    """What ``compute`` returned and its outputs by name."""
    script = SCRIPTS[key]
    parameters = script.parameters(action)
    known = {spec.name for spec in parameters}
    given = {**QUICK.get(key, {}), **(values or {})}
    assert action != "Plot" or set(given) <= known, set(given) - known
    context = AnalysisContext("a1", action, data, effective(parameters, {
        name: value for name, value in given.items() if name in known}), script.get_metadata().identity())
    found = script.compute(action, context)
    return found, {item.name: item for item in checked(OUTPUTS[key](action, found))}


def table(outputs: dict[str, Output], name: str) -> ResultTable:
    item = outputs[name]
    assert isinstance(item, ResultTable)
    return item


def grid(outputs: dict[str, Output], name: str) -> ResultGrid:
    item = outputs[name]
    assert isinstance(item, ResultGrid)
    return item


def one(outputs: dict[str, Output], name: str, column: str) -> Any:
    """The value of a one-row table's column."""
    found = table(outputs, name)
    assert found.rows == 1
    return found.column(column).values[0]


def columns(item: Output) -> tuple[Column, ...]:
    if isinstance(item, ResultGrid):
        return item.x, item.y, item.z
    assert isinstance(item, ResultTable)
    return item.columns


def peak(item: ResultGrid) -> tuple[float, float]:
    """The mean x and y of a grid, weighted by its values."""
    z = np.nan_to_num(item.z.values)
    return (float((z.sum(axis=0) * item.x.values).sum() / z.sum()),
            float((z.sum(axis=1) * item.y.values).sum() / z.sum()))


# Every analysis


def test_every_bundled_analysis_has_outputs() -> None:
    assert set(OUTPUTS) == set(SCRIPTS)


@pytest.mark.parametrize("full", [False, True], ids=["default", "full"])
@pytest.mark.parametrize("key, action", ACTIONS)
def test_outputs_are_valid_name_their_units_and_repeat(key: str, action: str, full: bool) -> None:
    data = view(share=0.4)
    values = FULL.get(key, {}) if full else {}
    _, found = run(key, data, values, action)
    assert one(found, "events", "shots_used") == one(found, "events", "shots_loaded") == 8
    assert len(found) > 1
    for item in found.values():
        assert item.meaning
        for column in columns(item):
            if item.name == "counts" and column.name in MOVING:
                continue
            assert column.unit in SI_UNITS or not column.unit and PURE_NUMBERS.fullmatch(
                column.name.removesuffix("_error")), \
                f"{item.name}: {column.name} has the unit {column.unit!r}"
        assert isinstance(item, (ResultTable, ResultGrid))
        figure_of(item)  # (It can be drawn.)
        if not isinstance(item, ResultTable):
            continue
        assert item.rows > 0
        names = [column.name for column in item.columns]
        assert "shot" not in names or names[0] == "shot"
        for column in item.columns:
            if column.name.endswith("_error"):
                assert column.meaning
                assert item.column(column.name.removesuffix("_error")).unit == column.unit
    _, again = run(key, view(share=0.4), values, action)
    assert digest(tuple(again.values())) == digest(tuple(found.values()))


SPARSE: dict[str, dict[int, Array]] = {
    "no shots": {}, "a shot without events": {1: np.empty((0, 3))}, "one shot": {1: cloud(1)},
    "one event": {1: cloud(1)[:1]}, "equal events": {1: np.repeat(cloud(1)[:1], 60, axis=0)},
    "two events": {1: cloud(1)[:1], 2: cloud(2)[:1]}, "one untimed shot": {UNTIMED: cloud(1, 30)}}


@pytest.mark.parametrize("full", [False, True], ids=["default", "full"])
@pytest.mark.parametrize("shots", list(SPARSE))
def test_little_or_no_data_gives_what_there_is(shots: str, full: bool) -> None:
    data = view_of(SPARSE[shots])
    for key, action in ACTIONS:
        _, found = run(key, data, FULL.get(key, {}) if full else {}, action)
        assert one(found, "events", "shots_loaded") == len(SPARSE[shots])
        digest(tuple(found.values()))
        if not data.event_count:
            # (Nothing but the shots, their counts and what the settings say.)
            assert not any(isinstance(item, ResultGrid) for item in found.values()), key
            assert not {name for name in found if name.startswith(("histogram", "fit", "g2", "release"))}, key


@pytest.mark.parametrize("key", [key for key in SCRIPTS if "scatter_3d" in key])
def test_a_scatter_gives_counts_and_no_events(key: str) -> None:
    data, found = run(key, view(), {"display_cap": 1_000, "highlight_newest": True})
    assert all(isinstance(item, ResultTable) and item.rows == 1 for item in found.values())
    assert one(found, "events", "events") == 8 * 600
    assert one(found, "events", "events_in_range") == data.crop.kept
    assert one(found, "events", "events_drawn") == len(data.points) + len(data.newest) == 1_000
    assert one(found, "events", "newest_shot") == 8
    assert one(found, "view_range", "t_low") == data.crop.lower[0]
    assert one(found, "view_range", "y_high") == data.crop.upper[2]


@pytest.mark.parametrize("key, action", ACTIONS)
def test_no_output_lists_events(key: str, action: str) -> None:
    """No column holds the coordinates of more than a few events (a box's ends are events')."""
    data = view()
    _, found = run(key, data, FULL.get(key, {}), action)
    for item in found.values():
        for column in columns(item):
            if column.values.dtype.kind == "f" and column.unit in ("s", "m"):
                for axis in range(3):
                    assert np.isin(column.values, data.events()[:, axis]).sum() <= 2, (item.name, column.name)


# Counts and times


@pytest.mark.parametrize("key", ["helab.counts_per_shot", "helab.dld.counts_per_shot", "helab.v2.counts_per_shot"])
def test_counts_per_shot(key: str) -> None:
    counts = {1: 50, 2: 70, 5: 20}
    _, found = run(key, view_of({shot: cloud(shot, count) for shot, count in counts.items()}))
    rows = table(found, "counts")
    assert dict(zip(rows.column("shot").values.tolist(), rows.column("counts").values.tolist())) == counts
    assert one(found, "events", "events") == 140


def test_shot_times_are_the_raw_files_and_say_when_not() -> None:
    for key in ("helab.v2.counts_per_shot", "helab.shot_times"):
        _, found = run(key, view(4), {"x_axis": SHOT_TIME} if "v2" in key else {})
        rows = table(found, "counts")
        # By time: the shot without one is left out, and the TXY file's time (10 minutes on) is marked.
        assert one(found, "events", "shots_without_time") == 1
        times = dict(zip(rows.column("shot").values.tolist(), rows.column("time").values.tolist()))
        assert times == pytest.approx({1: START + 10, 2: START + 620, 4: START + 40})
        marked = rows.column("shot").values[rows.column("time_from_txy").values]
        assert marked.tolist() == [FALLBACK]
    gaps = table(found, "gaps")
    assert np.isnan(gaps.column("gap").values[0]) and gaps.column("gap").values[1:].tolist() == [610, -580]
    assert gaps.column("gap_from_txy").values.tolist() == [False, True, True]


# Histograms and fits


@pytest.mark.parametrize("key", ["helab.txy_histograms", "helab.v2.txy_histograms", "helab.dld.txy_histograms"])
def test_histograms_hold_every_event_at_its_place(key: str) -> None:
    data, found = run(key, view(), {"range_mode": "auto-crop", "highlight_newest": True})
    for index, (axis, centre, sigma) in enumerate((("t", T0, SIGMA_T), ("x", X0, SIGMA_X), ("y", Y0, SIGMA_Y))):
        rows = table(found, f"histogram_{axis}")
        counts, middles = rows.column("counts").values, rows.column(axis).values
        assert np.array_equal(counts, data.items[index].counts)
        assert counts.sum() + one(found, "events", f"{axis}_outside") == 8 * 600
        assert np.average(middles, weights=counts) == pytest.approx(centre, abs=5 * sigma / math.sqrt(4800))
        edges = data.items[index].edges
        assert middles - rows.column("bin_width").values / 2 == pytest.approx(edges[:-1])
        assert 0 < rows.column("newest_shot_counts").values.sum() <= 600


def test_the_dld_histograms_fits_and_rates_are_in_si_units() -> None:
    values = {"fit_t": True, "fit_x": True, "fit_y": True, "units": "rate per shot", "smooth": True}
    data, found = run("helab.dld.txy_histograms", view(), values)
    for index, (axis, centre, sigma) in enumerate((("t", T0, SIGMA_T), ("x", X0, SIGMA_X), ("y", Y0, SIGMA_Y))):
        rows = table(found, f"histogram_{axis}")
        # A rate per shot, summed over the bins, is the events in range per shot.
        assert (rows.column("rate").values * rows.column("bin_width").values).sum() == pytest.approx(
            rows.column("counts").values.sum() / 8)
        assert rows.column("smoothed").values.sum() == pytest.approx(rows.column("counts").values.sum())
        name = f"fit_{axis}"
        for column, expected in (("centre", centre), ("sigma", sigma)):
            error = one(found, name, f"{column}_error")
            assert 0 < error < sigma and one(found, name, column) == pytest.approx(expected, abs=5 * error)
        fit = data.fits[index]
        assert one(found, name, "temperature") == fit.temperature.value
        assert one(found, name, "temperature_error") == fit.temperature.se
        assert "Poisson" in table(found, name).column("sigma_error").meaning
        curve = table(found, f"fit_curve_{axis}")
        assert np.array_equal(curve.column("counts").values, fit.y)
    # T = m σ_v² / k_B, with σ_v = g σ along T.
    assert one(found, "fit_t", "temperature") == pytest.approx(
        DEFAULTS.mass * (DEFAULTS.g * one(found, "fit_t", "sigma")) ** 2 / DEFAULTS.k_B)


def _choices(key: str, name: str) -> tuple[str, ...]:
    spec = next(spec for spec in SCRIPTS[key].parameters("Plot") if spec.name == name)
    return tuple(str(choice) for choice in spec.choices)


def test_an_error_on_smoothed_bins_says_so() -> None:
    other = next(choice for choice in _choices("helab.dld.txy_histograms", "fit_data") if "unsmoothed" not in choice)
    _, found = run("helab.dld.txy_histograms", view(), {"fit_x": True, "smooth": True, "fit_data": other})
    assert "smoothing" in table(found, "fit_x").column("sigma_error").meaning


def test_the_condensates_properties() -> None:
    data, found = run("helab.dld.txy_histograms", view(), FULL["helab.dld.txy_histograms"])
    properties = data.bec.properties
    assert one(found, "condensate", "atoms") == properties.atoms.value
    assert one(found, "condensate", "tc") == properties.tc.value
    assert one(found, "condensate", "tc_error") == properties.tc.se
    # N = events / shots / detector efficiency (99 % of them are in range).
    assert one(found, "condensate", "atoms") == pytest.approx(600 / DEFAULTS.detector_qe, rel=0.05)


def test_a_failed_fit_is_left_out() -> None:
    _, found = run("helab.dld.txy_histograms", view_of({1: cloud(1)[:3]}), {"fit_x": True, "bec_properties": True})
    assert "histogram_x" in found and "fit_x" not in found and "condensate" not in found


# Images


def test_plane_histograms_have_x_and_y_the_right_way_round() -> None:
    data, found = run("helab.v2.plane_histograms", view(), {"quantity": "rate per shot", "blur_gaussian": True})
    places = {"xy": (X0, Y0), "xt": (X0, T0), "yt": (Y0, T0)}
    for index, (plane, (across, up)) in enumerate(places.items()):
        counts, image = grid(found, f"counts_{plane}"), grid(found, f"image_{plane}")
        item = data.items[index].histogram
        assert counts.z.values.sum() == item.inside == table(found, "planes").column("events_in_image").values[index]
        assert np.array_equal(counts.z.values, item.counts.T)
        assert (counts.x.name, counts.y.name) == tuple(plane)
        assert peak(counts) == pytest.approx((across, up), abs=3e-4)
        # A rate per shot and bin area, summed over the area (the blur keeps the total).
        area = np.diff(image.x.values[:2])[0] * np.diff(image.y.values[:2])[0]
        assert image.z.values.sum() * area == pytest.approx(item.inside / 8, rel=1e-6)
    assert grid(found, "image_xy").z.unit == "1/m^2" and grid(found, "image_xt").z.unit == "1/(m·s)"
    _, plain = run("helab.v2.plane_histograms", view(), {"show_xt": False, "show_yt": False, "draw": "dots"})
    assert set(plain) == {"events", "planes", "counts_xy"}
    assert table(plain, "planes").column("events_drawn").values.tolist() == [data.items[0].histogram.inside]


def test_plane_histograms_with_no_plane_on() -> None:
    _, found = run("helab.v2.plane_histograms", view(), {"show_xy": False, "show_xt": False, "show_yt": False})
    assert set(found) == {"events"}


@pytest.mark.parametrize("projection, places", [("XY", (X0, Y0)), ("XT", (X0, T0)), ("YT", (Y0, T0))])
def test_density_images_have_x_and_y_the_right_way_round(projection: str, places: tuple[float, float]) -> None:
    data, found = run("helab.density_images", view(), {"projection": projection, "highlight_newest": True})
    image = grid(found, f"density_{projection.lower()}")
    at = dict(zip(projection.lower(), places))
    assert {image.x.name, image.y.name} == set(at)
    assert image.z.values.sum() == data.box.kept == one(found, "events", "events_in_range")
    assert peak(image) == pytest.approx((at[image.x.name], at[image.y.name]), abs=3e-4)
    assert grid(found, "newest_shot").z.values.sum() == pytest.approx(data.newest_events)
    _, rate = run("helab.density_images", view(), {"projection": projection, "quantity": "rate per shot"})
    other = grid(rate, f"density_{projection.lower()}")
    area = np.diff(other.x.values[:2])[0] * np.diff(other.y.values[:2])[0]
    assert other.z.values.sum() * area == pytest.approx(data.box.kept / 8)


def test_hot_spots_are_where_they_were_put() -> None:
    rng = np.random.default_rng(4)
    flat = np.column_stack((rng.uniform(0.4, 0.5, 40_000), rng.uniform(-0.02, 0.02, (40_000, 2))))
    spot = np.column_stack((rng.uniform(0.4, 0.5, 400), np.full(400, 0.0111), np.full(400, -0.0052)))
    data, found = run("helab.density_images", view_of({1: np.concatenate((flat, spot))}), action="Find hot spots")
    spots = table(found, "spots")
    assert spots.rows == one(found, "search", "spots") == len(data.search.spots) == 1
    assert spots.column("x").values[0] == pytest.approx(0.0111, abs=5e-4)
    assert spots.column("y").values[0] == pytest.approx(-0.0052, abs=5e-4)
    assert spots.column("excess").values[0] == pytest.approx(400, rel=0.1)
    image = grid(found, "density_xy")
    row, column = np.unravel_index(np.argmax(image.z.values), image.z.values.shape)
    assert (image.x.values[column], image.y.values[row]) == pytest.approx((0.0111, -0.0052), abs=5e-4)
    assert grid(found, "background").z.values.shape == image.z.values.shape


# Velocities


G, T_F = DEFAULTS.g, DEFAULTS.fall_time


def test_plane_projections_are_in_metres_per_second() -> None:
    values = {"plane1_preset": "XY", "plane2_preset": "XT", "plane3_on": False, "plane2_thickness": 0.002,
              "plane1_centre_x": 0.001}
    data, found = run("helab.v2.plane_projections", view(), values)
    planes = table(found, "planes")
    assert planes.column("plane").values.tolist() == ["Plane 1", "Plane 2"]
    assert planes.column("orientation").values.tolist() == ["XY", "XT"]
    assert planes.column("tilt").values.tolist() == pytest.approx([0, math.pi / 2])
    assert planes.column("centre_v_x").values.tolist() == [0.001, 0]
    assert planes.column("events_in_slice").values.tolist() == [image.kept for image in data.images]
    assert planes.column("events_in_slice").values[1] < planes.column("events_in_slice").values[0] == data.valid
    first = grid(found, "counts_plane_1")
    assert (first.x.name, first.y.name, first.x.unit) == ("v_x", "v_y", "m/s")
    assert np.array_equal(first.z.values, data.images[0].counts.T)
    # The trap's origin is detected from the cloud itself, so the velocities are centred on 0; the image's axis
    # starts at the plane's centre. The spreads are σ / fall time.
    assert peak(first) == pytest.approx((-0.001, 0), abs=4e-4)
    spread = [math.sqrt(np.average((axis.values - middle) ** 2, weights=first.z.values.sum(axis=along)))
              for axis, middle, along in ((first.x, -0.001, 0), (first.y, 0.0, 1))]
    assert spread == pytest.approx([SIGMA_X / T_F, SIGMA_Y / T_F], rel=0.08)


@pytest.mark.parametrize("unit", ["mm/s", "m/s"])
def test_velocities_are_in_metres_per_second_whatever_the_plot_shows(unit: str) -> None:
    data, found = run("helab.velocity_distributions", view(), {"velocity_unit": unit, "fit": True,
                                                               "density": "v_x–v_z"})
    for index, (axis, sigma) in enumerate((("v_z", G * SIGMA_T), ("v_x", SIGMA_X / T_F), ("v_y", SIGMA_Y / T_F))):
        rows = table(found, f"histogram_{axis}")
        assert np.array_equal(rows.column("counts").values, data.axes[index].counts)
        error = one(found, f"fit_{axis}", "sigma_error")
        assert one(found, f"fit_{axis}", "sigma") == pytest.approx(sigma, abs=5 * error)
        assert one(found, f"fit_{axis}", "temperature") == data.axes[index].temperature.value
    density = grid(found, "density")
    assert (density.x.name, density.y.name) == ("v_x", "v_z")
    assert np.array_equal(density.z.values, data.density.image.T)
    assert np.ptp(density.x.values) / np.ptp(density.y.values) == pytest.approx(
        np.ptp(data.density.edges_h) / np.ptp(data.density.edges_v), rel=0.1)
    source = table(found, "velocity_source")
    assert one(found, "velocity_source", "release_time") == pytest.approx(T0 - T_F, abs=1e-4)
    assert one(found, "velocity_source", "origin_x") == pytest.approx(X0, abs=3e-4)
    assert one(found, "velocity_source", "origin_y") == pytest.approx(Y0, abs=1e-4)
    assert "within the run" in source.column("release_time_error").meaning
    assert source.column("origin_from").values.tolist() == [data.origin_how]


def test_release_time_and_its_errors() -> None:
    data, found = run("helab.release_time", view())
    release = data.release
    assert one(found, "release", "release_time") == release.value.value == pytest.approx(T0 - T_F, abs=1e-4)
    assert one(found, "release", "release_time_error") == release.value.se > 0
    assert "bootstrap" in table(found, "release").column("release_time_error").meaning
    assert "bootstrap" in table(found, "release").column("origin_x_error").meaning
    assert one(found, "release", "release_time_error_within_run") == release.within_run_se
    assert one(found, "release", "arrival_time") == pytest.approx(T0, abs=1e-4)
    assert one(found, "release", "origin_y") == pytest.approx(Y0, abs=2e-4)
    assert table(found, "histogram_t").column("counts").values.sum() == 8 * 600
    assert {"arrival_fit", "arrival", "arrival_curve", "arrival_x", "arrival_y", "peaks"} <= set(found)
    _, single = run("helab.release_time", view(1))
    assert "Poisson" in table(single, "release").column("release_time_error").meaning
    # No cloud to find: the histogram without a release.
    _, none = run("helab.release_time", view_of({1: cloud(1, 20)}))
    assert set(none) == {"events", "histogram_t"}


# g²


def halo(seed: int, pairs: int = 60) -> Array:
    """A shot of events that come in close pairs (bunched), in the cloud's place."""
    rng = np.random.default_rng(seed)
    first = np.column_stack((rng.normal(T0, SIGMA_T, pairs), rng.normal(X0, SIGMA_X, pairs),
                             rng.normal(Y0, SIGMA_Y, pairs)))
    near = rng.normal(0, 1, (pairs, 3)) * np.array([2e-5, 1e-4, 1e-4])
    return np.concatenate((first, first + near))


def test_g2_and_its_errors() -> None:
    shots = view_of({shot: halo(shot) for shot in range(1, 13)})
    data, found = run("helab.correlations", shots, {"corr_window": 0.002, "keep_percent": 100.0})
    result = data.result
    curve = table(found, "g2")
    assert np.array_equal(curve.column("g2").values, result.g2)
    assert np.array_equal(curve.column("g2_error").values, result.se, equal_nan=True)
    assert "bootstrap" in curve.column("g2_error").meaning
    assert curve.column("separation").values[[0, -1]] == pytest.approx([-0.00295, 0.00295])  # m/s
    pairs = table(found, "pairs")
    assert np.array_equal(pairs.column("in_shot").values, result.in_counts)
    assert one(found, "g2_summary", "in_shot_pairs") == 12 * 120 * 119
    assert one(found, "g2_summary", "between_shot_pairs") == 12 * 11 * 120 ** 2
    # Bunched pairs: a peak at 0.
    assert curve.column("g2").values[30] > 2 and one(found, "g2_summary", "g2_near_zero") > 2
    assert one(found, "g2_fit", "peak") and one(found, "g2_summary", "g2_zero") == result.g2_zero.value
    assert abs(one(found, "g2_fit", "centre")) < 3e-4 and one(found, "g2_fit", "sigma") < 1e-3
    assert "too small" in table(found, "g2_fit").column("sigma_error").meaning
    _, off = run("helab.correlations", shots, {"corr_window": 0.002, "n_boot": 0, "baseline": "fixed at 1",
                                               "corr_mode": "back-to-back"})
    assert "jackknife" in table(off, "g2").column("g2_error").meaning
    assert "baseline" not in [column.name for column in table(off, "g2_summary").columns]


# Per shot, and against T


@pytest.mark.parametrize("method", METHODS)
def test_shot_trends(method: str) -> None:
    data, found = run("helab.shot_trends", view(), {"method": method, "show_temperatures": True})
    counts = table(found, "counts")
    assert counts.column("shot").values.tolist() == list(range(1, 9))
    assert counts.column("counts").values.sum() == one(found, "events", "events_in_range") == data.counts.sum()
    for index, (axis, centre, sigma) in enumerate((("t", T0, SIGMA_T), ("x", X0, SIGMA_X), ("y", Y0, SIGMA_Y))):
        rows, widths = table(found, f"centre_{axis}"), table(found, f"width_{axis}")
        assert rows.column("value").values == pytest.approx(centre, abs=sigma)
        full_width = 2 * math.sqrt(2 * math.log(2)) if method == EDGES else 1.0
        assert widths.column("value").values.mean() == pytest.approx(full_width * sigma, rel=0.25)
        assert widths.column("value").unit == ("s" if axis == "t" else "m")
        names = [column.name for column in rows.columns]
        assert ("value_error" in names) == (method != EDGES)  # (The threshold method has none.)
        warm = table(found, f"temperature_from_{axis}").column("value")
        assert warm.unit == "K" and np.array_equal(warm.values, data.temperatures[index].values)


@pytest.mark.parametrize("key", [key for key in SCRIPTS if key.endswith("transfer_fractions")])
def test_transfer_fractions(key: str) -> None:
    data, found = run(key, view(share=0.5), {"orders_each_side": 1})
    rows = table(found, "fractions")
    assert rows.column("shot").values.tolist() == list(range(1, 9))
    assert rows.column("counts_0").values.tolist() == data.counts[:, 1].tolist()
    assert rows.column("fraction_+1").values == pytest.approx(1 / 3, abs=0.02)
    assert rows.column("fraction_-1").values == pytest.approx(0, abs=0.02)
    assert np.array_equal(rows.column("fraction_0").values, data.fractions[:, 1])
    assert one(found, "orders_found", "centre") == pytest.approx(T0, abs=1e-4)
    assert one(found, "orders_found", "spacing") == pytest.approx(SPACING, abs=1e-4)
    orders = table(found, "orders")
    assert orders.column("counts").values.tolist() == data.counts.sum(axis=0).tolist()
    assert orders.column("t").values == pytest.approx([T0 - SPACING, T0, T0 + SPACING], abs=3e-4)
    assert table(found, "histogram_t").column("counts").values.sum() == 8 * 900


def test_transfer_fractions_by_time_follow_the_shots_order() -> None:
    data, found = run("helab.v2.transfer_fractions", view(5, 0.5), {"x_axis": SHOT_TIME, "orders_each_side": 1})
    rows = table(found, "fractions")
    # Shot 2's TXY time is after the others', shot 3 has none.
    assert rows.column("shot").values.tolist() == [1, 4, 5, 2]
    assert rows.column("counts_+1").values.tolist() == data.counts[[0, 3, 4, 1], 2].tolist()
    assert one(found, "events", "shots_without_time") == 1


def test_the_mean_position_is_in_metres() -> None:
    rng = np.random.default_rng(6)
    count = 40_000
    times = rng.uniform(0.4, 0.5, count)
    swing = 1e-3 * np.sin(2 * np.pi * 200 * times)  # 1 mm at 200 Hz, in X only
    events = np.column_stack((times, X0 + swing + rng.normal(0, 1e-4, count), rng.normal(Y0, 5e-4, count)))
    data, found = run("helab.mean_position_vs_t", view_of({1: events}), {"spectrum": True, "t_bin": 5e-4})
    rows, widths = table(found, "mean_position"), table(found, "position_sd")
    assert rows.column("counts").values.sum() == data.events
    assert rows.column("mean_y").values == pytest.approx(Y0, abs=2e-4)
    assert np.ptp(rows.column("mean_x").values) == pytest.approx(2e-3, rel=0.1)
    sd, n = widths.column("sd_y").values, widths.column("counts").values
    assert sd == pytest.approx(5e-4, rel=0.3)
    assert rows.column("mean_y_error").values == pytest.approx(sd / np.sqrt(n))
    peaks = table(found, "spectrum_x_peaks")
    assert peaks.column("frequency").values[0] == pytest.approx(200, abs=2)
    assert peaks.column("amplitude").values[0] == pytest.approx(1e-3, rel=0.1)
    # A bin with too few events keeps its row, without a mean.
    _, sparse = run("helab.mean_position_vs_t", view(), {"t_bin": 2e-4, "min_events": 50})
    means = table(sparse, "mean_position")
    few = means.column("counts").values < 50
    assert few.any() and np.array_equal(np.isnan(means.column("mean_x").values), few)


def test_the_t_spectrum_is_in_events_per_second() -> None:
    rng = np.random.default_rng(8)
    times = rng.uniform(0.4, 0.5, 80_000)
    kept = times[rng.random(len(times)) < (1 + 0.5 * np.sin(2 * np.pi * 1_000 * times)) / 1.5]
    shot = np.column_stack((kept, rng.normal(X0, SIGMA_X, len(kept)), rng.normal(Y0, SIGMA_Y, len(kept))))
    shots, rate = view_of({1: shot, 2: shot}), len(kept) / 0.1
    _, found = run("helab.t_spectrum", shots, {"t_bin": 1e-4})
    profile = table(found, "profile")
    assert profile.column("rate").values.mean() == pytest.approx(rate, rel=0.05)
    peaks = table(found, "spectrum_peaks")
    assert peaks.column("frequency").values[0] == pytest.approx(1_000, abs=5)
    assert peaks.column("amplitude").values[0] == pytest.approx(rate / 2, rel=0.1)
    _, power = run("helab.t_spectrum", shots, {"t_bin": 1e-4, "spectrum_scale": "power"})
    squared = table(power, "spectrum_peaks").column("power")
    assert squared.unit == "1/s^2" and squared.values[0] == pytest.approx((rate / 2) ** 2, rel=0.2)
    _, counts = run("helab.t_spectrum", shots, {"t_bin": 1e-4, "profile_units": "counts"})
    assert "rate" not in [column.name for column in table(counts, "profile").columns]
    assert table(counts, "spectrum_peaks").column("amplitude").values[0] == pytest.approx(rate * 2 * 1e-4 / 2, rel=0.1)

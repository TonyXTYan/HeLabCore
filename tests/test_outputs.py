"""Outputs with units (``helab.analysis.outputs``), strict settings (``parameters.checked``) and read-only opens of
the store and the converted-TXY index: the parts a headless run is made of."""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any, Callable

import numpy as np
import pytest

from helab.analysis.constant_layers import unusable
from helab.analysis.outputs import (Column, OutputError, PlotHint, ResultFigure, ResultGrid, ResultTable, ResultValue,
                                    checked, digest, figures_of, plain_json)
from helab.analysis.parameters import ParameterSpec, SettingError
from helab.analysis.parameters import checked as checked_settings
from helab.convert import provenance
from helab.headless.errors import HeadlessError
from helab.headless.folder import read_folder
from helab.headless.settings import read_run_settings
from helab.scripts.quick import Shot, quickplot
from helab.utils.cache_store import CacheStore, StoreError, StoreReadOnly


def table(values: Any = (1.0, 2.0), **more: Any) -> ResultTable:
    return ResultTable("t", (Column("x", np.arange(len(values))), Column("y", np.array(values), "s")), **more)


@pytest.mark.parametrize("make, words", [
    (lambda: Column("a b", np.arange(3)), "without spaces"),
    (lambda: Column("a", np.array([object()])), "only numbers"),
    (lambda: ResultTable("t", ()), "at least one column"),
    (lambda: ResultTable("t", (Column("a", np.arange(2)), Column("a", np.arange(2)))), "its own name"),
    (lambda: ResultTable("t", (Column("a", np.arange(2)), Column("b", np.arange(3)))), "different lengths"),
    (lambda: ResultTable("t", (Column("a", np.ones((2, 2))),)), "1-D"),
    (lambda: table(plot=PlotHint("x", ("z",))), "lacks (z)"),
    (lambda: ResultGrid("g", Column("x", np.arange(2)), Column("y", np.arange(3)), Column("z", np.ones((2, 3)))), "shape (2, 3)"),
    (lambda: ResultFigure("f", {"data": [{"type": "scattergeo"}]}), "scattergeo"),
    (lambda: ResultFigure("f", {"data": [], "layout": {"images": [{"source": "http://a"}]}}), "no images"),
    (lambda: ResultFigure("f", {"data": [], "frames": []}), "give"),
    (lambda: ResultValue("v", object()), "isn't a plain value"),
    (lambda: ResultValue("v", "a" * 5_000_000), "characters"),
    (lambda: checked([1]), "isn't an output"),
    (lambda: checked([table(), table()]), "share a name"),
])
def test_an_output_that_breaks_its_rules_says_which(make: Callable[[], Any], words: str) -> None:
    with pytest.raises(OutputError) as caught:
        make()
    assert words in str(caught.value)


def test_the_digest_follows_the_numbers_and_nothing_else() -> None:
    one = digest([table((1.0, 0.0, np.nan))])
    assert one == digest([ResultTable("t", (Column("x", np.arange(3, dtype=np.int32)),
                                            Column("y", np.array((1.0, -0.0, np.nan), dtype=">f8"), "s", "said otherwise")), "reworded")])
    assert len({one, digest([table((1.0, 0.0, 1.0))]), digest([table((1.0 + 2e-16 * 2, 0.0, np.nan))]),
                digest([table((1.0, 0.0, np.nan)), ResultValue("v", 1)])}) == 4
    in_ms = ResultTable("t", (Column("x", np.arange(3)), Column("y", np.array((1.0, 0.0, np.nan)), "ms")))
    assert digest([in_ms]) != one


def test_figures_are_drawn_from_tables_and_grids_unless_a_script_gives_its_own() -> None:
    curve = ResultTable("c", (Column("x", np.arange(4)), Column("n", np.arange(4) * 2), Column("e", np.ones(4)),
                              Column("axis", np.array(["T", "T", "X", "X"]))),
                        plot=PlotHint("x", ("n",), "steps", {"n": "e"}, by="axis", log_y=True))
    grid = ResultGrid("g", Column("x", np.arange(2), "m"), Column("y", np.arange(3)), Column("z", np.ones((3, 2))))
    (first, second), too_large = figures_of([curve, grid, table()])
    assert too_large == ()
    assert [(trace["name"], trace["y"], trace["error_y"]["array"]) for trace in first.figure["data"]] == [
        ("T", [0, 2], [1.0, 1.0]), ("X", [4, 6], [1.0, 1.0])]
    assert first.figure["layout"]["yaxis"]["type"] == "log" and second.figure["data"][0]["type"] == "heatmap"
    assert second.figure["layout"]["xaxis"]["title"]["text"] == "x (m)"
    own = ResultFigure("mine", {"data": [{"y": [1]}]})
    assert figures_of([curve, own]) == ((own,), ())
    many = ResultGrid("many", Column("x", np.arange(1000)), Column("y", np.arange(1000)), Column("z", np.zeros((1000, 1000))))
    [only], too_large = figures_of([curve, many])
    assert only.name == "c" and too_large == ("many",)


def test_plain_json_has_no_nan() -> None:
    assert plain_json({"a": np.array([1.0, np.nan]), 2: (np.int64(3), float("inf"))}, "it") == {"a": [1.0, None], "2": [3, None]}


def test_quickplot_gives_its_series() -> None:
    @quickplot("Mean", ylabel="Mean T (s)")
    def mean(shots: tuple[Shot, ...]) -> list[tuple[int, float]]:
        return [(shot.id, 1.0) for shot in shots]
    [series] = mean().result_outputs("Plot", np.array([[1.0, 2.0], [3.0, 4.0]]))
    assert isinstance(series, ResultTable) and series.column("y").meaning == "Mean T (s)"
    assert series.column("x").values.tolist() == [1.0, 3.0] and figures_of([series])[0]


def test_a_constant_that_cant_be_used_is_named_never_dropped_unseen() -> None:
    given = {"g": "about ten", "detector_qe": 1.5, "fall_distance": 0.85, "a_newer_one": "x", "release_time": 0, "trap_axial": None}
    assert unusable(given) == ("detector_qe", "g") and unusable(None) == () and unusable({}) == ()


SPECS = (ParameterSpec("n", "N", "int", 5, (1, 10)), ParameterSpec("w", "W", "float", 1.0, (0.0, 2.0)),
         ParameterSpec("on", "On", "bool", True), ParameterSpec("how", "How", "choice", "a", choices=("a", "b")),
         ParameterSpec("text", "Text", "text", ""))


def test_settings_are_used_as_given_or_refused() -> None:
    assert checked_settings(SPECS, {}) == ({"n": 5, "w": 1.0, "on": True, "how": "a", "text": ""}, ())
    values, notes = checked_settings(SPECS, {"n": 3.0, "w": 5, "on": False, "how": "b"})
    assert (values["n"], values["w"], values["on"], values["how"]) == (3, 2.0, False, "b")
    assert notes == ("w was 5, outside 0 to 2: 2 was used",)
    for name, value in {"n": 2.5, "w": "1", "on": "false", "how": "c", "text": 3, "N": 1}.items():
        with pytest.raises(SettingError) as caught:
            checked_settings(SPECS, {name: value})
        assert caught.value.name == name
    for value in (True, float("nan"), float("inf")):
        with pytest.raises(SettingError):
            checked_settings(SPECS, {"w": value})


# Opened to be read


def test_a_store_opened_to_be_read_is_never_made_or_written(tmp_path: Path) -> None:
    root = tmp_path / "store-v4"
    with pytest.raises(StoreError):
        CacheStore(str(root), root_mode=True, reading=True)
    assert not root.exists()
    CacheStore(str(root), root_mode=True).close()
    with CacheStore(str(root), root_mode=True, reading=True) as store:
        assert store.reading and store.root_locations() == []
        with pytest.raises(StoreReadOnly):
            store.record_volume("/", "disk", "1")
    # An older HeLab's store isn't updated by a reader: it says so.
    with sqlite3.connect(root / "records.sqlite") as database:
        database.execute("DROP TABLE folder_constants")
    with pytest.raises(StoreError) as caught:
        CacheStore(str(root), root_mode=True, reading=True)
    assert "start HeLab once" in str(caught.value)


def test_an_index_that_cant_be_read_is_an_error_never_no_shots(tmp_path: Path) -> None:
    folder = tmp_path / "converted-txy"
    folder.mkdir()
    assert provenance.read_shots_only(str(folder), "run") == {}
    path = folder / provenance.INDEX_NAME
    path.write_bytes(b"damaged" * 1000)
    before = path.read_bytes()
    with pytest.raises(provenance.IndexUnavailable):
        provenance.read_shots_only(str(folder), "run")
    assert path.read_bytes() == before and list(folder.iterdir()) == [path]
    path.unlink()
    with sqlite3.connect(path) as database:
        database.execute(f"PRAGMA user_version = {provenance.SCHEMA + 1}")
    with pytest.raises(provenance.IndexUnavailable) as caught:
        provenance.read_shots_only(str(folder), "run")
    assert "another HeLab" in str(caught.value)


@pytest.mark.no_auto_data_root
def test_a_folder_without_a_data_root_says_its_constants_arent_known(tmp_path: Path) -> None:
    found = read_folder(str(tmp_path), read_run_settings())
    assert found.root is None and found.layer() == {} and "No data root" in found.notes[0]


def test_a_data_root_the_store_doesnt_know_stops_the_run(tmp_path: Path) -> None:
    """Another disk where the known one was: its constants aren't these."""
    import json
    import uuid
    from helab.utils.data_roots import MARKER_NAME
    settings = read_run_settings()
    assert settings.store and read_folder(str(tmp_path), settings).root is not None
    marker = tmp_path / MARKER_NAME
    changed = {**json.loads(marker.read_text(encoding="utf-8")), "uuid": str(uuid.uuid4())}
    marker.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(HeadlessError) as caught:
        read_folder(str(tmp_path), settings)
    assert caught.value.code == "cache" and "isn't the one HeLab knows" in caught.value.message
    marker.write_text("not a marker", encoding="utf-8")
    with pytest.raises(HeadlessError) as caught:
        read_folder(str(tmp_path), settings)
    assert caught.value.code == "cache" and "marker" in caught.value.message

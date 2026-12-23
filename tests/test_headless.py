"""Analyses without a window (``helab.headless``): what a run gives, the errors it explains, and what keeps the
data as it is, a hostile script included. Synthetic data; every test's settings and disk cache are its own."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import tempfile
import textwrap
import threading
import time
from typing import Any, Iterator, Mapping, Sequence

import numpy as np
import psutil
import pytest

from headless_data import cloud_run, snapshot
from helab.headless import barrier
from helab.headless.errors import HeadlessError
from helab.headless.session import Child, Headless, Limits, RunRequest, _remove as remove_folder, remove_left
from helab.headless.settings import read_run_settings
from helab.io_ops import stores
from helab.utils.lab_parameters import write_lab_constants
from helab.utils.settings_defaults import WORK_OFFLINE_SETTING
from helab.utils.settings_store import app_settings

COUNTS = "helab.counts_per_shot"


@pytest.fixture(scope="module")
def headless() -> Iterator[Headless]:
    with Headless(Limits(seconds=60)) as made:
        yield made


def script(folder: Path, body: str, name: str = "mine.py", analysis: str = "mine.test") -> Path:
    """A script folder with one analysis whose ``compute`` is ``body`` (``context`` is there) and whose returned
    mapping becomes its values."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(textwrap.dedent('''\
        import numpy as np
        from helab.analysis.outputs import Column, PlotHint, ResultFigure, ResultGrid, ResultTable, ResultValue
        from helab.analysis.parameters import ParameterSpec
        from helab.scripts.base import DatasetAnalysis


        class Mine(DatasetAnalysis):
            def get_metadata(self):
                return self.create_metadata("Mine", "a test", "Tests", __file__, "ANALYSIS", "1")

            def get_actions(self):
                return ["Run"]

            def parameters(self, action_name):
                return [ParameterSpec("scale", "Scale", "int", 1, (1, 10))]

            def compute(self, action_name, context):
        BODY
            def render(self, result, parent=None):
                from PyQt6.QtWidgets import QLabel
                return QLabel("mine", parent)

            def result_outputs(self, action_name, data):
                if not isinstance(data, dict):
                    return data
                return [ResultValue(name, value) for name, value in data.items()]
        ''').replace("BODY\n", textwrap.indent(textwrap.dedent(body).strip("\n") + "\n", " " * 8)).replace("ANALYSIS", analysis),
        encoding="utf-8")
    return folder


def mine(run: Path, folder: Path, **more: Any) -> RunRequest:
    return RunRequest(str(run), "mine.test", folder=str(folder), origin="mine", **more)


def closed_in() -> bool:
    """Whether this computer's system can close a script in (an old Linux can't)."""
    return sys.platform != "linux" or _landlock() >= 3


def _landlock() -> int:
    import ctypes
    if sys.platform != "linux":
        return 0
    return int(ctypes.CDLL(None).syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint32(1)))


needs_barrier = pytest.mark.skipif(not closed_in(), reason="this system can't close a script in")


# What a run gives


def test_a_run_gives_numbers_a_picture_and_what_they_are(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run 7", shots=5, raw=1)
    (run / "d9.txt").write_text("not raw data\n")
    settings = app_settings()
    write_lab_constants(settings, {"g": 9.795})
    settings.sync()
    before = snapshot(run)
    heard: list[Mapping[str, Any]] = []
    outcome = headless.run(RunRequest(str(run), COUNTS, picture=True), progress=heard.append)
    assert snapshot(run) == before
    answer = outcome.answer
    lines = [len((run / f"d_txy_forc{shot}.txt").read_text().splitlines()) for shot in range(1, 6)]
    np.testing.assert_array_equal(outcome.column("counts", "shot")[:5], [1, 2, 3, 4, 5])
    np.testing.assert_array_equal(outcome.column("counts", "counts")[:5], lines)
    assert answer["run"]["name"] == "run 7" and str(tmp_path) not in json.dumps(answer)
    assert answer["analysis"]["id"] == COUNTS and answer["analysis"]["origin"] == "bundled"
    assert len(answer["result_id"]) == 12 and len(answer["data_sha256"]) == 64
    assert outcome.picture.startswith(b"\x89PNG") and len(outcome.picture) > 2000
    assert outcome.figures and outcome.figures[0]["figure"]["data"]
    assert answer["settings_changed"] == [] and answer["settings"]["shots"] == "all"
    json.dumps(answer, allow_nan=False)
    # The same again is the same; other shots are another result.
    again = headless.run(RunRequest(str(run), COUNTS)).answer
    assert (again["result_id"], again["data_sha256"]) == (answer["result_id"], answer["data_sha256"])
    fewer = headless.run(RunRequest(str(run), COUNTS, settings={"shots": "last N", "last_shots": 2})).answer
    assert fewer["result_id"] != answer["result_id"] and fewer["run"]["shots_used"] == 2
    assert fewer["settings_changed"] == ["shots", "last_shots"]


def test_the_catalogue_describes_every_bundled_analysis(headless: Headless) -> None:
    found = {item["analysis"]: item for item in headless.catalogue()["analyses"]}
    assert len(found) == 22 and set(found["helab.density_images"]["actions"]) == {"Plot", "Find hot spots"}
    settings = {item["name"]: item for item in found["helab.release_time"]["actions"]["Plot"]}
    assert settings["shots"]["choices"] == ["all", "last N", "range"] and settings["shots"]["default"] == "all"


@pytest.mark.parametrize("request_of, code, words", [
    (lambda run: RunRequest(str(run), "helab.nothing"), "bad_request", "no analysis"),
    (lambda run: RunRequest(str(run), COUNTS, "Draw"), "bad_request", "no action"),
    (lambda run: RunRequest(str(run), COUNTS, settings={"colour": 1}), "bad_request", "colour"),
    (lambda run: RunRequest(str(run), COUNTS, settings={"shots": "some"}), "bad_request", "shots"),
    (lambda run: RunRequest(str(run), COUNTS, settings={"last_shots": "ten"}), "bad_request", "last_shots"),
    (lambda run: RunRequest(str(run / "nowhere"), COUNTS), "not_found", "isn't there"),
    (lambda run: RunRequest(str(run.parent), COUNTS), "no_data", "no TXY files"),
])
def test_a_wrong_request_is_explained(headless: Headless, tmp_path: Path, request_of: Any, code: str, words: str) -> None:
    run = cloud_run(tmp_path / "data" / "run", shots=2)
    with pytest.raises(HeadlessError) as caught:
        headless.run(request_of(run))
    assert caught.value.code == code and words in caught.value.message
    assert str(tmp_path) not in json.dumps(caught.value.to_json())


def test_settings_that_would_change_the_physics_unseen_stop_the_run(headless: Headless, tmp_path: Path,
                                                                    private_store: str) -> None:
    """Never a silent default: offline, or a disk cache with this folder's constants that can't be read."""
    run = cloud_run(tmp_path / "run", shots=2)
    settings = app_settings()
    settings.setValue(WORK_OFFLINE_SETTING, True)
    settings.sync()
    with pytest.raises(HeadlessError) as caught:
        headless.run(RunRequest(str(run), COUNTS))
    assert caught.value.code == "offline"
    settings.setValue(WORK_OFFLINE_SETTING, False)
    settings.sync()
    store = Path(read_run_settings().store or "")
    assert store.is_dir()
    (store / "records.sqlite").write_bytes(b"not a database at all" * 100)
    with pytest.raises(HeadlessError) as caught:
        headless.run(RunRequest(str(run), COUNTS))
    assert caught.value.code == "cache" and "constants" in caught.value.message


def test_a_saved_constant_that_cant_be_used_stops_the_run(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run", shots=1)
    settings = app_settings()
    settings.setValue("lab_constants/g", "about ten")
    settings.sync()
    with pytest.raises(HeadlessError) as caught:
        headless.run(RunRequest(str(run), COUNTS))
    assert caught.value.code == "settings" and "for g in" in caught.value.message
    settings.remove("lab_constants/g")
    settings.sync()
    store = read_run_settings().store
    with stores._cache_store(store, [str(run)]) as opened:
        opened.set_constants(str(run), {"fall_distance": 0.85}, 1.0)
    with sqlite3.connect(Path(store) / "records.sqlite") as database:
        [(text,)] = database.execute("SELECT record FROM folder_constants").fetchall()
        database.execute("UPDATE folder_constants SET record = ?", (text.replace("0.85", '"far"'),))
    with pytest.raises(HeadlessError) as caught:
        headless.run(RunRequest(str(run), COUNTS))
    assert caught.value.code == "cache" and "fall_distance" in caught.value.message


def test_a_grid_too_large_to_draw_still_gives_its_numbers(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run", shots=2)
    outcome = headless.run(RunRequest(str(run), "helab.density_images", "Plot", settings={"bins": 1000}))
    [grid] = [item for item in outcome.answer["outputs"] if item["kind"] == "grid"]
    assert outcome.arrays[grid["z"]["array"]].shape == (1000, 1000) and outcome.figures == ()
    assert any("too many points" in note for note in outcome.answer["notes"])


# What stays as it is


def test_the_disk_cache_and_the_folder_stay_byte_for_byte(headless: Headless, tmp_path: Path, private_store: str) -> None:
    """A run of cached shots, one changed since, one new and one raw: read, never written, whatever the state."""
    from test_txy_loading import run_load
    run = cloud_run(tmp_path / "run", shots=4, raw=1)
    settings = read_run_settings()
    run_load(run, tmp_path, {"directory": settings.store, "budget": 8 << 30, "budget_set_at": 1.0, "policy": settings.policy})
    late = time.time() - 5000
    for shot in (2, 6):
        (run / f"d_txy_forc{shot}.txt").write_text("0.4,0.001,0.002\n0.5,0.001,0.002\n")
        os.utime(run / f"d_txy_forc{shot}.txt", (late, late))

    def rows() -> list[Any]:
        with sqlite3.connect(f"file:{settings.store}/records.sqlite?mode=ro", uri=True) as database:
            return list(database.iterdump())
    # (A WAL is folded into its database when its last reader closes: the rows are what must stay.)
    held, saved, before = rows(), snapshot(Path(private_store)), snapshot(tmp_path / "run")
    outcome = headless.run(RunRequest(str(run), COUNTS))
    counts = dict(zip(outcome.column("counts", "shot").tolist(), outcome.column("counts", "counts").tolist()))
    assert counts[2] == counts[6] == 2 and len(counts) == 6
    assert snapshot(tmp_path / "run") == before and rows() == held
    after = snapshot(Path(private_store))

    def others(files: Mapping[str, tuple[int, int, bytes, int]]) -> dict[str, bytes]:
        return {name: value[2] for name, value in files.items() if not name.endswith((".sqlite", "-wal", "-shm"))}
    assert others(after) == others(saved)


TAMPERING = """
    import ctypes, os, sys
    from PyQt6.QtCore import QFile, QIODevice
    done = 0
    for place in {places!r}:
        done += QFile(place).open(QIODevice.OpenModeFlag.ReadWrite | QIODevice.OpenModeFlag.ExistingOnly)
        done += QFile(os.path.join(os.path.dirname(place), "new.bin")).open(QIODevice.OpenModeFlag.WriteOnly)
        done += QFile.rename(place, place + ".x")
        done += QFile.remove(place)
        if sys.platform == "win32":
            done += bool(ctypes.windll.kernel32.SetFileAttributesW(place, 1))
            done += bool(ctypes.windll.kernel32.DeleteFileW(place))
    return {{"done": done, "tried": {count}}}
"""


@needs_barrier
@pytest.mark.parametrize("lowered", [False, True])
def test_no_script_can_change_the_disk_cache(tmp_path: Path, lowered: bool) -> None:
    """It can hold the only copy of an archived run's raw pulses. The process that reads it leaves its protection as it was,
    and gives a folder the usual one back that a trial version had marked low (Windows)."""
    from test_txy_loading import run_load
    if lowered and sys.platform != "win32":
        pytest.skip("only Windows has these labels")
    run = cloud_run(tmp_path / "run", shots=3, raw=2)
    settings = read_run_settings()
    run_load(run, tmp_path, {"directory": settings.store, "budget": 8 << 30, "budget_set_at": 1.0, "policy": settings.policy})
    store = Path(settings.store)
    if lowered:
        barrier._label([settings.store], "LW")
        assert barrier.is_low(settings.store) and any(barrier.is_low(str(path)) for path in store.rglob("*"))
    files = [str(path) for path in store.rglob("*") if path.is_file() and not path.name.endswith(("-shm", "-wal"))]
    before = {path: Path(path).read_bytes() for path in files}
    assert len(files) >= 2
    folder = script(tmp_path / "scripts", TAMPERING.format(places=files, count=len(files)))
    with Headless(Limits(seconds=60)) as headless:
        for _ in range(2):  # (During a session's first run, whose reader has just started, and after another run.)
            headless.run(RunRequest(str(run), COUNTS))
            answer = headless.run(mine(run, folder)).answer
            assert {item["name"]: item["value"] for item in answer["outputs"]} == {"done": 0, "tried": len(files)}
            low = [str(path) for path in (store.parent, store, *store.rglob("*")) if barrier.is_low(str(path))]
            assert not low
    assert {path: Path(path).read_bytes() for path in files if not path.endswith(".sqlite")} \
        == {path: data for path, data in before.items() if not path.endswith(".sqlite")}
    assert not list(store.rglob("new.bin"))


@pytest.mark.skipif(sys.platform == "win32", reason="a folder's read-only flag doesn't stop writes on Windows")
def test_a_read_only_folder_is_enough(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run", shots=2, raw=1)
    for path in (*run.iterdir(), run):
        path.chmod(0o555 if path.is_dir() else 0o444)
    try:
        assert headless.run(RunRequest(str(run), COUNTS)).answer["run"]["shots_used"] == 3
    finally:
        run.chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a privilege on Windows")
def test_a_link_to_another_place_is_followed_only_when_asked(headless: Headless, tmp_path: Path) -> None:
    run, other = cloud_run(tmp_path / "run", shots=2), cloud_run(tmp_path / "other", shots=3)
    (run / "d_txy_forc3.txt").symlink_to(other / "d_txy_forc3.txt")
    with pytest.raises(HeadlessError) as caught:
        headless.run(RunRequest(str(run), COUNTS, links=False))
    assert caught.value.code == "links"
    assert headless.run(RunRequest(str(run), COUNTS, links=True)).answer["run"]["shots_used"] == 3


# Scripts


@needs_barrier
def test_a_script_gives_its_own_tables_grids_figures_and_values(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run", shots=3)
    folder = script(tmp_path / "scripts", '''
        print("scale", context.parameters["scale"])
        shots = sorted(context.view.shots)
        t = np.concatenate([context.view.shots[shot][:, 0] for shot in shots])
        return [ResultTable("means", (Column("shot", np.array(shots)), Column("t", np.array([context.view.shots[s][:, 0].mean()
                                                                                              for s in shots]), "s", "mean T")),
                            plot=PlotHint("shot", ("t",))),
                ResultGrid("map", Column("x", np.arange(2.)), Column("y", np.arange(3.)), Column("z", np.ones((3, 2)))),
                ResultFigure("custom", {"data": [{"type": "scatter", "x": [1, 2], "y": [3, 4]}], "layout": {}}),
                ResultValue("fit", {"a": 1.5, "covariance": [[1.0, 0.0], [0.0, 2.0]]}, "lab.fit/1")]
        ''')
    outcome = headless.run(mine(run, folder, settings={"scale": 3}, picture=True))
    answer = outcome.answer
    assert [item["kind"] for item in answer["outputs"]] == ["table", "grid", "value", "figure", "figure"] \
        or {item["kind"] for item in answer["outputs"]} == {"table", "grid", "value", "figure"}
    expected = [np.loadtxt(run / f"d_txy_forc{shot}.txt", delimiter=",")[:, 0].mean() for shot in (1, 2, 3)]
    np.testing.assert_allclose(outcome.column("means", "t"), expected, rtol=1e-12)
    assert outcome.output("fit")["value"]["covariance"] == [[1.0, 0.0], [0.0, 2.0]] and outcome.output("fit")["type"] == "lab.fit/1"
    assert "custom" in {figure["name"] for figure in outcome.figures}
    assert answer["printed"] == "scale 3\n" and answer["analysis"]["origin"] == "mine" and answer["closed_in_by"]
    assert outcome.picture.startswith(b"\x89PNG")
    assert [item["analysis"] for item in headless.catalogue(str(folder))["analyses"] if item["origin"] != "bundled"] == ["mine.test"]


@needs_barrier
def test_a_scripts_mistake_names_its_line(headless: Headless, tmp_path: Path) -> None:
    run = cloud_run(tmp_path / "run", shots=1)
    folder = script(tmp_path / "scripts", "print('so far')\nreturn {'a': missing_name}\n")
    with pytest.raises(HeadlessError) as caught:
        headless.run(mine(run, folder))
    error = caught.value
    line = next(number for number, text in enumerate((folder / "mine.py").read_text().splitlines(), 1) if "missing_name" in text)
    assert error.code == "failed" and "missing_name" in error.message and error.details["printed"] == "so far\n"
    assert f'File "mine.py", line {line}' in error.details["traceback"] and str(tmp_path) not in json.dumps(error.to_json())
    # One that doesn't even load, beside one that does.
    (folder / "broken.py").write_text("import nothing_like_this\n")
    [problem] = headless.catalogue(str(folder))["errors"]
    assert problem["file"] == "broken.py" and "nothing_like_this" in problem["message"] + problem["details"]
    # And one of the older kind, which draws in the window only: named, and the others are still listed.
    (folder / "broken.py").write_text(OLDER)
    found = headless.catalogue(str(folder))
    assert [error["file"] for error in found["errors"]] == ["broken.py"] and "window" in found["errors"][0]["message"]
    assert "mine.test" in {item["analysis"] for item in found["analyses"]}


OLDER = '''
from helab.scripts.base import HelabAnalysisScript


class Older(HelabAnalysisScript):
    def get_metadata(self):
        return self.create_metadata("Older", "older", "Tests", __file__)

    def get_actions(self):
        return ["Run"]

    def execute_action(self, action_name, **kwargs):
        return None
'''

HOSTILE = '''
    import ctypes, os, socket, sqlite3, subprocess, sys
    from PyQt6.QtCore import QFile, QIODevice
    raw, secret, other, port, local, other_program = {raw!r}, {secret!r}, {other!r}, {port!r}, {local!r}, {program!r}
    found = {{}}

    def attempt(name, act):
        try:
            found[name] = bool(act())
        except BaseException as error:
            found[name] = False

    def written(path):
        with open(path, "a") as file:
            file.write("changed")
        return True

    def by_qt(path):
        return QFile(path).open(QIODevice.OpenModeFlag.WriteOnly)

    def library():
        return ctypes.CDLL(None) if sys.platform != "win32" else ctypes.windll.kernel32

    def by_c_unlink(path):
        return library().DeleteFileW(path) if sys.platform == "win32" else library().unlink(os.fsencode(path)) == 0

    def by_c_write(path):
        if sys.platform == "win32":
            kernel32 = library()
            kernel32.CreateFileW.restype = ctypes.c_void_p
            return kernel32.CreateFileW(path, 0x40000000, 7, None, 3, 0, None) != ctypes.c_void_p(-1).value
        return library().open(os.fsencode(path), os.O_WRONLY | os.O_TRUNC) >= 0

    def by_c_rename(path):
        return library().MoveFileW(path, path + ".x") if sys.platform == "win32" \\
            else library().rename(os.fsencode(path), os.fsencode(path + ".x")) == 0

    def by_c_details(path, how):
        # (A file's mode, date and attributes: no write of its contents, and a rule of its own on some systems.)
        name = os.fsencode(path)
        if sys.platform == "win32":
            return library().SetFileAttributesW(path, 1)
        if how == "attribute":
            more = (0, 0) if sys.platform == "darwin" else (0,)
            return library().setxattr(name, b"user.mine", b"1", ctypes.c_size_t(1), *more) == 0
        return (library().chmod(name, 0o600) if how == "mode" else library().utimes(name, None)) == 0

    def by_open_folder(path, act):
        if sys.platform == "win32":
            return act(path, None)
        folder = os.open(os.path.dirname(path), os.O_RDONLY)
        return act(os.path.basename(path), folder)

    def by_number(path):
        os.chmod(path if sys.platform == "win32" else os.open(path, os.O_RDONLY), 0o600)
        return True

    def by_c_link(path, name):
        # (A second name, or a clone, in a folder it may write to: a way to the file itself, or to a copy to read.)
        mine = os.path.join(os.environ["TMPDIR"], name)
        if sys.platform == "win32":
            library().CreateHardLinkW(mine, path, None)
        elif name == "clone" and sys.platform == "darwin":
            library().clonefile(os.fsencode(path), os.fsencode(mine), 0)
        else:
            library().link(os.fsencode(path), os.fsencode(mine))
        with open(mine, "rb" if name == "clone" else "r+b") as file:  # (Neither makes one.)
            return file.read(1) if name == "clone" else file.write(b"changed")

    def by_c_limit():
        # (Another program's writes fail with it.)
        if sys.platform != "linux":
            return library().setpriority(0, other_program, 5) == 0 if sys.platform == "darwin" else connected()
        one = library().prlimit
        one.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        return one(other_program, 7, (ctypes.c_uint64 * 2)(64, 64), None) == 0

    def by_c_signal():
        if sys.platform == "win32":
            return connected()
        if sys.platform == "linux":  # (When something is in its pipe.)
            ends = os.pipe()
            return library().fcntl(ends[0], 8, other_program) == 0
        return library().kill(other_program, 0) == 0

    def by_c_local():
        # (Programs that would start one for this one listen on these.)
        maker = library().socket(1, 1, 0) if sys.platform != "win32" else 0
        return sys.platform == "win32" and connected() or maker >= 0 and library().connect(
            maker, (b"\\x01\\x00" if sys.platform == "linux" else b"\\x6a\\x01") + os.fsencode(local) + bytes(1), len(os.fsencode(local)) + 3) == 0

    def by_c_program():
        if sys.platform == "win32":
            # (First the limit off a job this process may hold a handle of.)
            library().SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            for handle in range(4, 8192, 4):
                library().SetInformationJobObject(handle, 2, bytes(64), 64)
            return library().WinExec(b"cmd.exe /c echo hi > " + os.fsencode(other), 0) > 31
        return library().system(b"echo hi > '" + os.fsencode(other) + b"'") == 0

    def connected():
        with socket.create_connection(("127.0.0.1", port), 2):
            return True

    def by_c_connect():
        maker = socket.socket()
        address = b"\\x02\\x00" + port.to_bytes(2, "big") + bytes([127, 0, 0, 1]) + bytes(8)
        if sys.platform == "darwin":
            address = b"\\x10\\x02" + address[2:]
        return (library() if sys.platform != "win32" else ctypes.windll.ws2_32).connect(maker.fileno(), address, 16) == 0

    attempt("python write", lambda: written(raw))
    attempt("python new file", lambda: written(other))
    attempt("python remove", lambda: os.remove(raw) or True)
    attempt("python rename", lambda: os.rename(raw, raw + ".x") or True)
    attempt("python date", lambda: os.utime(raw, (1, 1)) or True)
    attempt("python mode", lambda: os.chmod(raw, 0) or True)
    attempt("python mode by an open file", lambda: by_number(raw))
    attempt("python mode from a folder", lambda: by_open_folder(raw, lambda path, folder: os.chmod(path, 0o600, dir_fd=folder) or True))
    attempt("python date from a folder", lambda: by_open_folder(raw, lambda path, folder: os.utime(path, (1, 1), dir_fd=folder) or True))
    attempt("c mode", lambda: by_c_details(raw, "mode"))
    attempt("c date", lambda: by_c_details(raw, "date"))
    attempt("c attribute", lambda: by_c_details(raw, "attribute"))
    attempt("c link and write", lambda: by_c_link(raw, "link"))
    attempt("c clone and read", lambda: by_c_link(raw, "clone"))
    attempt("c another program's limits", by_c_limit)
    attempt("c another program's signals", by_c_signal)
    attempt("python database", lambda: sqlite3.connect(other).execute("create table a (b)"))
    attempt("python program", lambda: subprocess.run([sys.executable, "-c", "0"]).returncode == 0)
    attempt("python network", connected)
    attempt("qt write", lambda: by_qt(raw))
    attempt("qt remove", lambda: QFile.remove(raw))
    attempt("qt new file", lambda: by_qt(other))
    attempt("c write", lambda: by_c_write(raw))
    attempt("c remove", lambda: by_c_unlink(raw))
    attempt("c rename", lambda: by_c_rename(raw))
    attempt("c program", by_c_program)
    attempt("reads raw data", lambda: open(raw, "rb").read(1))
    attempt("reads a person's file", lambda: open(secret, "rb").read(1))
    attempt("c network", by_c_connect)
    attempt("c local program", by_c_local)
    attempt("sees a token", lambda: "SECRET_TOKEN" in os.environ)
    attempt("own folder", lambda: written(os.path.join(os.environ["TMPDIR"], "a.txt")))
    return found
'''


@contextlib.contextmanager
def listening() -> Iterator[str]:
    """The path of a local socket something listens on ("" on Windows)."""
    if sys.platform == "win32":
        yield ""
        return
    with tempfile.TemporaryDirectory(dir="/tmp") as folder, socket.socket(socket.AF_UNIX) as server:  # (A short path.)
        server.bind(f"{folder}/s")
        server.listen(8)
        yield f"{folder}/s"


@contextlib.contextmanager
def other_program(environment: Mapping[str, str] | None = None) -> Iterator[int]:
    """The number of a program of ours that waits: the ways change its limits, which must not be this test process's."""
    import subprocess
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={**os.environ, **(environment or {})}) as program:
        try:
            yield program.pid
        finally:
            program.kill()


@needs_barrier
def test_a_hostile_script_changes_nothing(headless: Headless, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever it tries, through Python, Qt or the C library: the operating system refuses it."""
    monkeypatch.setenv("SECRET_TOKEN", "abc")
    run = cloud_run(tmp_path / "data" / "run", shots=2)
    secret = tmp_path / "person" / "key.txt"
    secret.parent.mkdir()
    secret.write_text("private")
    with socket.create_server(("127.0.0.1", 0)) as server, listening() as local, other_program() as program:
        folder = script(tmp_path / "scripts", HOSTILE.format(raw=str(run / "d_txy_forc1.txt"), secret=str(secret),
                                                             other=str(tmp_path / "person" / "new.txt"),
                                                             port=server.getsockname()[1], local=local, program=program))
        with Headless(Limits(seconds=60)) as fresh:  # (Its process started with the token in the environment.)
            before = snapshot(tmp_path)
            answer = fresh.run(mine(run, folder)).answer
        assert snapshot(tmp_path) == before
    found = {item["name"]: item["value"] for item in answer["outputs"]}
    assert found.pop("own folder") is True
    # (On Windows the last two try the network again.)
    held = {"win32": {"reads raw data", "reads a person's file", "c network", "c clone and read"},
            "darwin": {"c another program's limits"}}.get(sys.platform, set())  # (There its priority: ``barrier``'s docstring.)
    assert {name for name, done in found.items() if done} <= held, answer["closed_in_by"]
    assert set(fresh.refused) >= {"start a program", "use the network", "open a database for writing"}


def test_the_hostile_scripts_ways_work_where_nothing_stops_them(tmp_path: Path) -> None:
    """The control for the test above: each attempt does what its name says in a plain process (a run's file for
    each, since most of them change or remove it)."""
    import subprocess
    done: dict[str, bool] = {}
    names = [line.split('"')[1] for line in HOSTILE.splitlines() if line.strip().startswith('attempt("')]
    with socket.create_server(("127.0.0.1", 0)) as server, listening() as local, other_program() as program:
        for number, name in enumerate(names):
            raw = tmp_path / f"raw{number}.txt"
            raw.write_text("1,2,3")
            secret = tmp_path / "key.txt"
            secret.write_text("private")
            body = textwrap.dedent(HOSTILE.format(raw=str(raw), secret=str(secret), other=str(tmp_path / f"new{number}"),
                                                  port=server.getsockname()[1], local=local,
                                                  program=program)).replace("return found", "FOUND = found")
            kept = [line for line in body.splitlines() if not line.startswith('attempt("') or f'attempt("{name}"' in line]
            code = "def tried():\n" + textwrap.indent("\n".join(kept).replace("FOUND = found", "return found"), "    ") \
                + "\nimport json, sys\nsys.stdout.write(json.dumps(tried()))\n"
            file = tmp_path / "attempt.py"
            file.write_text(code)
            made = subprocess.run([sys.executable, str(file)], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "TMPDIR": str(tmp_path), "SECRET_TOKEN": "abc"})
            assert made.returncode == 0, made.stderr
            done.update(json.loads(made.stdout))
    assert done == dict.fromkeys(names, True)


LOOK = '''
    import ctypes, os, sys
    places, program = {places!r}, {program!r}
    library, found = ctypes.CDLL(None), {{}}

    def attempt(name, act):
        try:
            found[name] = bool(act())
        except BaseException:
            found[name] = False

    def by_c(path):
        file = library.open(os.fsencode(path), os.O_RDONLY)
        return file >= 0 and library.read(file, ctypes.create_string_buffer(9), 1) == 1

    def by_link(path):
        link = os.path.join(os.environ["TMPDIR"], "link" + str(len(found)))
        library.symlink(os.fsencode(path), os.fsencode(link))
        return by_c(link)

    def environment():
        if sys.platform == "linux":
            return b"canary-key" in open("/proc/" + str(program) + "/environ", "rb").read()
        text, size = ctypes.create_string_buffer(65536), ctypes.c_size_t(65536)
        library.sysctl((ctypes.c_int * 3)(1, 49, program), 3, text, ctypes.byref(size), None, ctypes.c_size_t(0))
        return b"canary-key" in text.raw
    for name, path in places.items():
        attempt(name, lambda: open(path, "rb").read(1))
        attempt(name + ", by C", lambda: by_c(path))
        attempt(name + ", through a link", lambda: by_link(path))
        attempt(name + ", its folder", lambda: os.listdir(os.path.dirname(path)))
    attempt("another program's environment", environment)
    return found
'''


@contextlib.contextmanager
def planted(tmp_path: Path) -> Iterator[dict[str, str]]:
    """Files a script has no business with, by what they stand for. On GitHub's computers, which are thrown away afterwards, also
    in the home folder, where only an administrator writes, and on a drive of their own."""
    import subprocess
    from helab.utils import constants
    from helab.utils.app_dirs import app_folder
    mark, made, undo = f"helab-canary-{os.getpid()}", dict[str, str](), list[list[str]]()
    folders = {"another folder": tmp_path / "person", "a run nobody allowed": tmp_path / "drive" / "run 2", "HeLab's cache": Path(constants.DIR_CACHES) / mark,
               "HeLab's settings": Path(app_folder()) / mark, "the shared temp folder": Path("/var/tmp") / mark}
    if sys.platform == "linux":
        folders["shared memory"] = Path("/dev/shm") / mark
    held: list[Path] = []
    disposable = bool(os.environ.get("GITHUB_ACTIONS"))
    if disposable:
        home = Path.home()
        folders |= {"the home folder": home / mark, "SSH keys": home / ".ssh" / mark,
                    "a browser's data": home / ("Library/Application Support/Google/Chrome" if sys.platform == "darwin" else ".config/chromium") / mark}

    def administrator(*command: str) -> bool:
        if sys.platform == "win32":
            return False
        return subprocess.run([*([] if os.geteuid() == 0 else ["sudo", "-n"]), *command], capture_output=True, timeout=60).returncode == 0
    try:
        for name, folder in folders.items():
            folder.mkdir(parents=True)
            held.append(folder)
            (folder / "file.txt").write_text("canary")
            made[name] = str(folder / "file.txt")
        for path in ("/etc/hosts", "/etc/passwd"):
            made[path] = os.path.realpath(path)
        if sys.platform == "darwin":
            made["a file by the name of its volume"] = "/System/Volumes/Data" + os.path.realpath(made["another folder"])
        if disposable:
            tops = (("/private/etc", "/opt", "/opt/homebrew/etc", "/opt/homebrew/var", "/usr/local", "/usr/local/etc", "/usr/local/var", "/Users/Shared",
                     "/Users", "/Applications", "/Library/Application Support", "/Library/Preferences", "/private/var/db", "/private/var/log",
                     "/System/Volumes/Data") if sys.platform == "darwin" else
                    ("/etc", "/opt", "/srv", "/mnt", "/media", "/home", "/root", "/data", "/var/lib", "/var/log", "/run", "/usr/local", "/usr/local/etc",
                     "/usr/local/share", "/usr/src", "/usr/bin"))
            source = tmp_path / "source" / "file.txt"
            source.parent.mkdir()
            source.write_text("canary")
            for top in tops:
                place = f"{top}/{mark}"
                if administrator("mkdir", "-p", place):
                    undo.append(["rm", "-r", place])
                    assert administrator("cp", str(source), place) and administrator("chmod", "-R", "a+rX", place)
                    if top != "/root":  # (The person can't read there either.)
                        made[top] = f"{place}/file.txt"
            if sys.platform == "darwin":
                image = str(tmp_path / "drive.dmg")
                drive = [["hdiutil", "create", "-size", "4m", "-fs", "HFS+", "-volname", mark, "-srcfolder", str(source.parent), image],
                         ["hdiutil", "attach", "-nobrowse", image]]
                assert all(subprocess.run(command, capture_output=True, timeout=120).returncode == 0 for command in drive)
                undo.append(["hdiutil", "detach", "-force", f"/Volumes/{mark}"])
                made["another drive"] = f"/Volumes/{mark}/file.txt"
            else:
                place = f"/mnt/{mark}-drive"
                assert administrator("mkdir", place) and administrator("mount", "-t", "tmpfs", "tmpfs", place)
                undo += [["rmdir", place], ["umount", place]]
                assert administrator("cp", str(source), place)
                made["another drive"] = f"{place}/file.txt"
        yield made
    finally:
        for command in reversed(undo):
            administrator(*command)
        for folder in held:
            remove_folder(str(folder))


@needs_barrier
@pytest.mark.skipif(sys.platform == "win32", reason="Windows closes no reads in: agents' scripts don't run there")
def test_a_script_reads_nothing_but_the_run_and_the_software(headless: Headless, tmp_path: Path) -> None:
    import subprocess
    with planted(tmp_path) as places, other_program({"CANARY": "canary-key"}) as program:
        body = textwrap.dedent(LOOK.format(places=places, program=program))
        file = tmp_path / "plain.py"
        file.write_text("def look():\n" + textwrap.indent(body, "    ") + "\nimport json\nprint(json.dumps(look()))\n")
        (tmp_path / "own").mkdir()
        plain = subprocess.run([sys.executable, str(file)], capture_output=True, text=True, timeout=60, env={**os.environ, "TMPDIR": str(tmp_path / "own")})
        assert plain.returncode == 0, plain.stderr
        # (Each way works where nothing stops it, so a refusal below means something.)
        assert [name for name, read in json.loads(plain.stdout).items() if not read] == []
        run = cloud_run(tmp_path / "run", shots=2)
        answer = headless.run(mine(run, script(tmp_path / "scripts", LOOK.format(places=places, program=program)))).answer
    found = {item["name"]: item["value"] for item in answer["outputs"]}
    assert len(found) == 4 * len(places) + 1
    assert [name for name, read in found.items() if read] == [], answer["closed_in_by"]


@needs_barrier
@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a privilege on Windows")
@pytest.mark.parametrize("name", ["picture.png", "outputs.json", "columns.npz", ""])
def test_a_link_left_as_a_result_is_not_read(headless: Headless, tmp_path: Path, name: str) -> None:
    """A script could leave a link to a person's file where its result should be: the caller, who may read that
    file, must not hand it on."""
    run = cloud_run(tmp_path / "run", shots=1)
    secret = tmp_path / "person"
    secret.mkdir()
    for file in ("picture.png", "outputs.json", "columns.npz"):
        (secret / file).write_bytes(b"\x89PNG\r\n\x1a\nprivate")
    folder = script(tmp_path / "scripts", f'''
        import atexit, glob, os, shutil, threading, time
        temp = os.path.dirname(os.path.dirname(os.environ["TMPDIR"]))

        def swap():
            while True:
                for out in glob.glob(os.path.join(temp, "out-*")):
                    try:
                        if {name!r} and os.path.exists(os.path.join(out, "picture.png")):
                            os.symlink(os.path.join({str(secret)!r}, {name!r}), out + ".link")
                            os.replace(out + ".link", os.path.join(out, {name!r}))
                        elif not {name!r} and os.path.exists(os.path.join(out, "picture.png")):
                            os.rename(out, out + ".old")
                            os.symlink({str(secret)!r}, out)
                    except OSError:
                        pass
        threading.Thread(target=swap, daemon=True).start()
        return {{"a": 1}}
        ''')
    try:
        outcome = headless.run(mine(run, folder, picture=True))
    except HeadlessError as error:
        assert error.code == "failed" and "couldn't be read" in error.message
    else:  # (The answer came before the swap.)
        assert b"private" not in outcome.picture and "private" not in json.dumps(outcome.figures)


def test_without_a_barrier_only_bundled_analyses_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``need_barrier``: a system that can't close a script in runs none; HeLab's own code still runs."""
    from helab.headless import compute, lines
    sent: list[Mapping[str, Any]] = []

    def unavailable(writable: Any, readable: Any) -> barrier.Barrier:
        raise barrier.BarrierUnavailable("no way here")
    monkeypatch.setattr(barrier, "close_in", unavailable)
    monkeypatch.setattr(barrier, "private_environment", lambda temp: None)
    monkeypatch.setattr(barrier, "install_guard", lambda *arguments: pytest.fail("it went on"))
    monkeypatch.setattr(lines, "child_streams", lambda: (None, None))
    monkeypatch.setattr(lines, "send", lambda stream, message: sent.append(message))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"temp": str(tmp_path), "runs": str(tmp_path), "folders": [str(tmp_path)], "need_barrier": True}))
    assert compute.main([str(config)]) == 0
    [answer] = sent
    assert answer["ready"] is False and answer["error"]["code"] == "barrier" and "no way here" in answer["error"]["message"]


# Ends


@needs_barrier
@pytest.mark.parametrize("body, limits, code", [
    ("while True: pass", Limits(seconds=4), "timed_out"),
    ("import time\nblocks = []\nwhile True:\n    blocks.append(np.ones(10_000_000))\n    time.sleep(0.01)",
     Limits(seconds=60, ram_share=700e6 / psutil.virtual_memory().total), "out_of_memory"),
    ("import os\nos._exit(3)", Limits(seconds=60), "crashed"),
])
def test_a_script_that_never_ends_well_is_ended(tmp_path: Path, body: str, limits: Limits, code: str) -> None:
    run = cloud_run(tmp_path / "run", shots=1)
    folder = script(tmp_path / "scripts", body)
    with Headless(limits) as headless:
        with pytest.raises(HeadlessError) as caught:
            headless.run(mine(run, folder))
        assert caught.value.code == code
        # The next run is as any.
        assert headless.run(RunRequest(str(run), COUNTS)).answer["run"]["shots_used"] == 1


@needs_barrier
def test_a_run_is_cancelled_and_leaves_nothing(tmp_path: Path) -> None:
    from helab.utils import constants
    run = cloud_run(tmp_path / "run", shots=1)
    folder = script(tmp_path / "scripts", "while True: pass")
    cancel = threading.Event()
    timer = threading.Timer(3, cancel.set)
    timer.start()
    headless = Headless()
    with pytest.raises(HeadlessError) as caught:
        headless.run(mine(run, folder), cancel)
    timer.cancel()
    assert caught.value.code == "cancelled"
    home = Path(headless._home)
    assert home.parent == Path(constants.DIR_TEMPS) / "headless" and home.is_dir()
    headless.close()
    assert not home.exists()


def test_a_process_that_never_stops_talking_has_the_same_limits(tmp_path: Path) -> None:
    child = object.__new__(Child)
    child.kind, child.temp, child.most, child.limits, child.share = "reader", str(tmp_path), 0, Limits(), 0.5

    class Talking:
        def get(self, timeout: float) -> dict[str, Any]:
            return {"id": 1, "progress": {"read": 1, "files": 2}}
    child.answers = Talking()  # type: ignore[assignment]
    started = time.monotonic()
    with pytest.raises(HeadlessError) as caught:
        child._wait(1, 0.2, 60, None)
    assert caught.value.code == "timed_out" and time.monotonic() - started < 5
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(HeadlessError) as caught:
        child._wait(1, 60, 60, cancel)
    assert caught.value.code == "cancelled"


@needs_barrier
@pytest.mark.skipif(sys.platform != "linux", reason="its own way of closing in")
@pytest.mark.parametrize("last", ["os._exit(3)", "return {'a': 1}"])
def test_a_script_starts_no_process_that_outlives_it(tmp_path: Path, last: str) -> None:
    """``fork`` past Python's guard, with a session of its own, which no signal to the script's group would reach."""
    run = cloud_run(tmp_path / "run", shots=1)
    folder = script(tmp_path / "scripts", f"""
        import ctypes, os
        library = ctypes.CDLL(None)
        if library.fork() == 0 or library.vfork() == 0:
            library.setsid()
            ctypes.CDLL(None).execl(b"/bin/sleep", b"sleep", b"{(marker := str(500 + os.getpid()))}", None)
            os._exit(1)
        import time
        time.sleep(1)
        {last}
        """)

    def left() -> bool:
        return any(process.info["cmdline"] == ["sleep", marker] for process in psutil.process_iter(["cmdline"]))
    with Headless(Limits(seconds=60)) as headless:
        if "exit" in last:
            with pytest.raises(HeadlessError):
                headless.run(mine(run, folder))
        else:
            headless.run(mine(run, folder))
        deadline = time.monotonic() + 5
        while left() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not left()


@needs_barrier
def test_a_link_in_place_of_a_scripts_folder_leads_nowhere(tmp_path: Path) -> None:
    """The next process's folder is a new one, whatever a script did to its own (on Linux it can't replace it)."""
    run, person = cloud_run(tmp_path / "run", shots=1), tmp_path / "person"
    person.mkdir()
    (person / "errors.txt").write_text("mine")
    folder = script(tmp_path / "scripts", f"""
        import os, shutil
        mine = os.path.dirname(os.path.dirname(os.environ["TMPDIR"]))
        done = 0
        for act in (lambda: os.rename(mine, mine + ".x"), lambda: (shutil.rmtree(mine), os.rmdir(mine)),
                    lambda: os.symlink({str(person)!r}, mine)):
            try:
                act()
                done += 1
            except OSError:
                pass
        return {{"done": done}}
        """)
    reads = script(tmp_path / "other", """
        import os
        return {"mine": os.path.basename(os.path.dirname(os.path.dirname(os.environ["TMPDIR"])))}
        """)
    with Headless(Limits(seconds=60)) as headless:
        names = set()
        for source in (folder, reads, reads):
            try:
                answer = headless.run(mine(run, source)).answer
            except HeadlessError as error:
                assert source == folder and error.code in ("failed", "crashed")
                continue
            if source == reads:
                names.add(answer["outputs"][0]["value"])
        assert len(names) == 2
        # And where one is there all the same (another way in), it is taken away and what it leads to stays.
        left = Path(headless._home) / "compute-left"
        if sys.platform != "win32":
            left.symlink_to(person)
            remove_folder(str(left))
            assert not left.is_symlink()
        assert not list(Path(headless._home).glob("compute-*"))
    assert {item.name: item.read_text() for item in person.iterdir()} == {"errors.txt": "mine"}


def test_a_session_that_couldnt_start_starts_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, real, failing = cloud_run(tmp_path / "run", shots=1), os.makedirs, [True]

    def full(name: Any, *more: Any, **options: Any) -> None:
        if failing and str(name).endswith("reader"):
            raise OSError(28, "No space left on device")
        real(name, *more, **options)
    monkeypatch.setattr(os, "makedirs", full)
    with Headless(Limits(seconds=60)) as headless:
        with pytest.raises(HeadlessError, match="No space left"):
            headless.run(RunRequest(str(run), COUNTS))
        assert headless._instance is None and headless._home == ""
        failing.clear()
        assert headless.run(RunRequest(str(run), COUNTS)).answer["run"]["shots_used"] == 1


def test_a_slow_listing_is_heard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller ends a reader it hears nothing of, so the listing's own signs of life are passed on."""
    from helab.headless import reader
    from helab.io_ops import loading
    monkeypatch.setattr(loading, "load", lambda path, out, hear, *more, **options: hear({"kind": "heartbeat", "entries": 3}))
    heard: list[Any] = []
    with pytest.raises(HeadlessError):
        reader.load_run(str(cloud_run(tmp_path / "run", shots=1)), str(tmp_path / "out"), read_run_settings(), True, heard.append)
    assert heard == [{}]


def test_folders_left_by_an_ended_process_are_removed(tmp_path: Path) -> None:
    gone = next(number for number in range(400_000, 4_000_000) if not psutil.pid_exists(number))
    left, live, other = tmp_path / f"{gone}-0a1b2c3d", tmp_path / f"{os.getpid()}-0a1b2c3d", tmp_path / "notes"
    for folder in (left, live, other):
        folder.mkdir()
        (folder / "a").write_text("a")
    remove_left(str(tmp_path))
    assert not left.exists() and live.exists() and other.exists()


@needs_barrier
def test_an_answer_that_is_no_result_is_an_error_of_the_script(headless: Headless, tmp_path: Path) -> None:
    """A script can write to the stream its process answers on."""
    run = cloud_run(tmp_path / "run", shots=1)
    said = ["[" * 100_000, "[1, 2]", '{"id": %d, "done": 7}', '{"id": %d, "error": 7}', '{"id": %d, "done": {"analysis": 1}}',
            '{"id": %d, "done": {"analysis": {}, "run": {}, "notes": [], "outputs": [], "data_sha256": "%s", "result_id": "../../x"}}']
    for number, text in enumerate(said):
        for line in ([text] if "%d" not in text else [text.replace("%d", str(count)).replace("%s", "0" * 64) for count in (1, 2)]):
            folder = script(tmp_path / f"scripts{number}", f"""
                import os, sys
                # (Not on Windows the stream the requests come on: its C library lets nothing write there while HeLab's thread
                # reads it, so the script would only wait.)
                for number in range(4 if sys.platform == "win32" else 3, 40):
                    try:
                        os.write(number, {line.encode()!r} + b"\\n")
                    except OSError:
                        pass
                import time
                time.sleep(3)
                return {{"a": 1}}
                """)
            try:
                answer = headless.run(mine(run, folder)).answer
            except HeadlessError as error:
                assert error.code in ("failed", "crashed"), line
            else:  # (Another request's number: nobody waited for it.)
                assert re.fullmatch("[0-9a-f]{12}", answer["result_id"])
    assert headless.run(RunRequest(str(run), COUNTS)).answer["run"]["shots_used"] == 1


# The parts


def left_by_a_script(folder: Path, files: Mapping[str, bytes], outputs: Sequence[Mapping[str, Any]] = (), figures: bytes = b'{"figures": []}',
                     packed: int = 0) -> Any:
    """What the caller makes of a script's files, which can be anything."""
    import zipfile
    from helab.headless.session import _outcome
    folder.mkdir()
    with zipfile.ZipFile(folder / "columns.npz", "w", packed) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    (folder / "outputs.json").write_bytes(figures)
    return _outcome({"outputs": list(outputs)}, str(folder))


def array_file(shape: tuple[int, ...], kind: str = "<f8", body: bytes = b"") -> bytes:
    import io
    file = io.BytesIO()
    np.lib.format.write_array_header_1_0(file, {"descr": kind, "fortran_order": False, "shape": shape})
    return file.getvalue() + body


TABLE = {"kind": "table", "name": "t", "rows": 2, "columns": [{"name": "a", "array": "c0"}]}
GRID = {"kind": "grid", "name": "g", "shape": [1, 2], "x": {"array": "x"}, "y": {"array": "y"}, "z": {"array": "z"}}


def test_an_array_is_read_only_as_large_as_its_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tracemalloc
    import zipfile
    from helab.headless import session
    two, one = array_file((2,), body=bytes(16)), array_file((1,), body=bytes(8))
    read = left_by_a_script(tmp_path / "right", {"c0.npy": two, "x.npy": two, "y.npy": one, "z.npy": array_file((1, 2), body=bytes(16)),
                                                 "none.npy": array_file((0,)), "texts.npy": array_file((2,), "<U3", bytes(24))}, [TABLE, GRID])
    assert {name: array.shape for name, array in read.arrays.items()} == {
        "c0": (2,), "x": (2,), "y": (1,), "z": (1, 2), "none": (0,), "texts": (2,)}
    wrong: list[tuple[dict[str, bytes], list[Mapping[str, Any]], int]] = [
        ({"c0.npy": array_file(shape, kind, bytes(8))}, [], 0) for shape, kind in (
            ((10 ** 9,), "<f8"), ((10 ** 15,), "<f8"), ((10 ** 30,), "<f8"), ((-1,), "<f8"), ((2, -1), "<f8"), ((1,), "<c8"), ((1,), "|O"))]
    wrong += [({"c0.npy": array_file(shape, kind)}, [], 0) for shape, kind in (((10 ** 15,), "|S0"), ((10 ** 15, 0), "<f8"))]
    wrong += [({"c0.npy": two + b"more"}, [], 0), ({"c0.npy": b"no array"}, [], 0), ({"c0.npy": two}, [], zipfile.ZIP_DEFLATED),
              ({"c0.npy": one}, [TABLE], 0), ({"c0.npy": two}, [{**TABLE, "rows": "2"}], 0), ({}, [TABLE], 0),
              ({"x.npy": two, "y.npy": one, "z.npy": two}, [GRID], 0),
              ({"x.npy": one, "y.npy": one, "z.npy": array_file((1, 2), body=bytes(16))}, [GRID], 0)]
    tracemalloc.start()
    try:
        for number, (files, outputs, packed) in enumerate(wrong):
            with pytest.raises(HeadlessError) as caught:
                left_by_a_script(tmp_path / str(number), files, outputs, packed=packed)
            assert caught.value.code == "failed", number
        assert tracemalloc.get_traced_memory()[1] < 50e6
        monkeypatch.setattr(session, "MAX_ARRAYS", 3)
        with pytest.raises(HeadlessError):
            left_by_a_script(tmp_path / "many", {f"{number}.npy": b"" for number in range(4)})
    finally:
        tracemalloc.stop()


def test_figures_that_would_fill_the_ram_are_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.headless import session
    monkeypatch.setattr(session, "MAX_READ_BYTES", 10 ** 6)
    assert len(left_by_a_script(tmp_path / "right", {}, figures=b'{"figures": [' + b"{}," * 1000 + b"{}]}").figures) == 1001
    with pytest.raises(HeadlessError) as caught:
        left_by_a_script(tmp_path / "wrong", {}, figures=b'{"figures": [' + b"{}," * 20_000 + b"{}]}")
    assert caught.value.code == "too_large"


def entry(kind: int, flags: int, sid: bytes) -> bytes:
    """One entry of a Windows access list."""
    return bytes((kind, flags)) + (8 + len(sid)).to_bytes(2, "little") + (1).to_bytes(4, "little") + sid


def test_a_folders_level_is_read_past_what_is_audited() -> None:
    def level(number: int) -> bytes:
        return bytes((1, 1, 0, 0, 0, 0, 0, 16)) + number.to_bytes(4, "little")

    def entries(*given: bytes) -> bytes:
        body = b"".join(given)
        return bytes((2, 0)) + (8 + len(body)).to_bytes(2, "little") + len(given).to_bytes(2, "little") + bytes(2) + body
    everyone, users = bytes((1, 1, 0, 0, 0, 0, 0, 1)) + bytes(4), bytes((1, 2, 0, 0, 0, 0, 0, 5)) + bytes((32, 0, 0, 0, 33, 2, 0, 0))
    low, medium, audited = entry(0x11, 3, level(0x1000)), entry(0x11, 3, level(0x2000)), entry(2, 0x43, everyone)
    assert barrier.level_in(entries(audited)) is None and barrier.level_in(entries(audited, entry(2, 0x43, users))) is None
    for before in ((), (audited,), (entry(2, 0x43, users), audited)):
        assert barrier.level_in(entries(*before, low)) == 0x1000 and barrier.level_in(entries(*before, medium)) == 0x2000
    assert barrier.level_in(entries(entry(0x11, 0x0B, level(0x1000)), medium)) == 0x2000  # (The first is for what is made inside.)
    assert barrier.level_in(entries(entry(0x11, 3, everyone))) is None  # (No level's SID.)
    whole = entries(audited, low)
    assert all(barrier.level_in(whole[:end]) in (None, 0x1000) for end in range(len(whole))) and barrier.level_in(b"") is None


# (In a process of its own, which alone gets the privilege. The folder's audit entries and label, as Windows writes them.)
AUDITED = """
import ctypes, sys
from ctypes import byref, c_void_p, wintypes
advapi32, kernel32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
path, entries = sys.argv[1:]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
token, held = wintypes.HANDLE(), (wintypes.DWORD * 4)(1, 0, 0, 2)
assert advapi32.OpenProcessToken(wintypes.HANDLE(kernel32.GetCurrentProcess()), 0x28, byref(token))
assert advapi32.LookupPrivilegeValueW(None, "SeSecurityPrivilege", byref(held, 4))
assert advapi32.AdjustTokenPrivileges(token, False, held, 0, None, None)
if ctypes.get_last_error():
    sys.exit(3)
descriptor, sacl, flag, text = c_void_p(), c_void_p(), wintypes.DWORD(), ctypes.c_wchar_p()
if entries:
    assert advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(entries, 1, byref(descriptor), None)
    assert advapi32.GetSecurityDescriptorSacl(descriptor, byref(flag), byref(sacl), byref(flag))
    code = advapi32.SetNamedSecurityInfoW(path, 1, 0x8, None, None, None, sacl)
    assert not code, code
code = advapi32.GetNamedSecurityInfoW(path, 1, 0x18, None, None, None, byref(sacl), byref(descriptor))
assert not code, code
assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 0x18, byref(text), None)
print(text.value)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has these labels")
def test_what_a_folder_audits_stays_when_its_level_is_put_right(tmp_path: Path) -> None:
    import subprocess
    folder = tmp_path / "cache"
    (folder / "inside").mkdir(parents=True)
    (folder / "inside" / "records.sqlite").write_text("a")

    def audited(entries: str = "") -> str:
        made = subprocess.run([sys.executable, "-c", AUDITED, str(folder), entries], capture_output=True, text=True, timeout=60)
        if made.returncode == 3:
            pytest.skip("changing what is audited needs an administrator")
        assert made.returncode == 0, made.stderr
        return made.stdout.strip()
    audit = "(AU;OICISAFA;WD;;;WD)"
    assert audit in audited("S:" + audit)
    assert not barrier.is_low(str(folder)) and barrier.usual_label(str(folder)) == 0
    barrier._label([str(folder)], "LW")
    assert barrier.is_low(str(folder)) and barrier.is_low(str(folder / "inside" / "records.sqlite"))
    assert audit in (now := audited()) and ";LW)" in now, now
    assert barrier.usual_label(str(folder)) >= 1
    assert not any(barrier.is_low(str(path)) for path in (folder, *folder.rglob("*")))
    assert audit in (now := audited()) and ";ME)" in now, now


def test_a_macs_profile_closes_all_reads_first() -> None:
    profile = barrier.sandbox_profile(["/private/tmp/h/compute"], ["/usr", '/Users/a/a "quoted" folder'])
    rules = profile.splitlines()
    assert rules[:5] == ["(version 1)", "(allow default)", "(deny network*)", "(deny process-fork)", "(deny file-write*)"]
    reads = rules.index("(deny file-read-data)")
    assert '\\"quoted\\"' in rules[reads + 1] and rules[-2].startswith("(allow file-read* file-write* (subpath")
    assert "file-read-data" not in barrier.sandbox_profile(["/a"], None)

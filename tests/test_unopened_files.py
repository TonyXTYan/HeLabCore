"""Files a load can't use. One whose content is bad stays unreadable until it changes, and never holds up the
folder's later checks. One that couldn't be opened (a lock, a share's error) costs only its own shot, and the next
load reads it: it is never saved as unreadable. Loads, cached reads, Live's checks and Live's save, in both stores;
the check beside a cached read through FolderCache and real helpers."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import time
from typing import Any
import uuid

import numpy as np
import pytest
from PyQt6 import QtWebEngineWidgets  # noqa: F401  (before any QApplication: conftest loads the views)
from pytestqt.qtbot import QtBot

from helab.io_ops import infra, txy_cache
from helab.io_ops.live import live_check
from helab.io_ops.loading import read_cached
from helab.io_ops.save_held import save_held
from helab.utils import txy_sources
from helab.utils.folder_cache import FolderCache
from helab.utils.io_service import IOService

from test_convert_on_read import asked, expected, raw_folder, shots_of
from test_txy_loading import data_folder, first, run_load, v4_options, write_shot

BOTH_STORES = pytest.mark.parametrize("store", ["store-v3", "store-v4"])


def options_for(tmp_path: Path, store: str) -> dict[str, Any]:
    return {**v4_options(tmp_path), "directory": str(tmp_path / "caches" / store)}


def lock(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """Opening ``name`` fails as another program's lock does; returns the tries."""
    tries: list[str] = []
    real = infra._read_txy_file

    def read(filename: str, reason: str) -> Any:
        if os.path.basename(filename) == name:
            tries.append(reason)
            raise PermissionError(errno.EACCES, "locked", filename)
        return real(filename, reason)
    monkeypatch.setattr(infra, "_read_txy_file", read)
    return tries


def damage(source: Path, shot: int) -> None:
    file = source / f"d_txy_forc{shot}.txt"
    file.write_text("not,numeric,data\n")
    old = time.time() - 600
    os.utime(file, (old, old))


def cached(source: Path, tmp_path: Path, options: dict[str, Any], txy: dict[str, Any] | None = None) -> dict[str, Any]:
    output = tmp_path / f"cached-{uuid.uuid4().hex}"
    output.mkdir()
    events: list[Any] = []
    read_cached(str(source), str(output), events.append, options, txy=txy)
    return first(events, "loaded")


@BOTH_STORES
def test_a_file_that_couldnt_be_opened_is_read_by_the_next_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                               store: str) -> None:
    source, options = data_folder(tmp_path, range(1, 6)), options_for(tmp_path, store)
    with monkeypatch.context() as patched:
        lock(patched, "d_txy_forc3.txt")
        events = run_load(source, tmp_path, options)
    loaded = first(events, "loaded")
    assert (loaded["files"], loaded["failed_files"], loaded["unread_files"]) == (4, 1, 1)
    assert loaded["unsettled_files"] == 0 and loaded["total_files"] == 5
    assert "d_txy_forc3.txt: PermissionError" in loaded["unread_reason"]
    assert 3 not in {entry[0] for entry in loaded["fingerprint"]} and loaded["problematic"] == []
    assert first(events, "cache_saved")
    # A cached read still says a file is missing from it.
    offline = cached(source, tmp_path, options)
    assert (offline["files"], offline["failed_files"], offline["total_files"]) == (4, 1, 5)
    # The next load holds the cached shots and reads that file alone: no quick check passes it over.
    memory = [list(entry) for entry in offline["fingerprint"]]
    again = first(run_load(source, tmp_path, options, memory=memory, base_signature=offline["signature"]), "loaded")
    assert again["files"] == 5 and again["failed_files"] == again["unread_files"] == 0
    assert again["load_counts"]["read"] == 1
    quick = first(run_load(source, tmp_path, options, cache_base=True), "loaded")
    assert quick["unchanged"] and quick["files"] == 5


@BOTH_STORES
def test_refresh_tries_an_unreadable_file_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """A cache an earlier HeLab saved names a file it couldn't open as unreadable, as it would a damaged one: an
    ordinary check trusts that, a full one (Refresh, Retry) reads the file."""
    source, options = data_folder(tmp_path, range(1, 5)), options_for(tmp_path, store)
    good = (source / "d_txy_forc2.txt").read_bytes()
    real = infra._read_txy_file

    def bad(filename: str, reason: str) -> Any:
        if filename.endswith("forc2.txt"):
            raise ValueError("as if damaged")
        return real(filename, reason)
    with monkeypatch.context() as patched:
        patched.setattr(infra, "_read_txy_file", bad)
        assert first(run_load(source, tmp_path, options), "loaded")["failed_files"] == 1
    assert (source / "d_txy_forc2.txt").read_bytes() == good
    for held in ({}, {"cache_base": True}):
        assert first(run_load(source, tmp_path, options, **held), "loaded")["failed_files"] == 1
    events = run_load(source, tmp_path, options, cache_base=True, full_check=True)
    loaded = first(events, "loaded")
    assert loaded["files"] == 4 and loaded["failed_files"] == 0 and loaded["load_counts"]["read"] == 1
    assert cached(source, tmp_path, options)["files"] == 4


def test_a_raw_file_that_couldnt_be_opened_costs_its_own_shot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, options = raw_folder(tmp_path, (1, 2, 3)), v4_options(tmp_path)
    real = txy_cache.convert_raw_file

    def convert(filename: str, *args: Any) -> Any:
        if filename.endswith("d2.txt"):
            raise PermissionError(errno.EACCES, "locked", filename)
        return real(filename, *args)
    with monkeypatch.context() as patched:
        patched.setattr(txy_cache, "convert_raw_file", convert)
        events = run_load(source, tmp_path, options, txy=asked())
    loaded = first(events, "loaded")
    assert sorted(shots_of(events)) == [1, 3]
    assert (loaded["files"], loaded["failed_files"], loaded["unread_files"]) == (2, 1, 1)
    assert sorted(loaded["txy"]["origins"]) == ["1", "3"]
    again = run_load(source, tmp_path, options, txy=asked())
    assert first(again, "loaded")["files"] == 3 and np.array_equal(shots_of(again)[2], expected(2))


def test_a_folder_none_of_whose_files_open_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = data_folder(tmp_path, range(1, 2))
    lock(monkeypatch, "d_txy_forc1.txt")
    with pytest.raises(ValueError, match="couldn't be opened — Retry"):
        run_load(source, tmp_path, v4_options(tmp_path))


@BOTH_STORES
def test_a_check_beside_a_cached_read_names_only_the_shots_it_has(tmp_path: Path, store: str) -> None:
    source, options = data_folder(tmp_path, range(1, 5)), options_for(tmp_path, store)
    damage(source, 2)
    (source / "d_txy_forc3.txt").write_text("1,2,3\n2,3\n")  # (One line lost: flagged, with data.)
    os.utime(source / "d_txy_forc3.txt", (time.time() - 600, time.time() - 600))
    run_load(source, tmp_path, options)
    have = cached(source, tmp_path, options)
    assert have["files"] == 3 and have["problematic"] == [3]
    for full in (False, True):
        events = run_load(source, tmp_path, options, cache_base=True, full_check=full)
        loaded = first(events, "loaded")
        sent = {event["shot"] for event in events if event["kind"] == "shot"}
        assert set(loaded["memory_shots"]) <= {1, 3, 4}
        assert set(loaded["memory_shots"]) | sent == {1, 3, 4} and loaded["files"] == 3
        assert loaded["failed_files"] == 1


def test_a_check_reads_the_shots_whose_layer_is_gone(tmp_path: Path) -> None:
    """No bad file at all: a cache policy that keeps no HeLab TXY layer leaves the view naming shots it has no data
    for. They are converted again, never counted as held."""
    source = raw_folder(tmp_path, (1, 2))
    write_shot(source, 4)
    options = {**v4_options(tmp_path), "policy": "raw"}
    txy = asked(txy_sources.HELAB_PRIORITY)
    run_load(source, tmp_path, options, txy=txy)
    assert cached(source, tmp_path, options, txy)["files"] == 1
    events = run_load(source, tmp_path, options, txy=txy, cache_base=True)
    loaded = first(events, "loaded")
    assert loaded["memory_shots"] == [4] and sorted(shots_of(events)) == [1, 2] and loaded["files"] == 3


class Session:
    """One HeLab session: its FolderCache, with real helpers, and what a tab gets."""

    def __init__(self, qtbot: QtBot, source: Path, options: dict[str, Any]) -> None:
        self.qtbot, self.path, self.options = qtbot, str(source), options
        self.service = IOService()
        self.cache = self.service.folder_cache = FolderCache(self.service)
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.cache.resultReady.connect(lambda request, event: self.events.append((request.operation, event)))

    def ended(self, operation: str) -> dict[str, Any] | None:
        return next((event for kind, event in self.events if kind == operation
                     and event["kind"] in ("loaded", "error")), None)

    def wait(self, operation: str) -> dict[str, Any]:
        self.qtbot.waitUntil(lambda: self.ended(operation) is not None, timeout=30000)
        event = self.ended(operation)
        assert event is not None
        return event

    def read(self) -> None:
        """The cached data, as a tab shows it on selecting the folder."""
        assert self.cache.submit("tab", 0, self.path, "cached", {
            "cache": self.options, "verified_volumes": self.cache.verified_volumes()})

    def check(self, **payload: Any) -> None:
        assert self.cache.submit("tab", 0, self.path, "load", {"cache": self.options, **payload})

    def idle(self) -> None:
        self.qtbot.waitUntil(lambda: not (self.service.active or self.service.pending or self.service.retired),
                             timeout=30000)

    def close(self) -> None:
        self.cache.shutdown()
        self.service.shutdown()


def saved_session(qtbot: QtBot, source: Path, options: dict[str, Any]) -> dict[str, Any]:
    """A session that loads the folder, which is disk cached, and quits."""
    session = Session(qtbot, source, options)
    session.check()
    loaded = session.wait("load")
    session.idle()
    session.close()
    return loaded


@BOTH_STORES
@pytest.mark.parametrize("read_first", [True, False])
def test_a_later_sessions_check_ends_and_finds_new_shots(qtbot: QtBot, tmp_path: Path, store: str,
                                                         read_first: bool) -> None:
    """The next session shows the cached data and checks the folder beside it, whichever is asked for first."""
    source, options = data_folder(tmp_path, range(1, 5)), options_for(tmp_path, store)
    damage(source, 2)
    assert saved_session(qtbot, source, options)["failed_files"] == 1
    write_shot(source, 5)
    session = Session(qtbot, source, options)
    for start in (session.read, lambda: session.check(cache_base=True))[::1 if read_first else -1]:
        start()
    loaded, shown = session.wait("load"), session.wait("cached")
    assert shown["kind"] == "loaded" and shown["files"] == 3
    assert loaded["kind"] == "loaded" and loaded["base_signature"], loaded  # (Checked beside the cached read.)
    assert sorted(loaded["dataset"].data) == [1, 3, 4, 5]
    assert loaded["files"] == 4 and loaded["failed_files"] == 1
    assert not [key for key in session.cache.jobs if key[0] == "load"]
    session.close()


def test_a_cached_read_without_the_shots_a_check_counts_as_held_fails_that_check(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cache changed between the two reads: the check ends (Retry), it doesn't stay "Checking…" for good."""
    source, options = data_folder(tmp_path, range(1, 4)), v4_options(tmp_path)
    saved_session(qtbot, source, options)
    session = Session(qtbot, source, options)
    session.read()
    shown = session.wait("cached")
    del shown["dataset"].data[2]
    monkeypatch.setattr(session.cache, "_base", lambda *args, **kwargs: None)  # (As before the read ended.)
    session.check(cache_base=True)
    failed = session.wait("load")
    assert failed["kind"] == "error" and "Retry" in failed["message"]
    assert not [key for key in session.cache.jobs if key[0] == "load"]
    session.close()


def test_a_fault_while_a_loads_answer_is_handled_ends_the_load(qtbot: QtBot, tmp_path: Path) -> None:
    """Whatever goes wrong in HeLab as a load's result comes in, the tab gets an error with Retry, and the next
    load is a new one: it doesn't join a job that never ends."""
    source = data_folder(tmp_path)
    session = Session(qtbot, source, v4_options(tmp_path))
    session.check()
    producer = next(iter(session.cache.jobs.values()))
    from helab.utils.io_service import IORequest
    request = IORequest(producer.owner, 0, session.path, "load", producer.payload, 0.0)
    with pytest.raises(KeyError):
        session.cache._on_event(request, {"kind": "loaded"})
    failed = session.wait("load")
    assert failed["kind"] == "error" and not session.cache.jobs
    session.events.clear()
    session.check()
    assert session.wait("load")["kind"] == "loaded"
    session.close()


# Live.

def live(source: Path, tmp_path: Path, memory: list[list[int]], **kwargs: Any) -> list[dict[str, Any]]:
    output = tmp_path / f"live-{uuid.uuid4().hex}"
    output.mkdir()
    events: list[Any] = []
    live_check(str(source), str(output), events.append, memory, **kwargs)
    return events


def test_live_tries_a_locked_file_again_soon_then_only_when_it_lists(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    source = data_folder(tmp_path, range(1, 4))
    os.utime(source, (time.time() - 60, time.time() - 60))
    memory = [[shot, *infra._stat(str(source / f"d_txy_forc{shot}.txt"), "test")[6:7],
               (source / f"d_txy_forc{shot}.txt").stat().st_mtime_ns] for shot in (1, 2)]
    state: dict[str, Any] = {}

    def check(**kwargs: Any) -> list[dict[str, Any]]:
        asked = {"since": state.get("live_since"), "seen": state.get("live_seen"), "unread": state.get("live_unread"),
                 "seen_names": state.get("live_seen_names"), "listed_mtime": state.get("live_listed_mtime")}
        events = live(source, tmp_path, memory, **{**asked, **kwargs})
        state.update(next(event for event in events if event["kind"] in ("live_unchanged", "loaded")))
        return events
    with monkeypatch.context() as patched:
        tries = lock(patched, "d_txy_forc3.txt")
        check()
        assert not tries and [entry[0] for entry in state["live_seen"]] == [3]
        check()
        assert len(tries) == 1 and [entry[0] for entry in state["live_unread"]] == [3]
        assert state["unsettled_files"] == 1 and "PermissionError" in state["live_unread_reason"]
        check()  # (Tried a second time, at the next check.)
        assert len(tries) == 2 and state["unsettled_files"] == 0 and state["live_seen"] == []
        check()
        assert len(tries) == 2 and not state["live_listed"]  # (One stat: nothing listed, nothing opened.)
        assert [entry[0] for entry in state["live_unread"]] == [3]
        write_shot(source, 4)  # (Another shot comes in: read, and the locked one tried once more.)
        os.utime(source, (time.time() - 30, time.time() - 30))
        check()
        assert len(tries) == 3
        loaded = next(event for event in check() if event["kind"] == "loaded")
        assert loaded["files"] == 3 and loaded["failed_files"] == loaded["unread_files"] == 1
        assert [entry[0] for entry in loaded["fingerprint"]] == [1, 2, 4]
    memory.append(next(list(entry) for entry in loaded["fingerprint"] if entry[0] == 4))
    events = check(since=None, listed_mtime=None)  # (The once-a-minute listing, the lock gone.)
    assert [event["shot"] for event in events if event["kind"] == "shot"] == [3]
    assert state["live_unread"] == [] and state["failed_files"] == 0


def test_live_goes_on_with_a_held_shot_locked_for_longer_than_it_reads_shots_again(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shot Live read whose writer went on, then locked for over ``LIVE_REREAD_SECONDS`` (no longer ``recent``):
    it keeps its data and is tried again, never a mismatch, which would stop Live."""
    source = data_folder(tmp_path, range(1, 4))
    memory = [[shot, info.st_size, info.st_mtime_ns] for shot in (1, 2, 3)
              for info in [(source / f"d_txy_forc{shot}.txt").stat()]]
    write_shot(source, 2, rows=5)
    unread: list[list[int]] = []
    seen: list[list[int]] = []
    with monkeypatch.context() as patched:
        tries = lock(patched, "d_txy_forc2.txt")
        for recent in ([2], [2], [], []):  # (Each a listing: the once-a-minute one.)
            [answer] = [event for event in live(source, tmp_path, memory, recent=recent, unread=unread, seen=seen)
                        if event["kind"] in ("live_unchanged", "loaded", "shots_missing")]
            assert answer["kind"] != "shots_missing"
            assert answer["kind"] == "live_unchanged" or [2, *memory[1][1:]] in answer["fingerprint"]
            unread, seen = answer["live_unread"], answer["live_seen"]
        assert [entry[0] for entry in unread] == [2] and len(tries) >= 2
    events = live(source, tmp_path, memory, recent=[], unread=unread, seen=seen)
    assert [event["shot"] for event in events if event["kind"] == "shot"] == [2]


def test_lives_save_never_keeps_a_locked_shot_as_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shot Live read whose writer went on, locked as the save reads it again: saved as held, and the next load
    reads it."""
    source, options = data_folder(tmp_path), v4_options(tmp_path)
    loaded = first(run_load(source, tmp_path, options), "loaded")
    held = tmp_path / "held"
    held.mkdir()
    for shot in (1, 2):
        np.save(held / f"{shot}.npy", np.array([[float(shot), 2, 3]]))
    write_shot(source, 2, rows=4)
    output = tmp_path / "output"
    output.mkdir()
    events: list[Any] = []
    with monkeypatch.context() as patched:
        lock(patched, "d_txy_forc2.txt")
        save_held(str(source), events.append, options, loaded["fingerprint"], [], str(held), recent=[2],
                  output=str(output))
    saved = first(events, "loaded")
    assert saved["files"] == 2 and saved["unsettled_files"] == 1 and saved["problematic"] == []
    again = run_load(source, tmp_path, options)
    assert len(shots_of(again)[2]) == 4

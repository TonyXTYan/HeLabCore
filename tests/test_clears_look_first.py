"""Every removal of cached data the user asks for looks for its files in their folders first (``cache_clear``): cached raw
pulses and TXY data whose run folder was moved, archived or deleted may be the only copy, so they are listed, and kept
unless their run is ticked. Temp stores and folders only."""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any

import pytest

from helab.convert.provenance import open_index
from helab.io_ops.admin import cache_admin
from helab.io_ops.clearing import CLEARS, cache_clear
from helab.io_ops.convert import folder_for
from helab.utils.cache_store import PURGE_KINDS, CacheStore, Look

from test_folder_info_helper import provenance
from test_only_copies import Archive, make_marker
from test_raw_fill import write_raw
from test_txy_loading import data_folder, opened, run_load

pytestmark = pytest.mark.no_auto_data_root


def clear(archive: Archive, action: str, **params: Any) -> list[dict[str, Any]]:
    events: list[Any] = []
    cache_clear(archive.options, action, events.append, **params)
    return [dict(event) for event in events if event["kind"] != "heartbeat"]


def kinds(events: list[dict[str, Any]]) -> list[str]:
    return [event["kind"] for event in events]


def question(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The one question of a Clear that removed nothing."""
    assert kinds(events) == ["clear_question"]
    return events[0]


def result(events: list[dict[str, Any]]) -> dict[str, Any]:
    [found] = [event for event in events if event["kind"] == "admin_result"]
    return found


def archive_away(archive: Archive, name: str) -> Path:
    """What the lab does with a finished run: its whole folder goes to another drive."""
    archived = archive.tmp_path / "archive drive" / name
    archived.parent.mkdir(exist_ok=True)
    shutil.move(archive.drive / name, archived)
    return archived


def root_uuid(archive: Archive) -> str:
    return str(json.loads((archive.drive / ".helab-root").read_text())["uuid"])


def data_clears(archive: Archive, name: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """Each Clear that takes ``name``'s cached data, as the app asks for it."""
    path = str(archive.folders[name])
    return {"Clear all": ("clear", {"kinds": ["datasets", "summaries", "histories", "subtrees", "listings", "raw", "txy"]}),
            "Clear all (older app)": ("clear", {}),
            "Clear cached data (Cache tab)": ("clear", {"kinds": ["datasets"]}),
            "Clear raw pulses": ("clear_raw", {}),
            "Raw pulses of folders that follow Settings": ("clear_raw", {"following": True}),
            "Folder info's Clear raw pulses": ("clear_raw", {"paths": [path]}),
            "Clear TXY data": ("clear_txy", {}),
            "A data root's Clear cached data": ("clear_root", {"uuid": root_uuid(archive)}),
            "Clear loaded data cache, Don't cache": ("clear_folder", {"paths": [path]})}


CASES = ("Clear all", "Clear all (older app)", "Clear raw pulses", "Raw pulses of folders that follow Settings",
         "Folder info's Clear raw pulses", "Clear TXY data", "A data root's Clear cached data",
         "Clear loaded data cache, Don't cache")


@pytest.mark.parametrize("case", CASES)
def test_a_clear_asks_about_an_archived_run_and_removes_nothing(tmp_path: Path, case: str) -> None:
    """The gap: a run's folder is moved off the drive whole after its last load. Nothing lists it again, so the store has
    no mark on it, and each of these took its cached raw pulses or TXY data without a word."""
    archive = Archive(tmp_path, "archived", "there")
    action, params = data_clears(archive, "archived")[case]
    archive_away(archive, "archived")
    asked = question(clear(archive, action, **params))
    assert archive.held() == {"archived": (1, 2), "there": (1, 2)}
    [run] = asked["runs"]
    assert run["path"] == str(archive.folders["archived"]) and run["why"] == "gone" and run["bytes"] > 0
    raw, txy = action in ("clear", "clear_root", "clear_folder", "clear_raw"), action != "clear_raw"
    assert (run["raw_shots"], run["txy_shots"]) == (2 if raw else 0, 2 if txy else 0)
    assert run["seen_at"] and run["missing"] > 0 and not run["changed"]
    assert asked["folders"] == (0 if params.get("paths") else 1) and not asked["whole"] and not asked["more"]


@pytest.mark.parametrize("case", CASES)
def test_the_answer_keeps_the_run_or_deletes_it(tmp_path: Path, case: str) -> None:
    archive = Archive(tmp_path, "archived", "there")
    action, params = data_clears(archive, "archived")[case]
    archive_away(archive, "archived")
    [run] = question(clear(archive, action, **params))["runs"]
    everywhere = not params.get("paths")
    raw, txy = action != "clear_txy", action != "clear_raw"
    kept = result(clear(archive, action, **params, answered=1, delete=[]))
    assert (kept["kept_gone"], kept["kept_away"]) == (1, 0)
    assert archive.held() == {"archived": (1, 2), "there": (0 if everywhere and txy else 1, 0 if everywhere and raw else 2)}
    gone = result(clear(archive, action, **params, answered=1, delete=[run["token"]]))
    assert (gone["kept_gone"], gone["kept_away"]) == (0, 0) and gone["bytes"] > 0
    assert archive.held()["archived"] == (0 if txy else 1, 0 if raw else 2)


@pytest.mark.parametrize("case", CASES)
def test_a_clear_whose_files_are_all_there_just_goes(tmp_path: Path, case: str) -> None:
    archive = Archive(tmp_path, "run")
    action, params = data_clears(archive, "run")[case]
    events = clear(archive, action, **params)
    assert "clear_question" not in kinds(events) and result(events)["kept_gone"] == 0
    assert archive.held() == {"run": (0 if action != "clear_raw" else 1, 0 if action != "clear_txy" else 2)}


def test_a_run_with_a_file_missing_is_kept_whole(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d1.txt").unlink()
    [run] = question(clear(archive, "clear_raw"))["runs"]
    assert (run["why"], run["missing"], run["changed"], run["raw_shots"]) == ("missing", 1, 0, 2)
    clear(archive, "clear_raw", answered=1, delete=[])
    with opened(archive.options, archive.folders["run"]) as store:
        assert set(store.raw_rows(str(archive.folders["run"])).value or {}) == {1, 2}


def test_another_run_in_its_place_is_a_change_not_a_match(tmp_path: Path) -> None:
    """The run was archived and a new one recorded under the same name, with the same shot numbers."""
    archive = Archive(tmp_path, "run")
    archive_away(archive, "run")
    new_run_in_its_place(archive, "run")
    [run] = question(clear(archive, "clear"))["runs"]
    assert run["why"] == "changed" and run["changed"] >= 2 and not run["missing"]
    kept = result(clear(archive, "clear", answered=1, delete=[]))
    assert (kept["kept_gone"], kept["kept_away"]) == (0, 1) and archive.held() == {"run": (1, 2)}


@pytest.mark.parametrize("away", ["drive gone", "another drive there", "listing fails"])
def test_what_it_cant_look_at_is_listed_as_such(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, away: str) -> None:
    archive = Archive(tmp_path, "run")
    if away == "listing fails":
        from helab.io_ops import looking

        def refuse(path: str, *_: Any) -> Any:
            raise PermissionError(13, "Permission denied", path)
        monkeypatch.setattr(looking, "_scandir", refuse)
    else:
        archive.drive.rename(tmp_path / "unplugged")
        if away == "another drive there":  # (The same mount path, another data root.)
            archive.drive.mkdir()
            make_marker(archive.drive)
    [run] = question(clear(archive, "clear"))["runs"]
    assert run["why"] == "away" and run["path"].endswith("run/data/run".replace("/", os.sep)) or os.name == "nt"
    assert ("Permission denied" in run["detail"]) == (away == "listing fails")
    assert ("isn't connected" in run["detail"]) == (away != "listing fails")


def test_a_run_that_changed_since_the_list_was_shown_is_kept(tmp_path: Path) -> None:
    """A tick is for exactly the data in the list: shots cached meanwhile were never shown."""
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d1.txt").unlink()
    [run] = question(clear(archive, "clear_raw"))["runs"]
    (archive.folders["run"] / "d2.txt").unlink()
    kept = result(clear(archive, "clear_raw", answered=1, delete=[run["token"]]))
    assert kept["kept_gone"] == 1 and archive.held() == {"run": (1, 2)}


@pytest.mark.parametrize("held", ["TXY layer", "dataset", "converted TXY"])
def test_a_tick_isnt_for_more_or_other_files_gone_of_one_thing_cached(tmp_path: Path, held: str) -> None:
    """A TXY layer, a dataset or a folder of converted TXY goes whole: the list said one of its files was gone, and by the
    answer it is another, or both."""
    archive = Archive(tmp_path, "run")
    folder, action = archive.folders["run"], {"TXY layer": "clear_txy", "dataset": "clear_legacy"}.get(
        held, "clear_converted_txy")
    names = ["d1.txt", "d2.txt"] if held == "converted TXY" else ["d_txy_forc1.txt", "d_txy_forc2.txt"]
    if held == "dataset":
        load_in(archive, {"directory": os.path.join(os.path.dirname(archive.options["directory"]), "store-v3")})
    elif held == "converted TXY":
        convert(archive, "run")
    for first, then in ((names[:1], names[1:]), (names[:1], names)):
        for name in first:
            os.rename(folder / name, tmp_path / name)
        [run] = question(clear(archive, action))["runs"]
        assert run["missing"] == 1
        for name in names:
            if name in then and name not in first:
                os.rename(folder / name, tmp_path / name)
            elif name in first and name not in then:
                os.rename(tmp_path / name, folder / name)
        events = clear(archive, action, answered=1, delete=[run["token"]])
        assert "removed" not in kinds(events) or held != "dataset"
        assert question(events) if held == "dataset" else result(events)["kept_gone"] == 1
        for name in names:
            if (tmp_path / name).exists():
                os.rename(tmp_path / name, folder / name)
    assert archive.held() == {"run": (1, 2)}


@pytest.mark.parametrize("newer", ["before", "list open", "as it goes"])
def test_a_clear_for_dont_cache_ends_once_the_user_chose_otherwise(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newer: str) -> None:
    from helab.io_ops.clearing import Batches
    archive = Archive(tmp_path, "run")
    path = str(archive.folders["run"])

    def choose(no_cache: bool, set_at: float) -> None:
        with opened(archive.options, archive.drive) as store:
            store.set_prefs(path, no_cache, False, set_at)
    choose(True, 10.0)
    params: dict[str, Any] = {"paths": [path], "chosen_at": 10.0}
    flush = Batches.flush
    if newer == "before":
        choose(False, 20.0)
    elif newer == "list open":
        (archive.folders["run"] / "d1.txt").unlink()
        [run] = question(clear(archive, "clear_folder", **params))["runs"]
        params.update(answered=1, delete=[run["token"]])
        choose(False, 20.0)
    else:
        def late(batches: Batches) -> None:
            choose(True, 20.0)  # (Chosen again, this time keeping what is cached.)
            flush(batches)
        monkeypatch.setattr(Batches, "flush", late)
    events = clear(archive, "clear_folder", **params)
    assert result(events)["bytes"] == 0 and "removed" not in kinds(events) and archive.held() == {"run": (1, 2)}
    monkeypatch.setattr(Batches, "flush", flush)
    choose(True, 30.0)
    clear(archive, "clear_folder", **{**params, "chosen_at": 30.0})
    assert archive.held() == {"run": (0, 0)}


def test_a_run_archived_while_the_list_was_open_is_kept(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "archived", "there")
    archive_away(archive, "archived")
    [run] = question(clear(archive, "clear"))["runs"]
    archive_away(archive, "there")
    kept = result(clear(archive, "clear", answered=1, delete=[run["token"]]))
    assert kept["kept_gone"] == 1 and archive.held() == {"archived": (0, 0), "there": (1, 2)}


def test_it_comes_back_when_the_run_does(tmp_path: Path) -> None:
    """Marked as an only copy by the first look, unmarked by the next: the folder was put back."""
    archive = Archive(tmp_path, "run")
    archived = archive_away(archive, "run")
    question(clear(archive, "clear"))
    shutil.move(archived, archive.drive / "run")
    assert result(clear(archive, "clear"))["kept_gone"] == 0 and archive.held() == {"run": (0, 0)}


# Between the look and the removal

def new_run_in_its_place(archive: Archive, name: str) -> None:
    source = data_folder(archive.drive / name)
    for shot in (1, 2):
        (source / f"d_txy_forc{shot}.txt").write_text("9,9,9\n")
        write_raw(source, shot, b"5,1\r\n")


def test_a_listing_that_only_saw_files_there_vouches_for_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every load marks its folder's layers seen when files of those shots are there, whatever is in them. A load during
    the Clear, before or after its look, can't stand in for that look: the files are another run's."""
    archive = Archive(tmp_path, "run")
    archive_away(archive, "run")
    new_run_in_its_place(archive, "run")
    remove = CacheStore.remove_held

    def seen(store: CacheStore) -> None:
        there = {1: (0, 0), 2: (0, 0)}
        store.mark_txy_seen(str(archive.folders["run"]), {"raw": there, "matlab": there}, time.time() + 60)

    def load_first(store: CacheStore, *args: Any) -> Any:
        seen(store)
        return remove(store, *args)
    with opened(archive.options, archive.drive) as store:
        seen(store)
    assert question(clear(archive, "clear_txy"))["runs"][0]["why"] == "changed"
    monkeypatch.setattr(CacheStore, "remove_held", load_first)
    assert result(clear(archive, "clear_txy", answered=1, delete=[]))["kept_away"] == 1
    assert archive.held() == {"run": (1, 2)}
    assert archive.purge("txy")["kept_away"] == 1 and archive.held() == {"run": (1, 2)}


@pytest.mark.parametrize("action", ["clear", "purge", "trim"])
def test_a_run_archived_during_a_pause_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    """Background work can be paused for hours, e.g. to archive runs: what was looked at before is looked at again."""
    from helab.io_ops import infra, looking
    archive = Archive(tmp_path, "first", "second")
    looked: list[str] = []
    look = looking.Looker.look

    def pausing(looker: looking.Looker, key: str) -> looking.Found:
        found = look(looker, key)
        looked.append(key)
        if len(set(looked)) == 2 and (archive.drive / "first").exists():
            archive_away(archive, "first")  # (Both were looked at, and nothing has gone yet.)
            looker._at = {at: (steady - 3600, wall - 3600) for at, (steady, wall) in looker._at.items()}
        return found
    monkeypatch.setattr(looking.Looker, "look", pausing)
    monkeypatch.setattr(infra.Pause, "checkpoint", lambda send: None)
    if action == "purge":
        assert archive.purge("all")["kept_gone"] == 1
    elif action == "trim":
        clear(archive, "trim", budget=1, budget_set_at=time.time())
    else:
        assert result(clear(archive, "clear"))["kept_gone"] == 1
    assert archive.held() == {"first": (1, 2), "second": (0, 0)}


def test_a_ticked_run_that_loses_more_files_during_a_pause_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.io_ops.clearing import Batches
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d1.txt").unlink()
    [run] = question(clear(archive, "clear_raw"))["runs"]
    flush = Batches.flush

    def paused(batches: Batches) -> None:
        (archive.folders["run"] / "d2.txt").unlink(missing_ok=True)
        batches.looker._at = {key: (steady - 3600, wall - 3600) for key, (steady, wall) in batches.looker._at.items()}
        flush(batches)
    monkeypatch.setattr(Batches, "flush", paused)
    assert result(clear(archive, "clear_raw", answered=1, delete=[run["token"]]))["kept_gone"] == 1
    assert archive.held() == {"run": (1, 2)}


class Clock:
    """``looking``'s clocks, which a pause can put forward."""
    ahead = 0.0

    def time(self) -> float:
        return time.time() + self.ahead

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    from helab.io_ops import looking
    clock = Clock()
    monkeypatch.setattr(looking, "time", clock)
    return clock


@pytest.mark.parametrize("minutes", [5, 60])
@pytest.mark.parametrize("action", ["clear", "purge", "trim", "clear_converted_txy", "clear_legacy"])
def test_a_run_archived_during_a_pause_in_the_middle_of_its_listing_is_kept(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, action: str, minutes: int) -> None:
    """All its files were seen, then the listing was paused: what it saw is as old as the pause is long."""
    from helab.io_ops import infra, looking
    archive = Archive(tmp_path, "run")
    older = {"directory": os.path.join(os.path.dirname(archive.options["directory"]), "store-v3")}
    if action == "clear_legacy":
        load_in(archive, older)
    converted = convert(archive, "run") if action == "clear_converted_txy" else ""
    seen: list[str] = []
    stat = infra._entry_stat

    def entry_stat(entry: Any, reason: str) -> os.stat_result:
        seen.append(entry.name)
        return stat(entry, reason)

    def paused(send: Any) -> None:
        if len(seen) == 4 and (archive.drive / "run").exists():
            archive_away(archive, "run")
            clock.ahead += minutes * 60
    monkeypatch.setattr(looking, "_entry_stat", entry_stat)
    monkeypatch.setattr(infra.Pause, "checkpoint", paused)
    if action == "purge":
        assert archive.purge("all")["kept_gone"] == 1
    elif action == "trim":
        clear(archive, "trim", budget=1, budget_set_at=time.time())
    elif action == "clear_legacy":
        [run] = question(clear(archive, action))["runs"]
        assert run["why"] == "gone" and os.path.isdir(older["directory"])
    else:
        # (The question's look may be the one that was paused; the answer's own look finds out.)
        events = clear(archive, action)
        assert "clear_question" in kinds(events) or result(events)["kept_gone"] == 1
    assert archive.held() == {"run": (1, 2)} and (not converted or txy_in(converted) == 2)


def test_a_tick_doesnt_hold_for_files_gone_between_the_look_and_the_removal(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    from helab.io_ops.clearing import Batches
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d1.txt").unlink()
    [run] = question(clear(archive, "clear_raw"))["runs"]
    take = Batches.take

    def slow(batches: Batches, held: Any) -> None:
        (archive.folders["run"] / "d2.txt").unlink(missing_ok=True)
        clock.ahead += 3600  # (The computer slept.)
        take(batches, held)
    monkeypatch.setattr(Batches, "take", slow)
    assert result(clear(archive, "clear_raw", answered=1, delete=[run["token"]]))["kept_gone"] == 1
    assert archive.held() == {"run": (1, 2)}


@pytest.mark.parametrize("action", ["clear", "purge", "trim", "trim plan"])
def test_looking_again_at_one_folder_doesnt_make_do_with_an_old_look_at_another(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, action: str) -> None:
    from helab.io_ops.looking import Looker
    archive = Archive(tmp_path, "first", "second")
    listed: list[str] = []
    listing = Looker._list

    def slow(looker: Looker, key: str) -> Any:
        listed.append(key)
        if len(listed) == 4:  # (Looking again at the second, once the first was: paused once more.)
            archive_away(archive, "first")
            clock.ahead += 3600
        found = listing(looker, key)
        if len(listed) == 2:
            clock.ahead += 3600
        return found
    monkeypatch.setattr(Looker, "_list", slow)
    if action == "purge":
        archive.purge("all")
    elif action == "clear":
        clear(archive, "clear")
    else:
        plan = {"plan": ["everything"], "shown": []} if action == "trim plan" else {}
        clear(archive, "trim", budget=1, budget_set_at=time.time(), **plan)
    assert archive.held()["first"] == (1, 2)


def test_a_clear_interrupted_at_every_look_removes_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    from helab.io_ops.looking import Looker
    archive = Archive(tmp_path, "run")
    listing = Looker._list

    def slow(looker: Looker, key: str) -> Any:
        found = listing(looker, key)
        clock.ahead += 3600
        return found
    monkeypatch.setattr(Looker, "_list", slow)
    assert result(clear(archive, "clear"))["kept_away"] == 1
    with pytest.raises(ValueError, match="interrupted"):
        clear(archive, "trim", budget=1, budget_set_at=time.time())
    assert archive.held() == {"run": (1, 2)}


def test_a_folder_that_takes_long_to_list_can_still_be_cleared(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    """Thousands of files on a slow share: its modification time says nothing was added or removed since."""
    from helab.io_ops.looking import Looker
    archive = Archive(tmp_path, "run", "other")
    listing = Looker._list

    def slow(looker: Looker, key: str) -> Any:
        found = listing(looker, key)
        clock.ahead += 90
        return found
    monkeypatch.setattr(Looker, "_list", slow)
    assert result(clear(archive, "clear"))["kept_away"] == 0 and archive.held() == {"run": (0, 0), "other": (0, 0)}


def test_a_look_that_is_too_old_once_the_store_is_free_removes_nothing(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    with opened(archive.options, archive.drive) as store:
        [key] = store.cached_folders(PURGE_KINDS)
        held = store.held(key, PURGE_KINDS)
        assert held is not None
        there = [item.id for item in held.items]
        store.remove_held([(held, True)], fresh=lambda key: False)
        assert store.trim(1, look=Look([key], there, (time.monotonic() - 1, time.time() + 60))) is not None
        assert store.held(key, PURGE_KINDS) == held
        store.remove_held([(held, True)], fresh=lambda key: True)
        assert store.held(key, PURGE_KINDS) is None


def test_a_run_left_unticked_stays_even_if_its_drive_came_back(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "listed", "found")
    archived = archive_away(archive, "listed")
    [run] = question(clear(archive, "clear"))["runs"]
    shutil.move(archived, archive.drive / "listed")
    clear(archive, "clear", answered=1, delete=[], keep={run["key"]: run["why"]})
    assert archive.held() == {"listed": (1, 2), "found": (0, 0)}


def test_a_waiting_save_of_an_archived_run_is_kept_and_still_good(tmp_path: Path) -> None:
    """Its data is in no layer yet: a Clear lists it too, and kept, the user can still make room for it."""
    archive = Archive(tmp_path, "there")
    full, _ = waiting_save(archive)
    archive_away(archive, "new")
    [run] = question(clear(archive, "clear"))["runs"]
    assert run["path"] == str(archive.folders["new"]) and run["txy_shots"] == 2 and run["bytes"] > 0
    clear(archive, "clear", answered=1, delete=[], keep={run["key"]: run["why"]})
    assert archive.held()["there"] == (0, 0)
    adopted: list[Any] = []
    cache_admin(archive.options, "adopt", adopted.append, pending_id=full["pending_id"], budget=None)
    assert result(adopted)["adopted"] and archive.held()["new"] == (1, 0)
    [run] = question(clear(archive, "clear"))["runs"]
    clear(archive, "clear", answered=1, delete=[run["token"]])
    assert archive.held()["new"] == (0, 0)


def test_lowering_the_budget_without_a_plan_never_takes_a_folder_not_looked_at(tmp_path: Path) -> None:
    """The plan is made again in its removal: a folder that joined it since the look keeps its data."""
    archive = Archive(tmp_path, "run")
    with opened(archive.options, archive.drive) as store:
        store.trim(1, look=Look())
    assert archive.held() == {"run": (1, 2)}
    with opened(archive.options, archive.drive) as store:
        store.trim(1)  # (No look at all: by its marks, as the store's own tests do.)
    assert archive.held() == {"run": (0, 0)}


def test_a_layer_kept_is_still_shown_as_cached(tmp_path: Path) -> None:
    """The view that names a kept layer stays, so its data can be opened though the folder's other layer went."""
    archive = Archive(tmp_path, "run")
    path = str(archive.folders["run"])
    with opened(archive.options, archive.drive) as store:
        key = store._path_key(path)
        store._conn.execute("INSERT INTO txy_layers SELECT path, 'helab:x', tags, entries, shots, rows, ram_bytes, bytes, "
                            "precision, gone_at, seen_at, maker, job_seq, saved_at, last_used FROM txy_layers")
        with store.transaction():
            store._remove_txy_rows(" WHERE path = ? AND layer = 'helab:x'", (key,), time.time())
        assert store.folder_views(path) and store.read_dataset_infos([path])[path].found
        with store.transaction():
            store._remove_txy_rows(" WHERE path = ?", (key,), time.time())
        assert not store.folder_views(path)


# Make room and a lowered budget go by an exact plan

def test_a_lowered_budget_names_the_runs_it_would_take_the_last_copy_of(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "archived", "there")
    archive_away(archive, "archived")
    lowered = {"budget": 1, "budget_set_at": time.time()}
    plan = result(clear(archive, "trim", **lowered, plan_only=True))
    assert archive.held() == {"archived": (1, 2), "there": (1, 2)}
    [run] = plan["room"]["runs"]
    assert run["path"] == str(archive.folders["archived"]) and run["why"] == "gone"
    # Without the run shown, nothing goes.
    clear(archive, "trim", **lowered, plan=plan["items"])
    assert archive.held()["archived"] == (1, 2)
    clear(archive, "trim", **lowered, plan=plan["items"], shown=[run["token"]])
    assert archive.held() == {"archived": (0, 0), "there": (0, 0)}


def test_a_lowered_budget_without_a_plan_takes_only_what_was_found(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "archived", "there")
    archive_away(archive, "archived")
    clear(archive, "trim", budget=1, budget_set_at=time.time())
    assert archive.held() == {"archived": (1, 2), "there": (0, 0)}


def waiting_save(archive: Archive) -> tuple[dict[str, Any], int]:
    """A load of a new run whose save doesn't fit unless other folders' data goes: its event, and the budget."""
    with opened(archive.options, archive.drive) as store:
        budget = store.measure_usage().bytes
    source = data_folder(archive.drive / "new")
    archive.folders["new"] = source
    events = run_load(source, archive.tmp_path, {**archive.options, "budget": budget, "budget_set_at": time.time()})
    [full] = [event for event in events if event["kind"] == "cache_full"]
    return full, budget


def test_make_room_looks_and_asks_again_naming_the_run(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "archived")
    archive_away(archive, "archived")
    full, budget = waiting_save(archive)
    asked = {"pending_id": full["pending_id"], "budget": budget, "make_room": True}
    again = result(clear(archive, "adopt", **asked, room_paths=plan_items(full["room"])))
    assert not again["adopted"] and archive.held()["archived"] == (1, 2)
    [run] = again["room"]["runs"]
    assert run["path"] == str(archive.folders["archived"]) and run["why"] == "gone"
    # A plan that names it, from a question that didn't show the run: still nothing.
    named = plan_items(again["room"])
    assert not result(clear(archive, "adopt", **asked, room_paths=named))["adopted"]
    assert archive.held()["archived"] == (1, 2)
    done = result(clear(archive, "adopt", **asked, room_paths=named, shown=[run["token"]]))
    assert done["adopted"] and archive.held()["archived"] != (1, 2)


def test_make_room_whose_files_are_there_goes_at_once(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "there")
    full, budget = waiting_save(archive)
    done = result(clear(archive, "adopt", pending_id=full["pending_id"], budget=budget, make_room=True,
                        room_paths=plan_items(full["room"])))
    assert done["adopted"] and archive.held()["there"] != (1, 2)


def plan_items(room: dict[str, Any]) -> list[str]:
    from helab.views.CacheDialogs import room_items
    return room_items(room)


# HeLab's converted TXY

def convert(archive: Archive, name: str) -> str:
    """HeLab's TXY of a run's shots in the cache folder, recorded with the raw files they were made from."""
    base = os.path.dirname(archive.options["directory"])
    with opened(archive.options, archive.drive) as store:
        key = store._path_key(str(archive.folders[name]))
    folder = folder_for(base, key)
    os.makedirs(folder)
    index = open_index(os.path.dirname(folder), write=True)
    try:
        for shot in (1, 2):
            raw = (archive.folders[name] / f"d{shot}.txt").stat()
            entry = replace(provenance(shot, "m19v1", "cache", 100), raw_size=raw.st_size,
                            raw_mtime_ns=raw.st_mtime_ns)
            Path(folder, entry.txy_name).write_bytes(b"t" * 100)
            index.record(os.path.basename(folder), key, str(archive.folders[name]), entry, 500.0)
    finally:
        index.close()
    return folder


def txy_in(folder: str) -> int:
    return len([name for name in os.listdir(folder) if name.endswith(".txt")]) if os.path.isdir(folder) else 0


@pytest.mark.parametrize("one_folder", [False, True])
def test_converted_txy_of_an_archived_run_are_asked_about(tmp_path: Path, one_folder: bool) -> None:
    archive = Archive(tmp_path, "archived", "there")
    folders = {name: convert(archive, name) for name in ("archived", "there")}
    archive_away(archive, "archived")
    params: dict[str, Any] = {"path": str(archive.folders["archived"])} if one_folder else {}
    asked = question(clear(archive, "clear_converted_txy", **params))
    [run] = asked["runs"]
    assert (run["why"], run["converted_shots"], run["missing"]) == ("gone", 2, 2) and asked["folders"] == (not one_folder)
    assert run["path"] == str(archive.folders["archived"])
    assert {name: txy_in(folder) for name, folder in folders.items()} == {"archived": 2, "there": 2}
    assert result(clear(archive, "clear_converted_txy", **params, answered=1, delete=[]))["kept_gone"] == 1
    assert {name: txy_in(folder) for name, folder in folders.items()} == {"archived": 2, "there": 2 * one_folder}
    clear(archive, "clear_converted_txy", **params, answered=1, delete=[run["token"]])
    assert txy_in(folders["archived"]) == 0


def test_converted_txy_whose_raw_file_changed_are_kept(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    folder = convert(archive, "run")
    write_raw(archive.folders["run"], 1, b"5,1\r\n5,2\r\n")
    [run] = question(clear(archive, "clear_converted_txy"))["runs"]
    assert (run["why"], run["changed"], run["missing"]) == ("changed", 1, 0) and txy_in(folder) == 2
    (archive.folders["run"] / "d2.txt").unlink()  # (More than the list said.)
    assert result(clear(archive, "clear_converted_txy", answered=1, delete=[run["token"]]))["kept_gone"] == 1
    assert txy_in(folder) == 2


def test_converted_txy_with_no_record_of_its_raw_file_are_asked_about(tmp_path: Path) -> None:
    """Older builds' names, or an index made again after damage: a raw file of that shot may be another run's."""
    archive = Archive(tmp_path, "run")
    folder = convert(archive, "run")
    Path(folder, "d_txy_helab_1.txt").write_bytes(b"t" * 100)
    [run] = question(clear(archive, "clear_converted_txy"))["runs"]
    assert run["why"] == "away" and "no record of which raw files" in run["detail"] and txy_in(folder) == 3


def test_a_folder_of_converted_txy_that_cant_be_read_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = Archive(tmp_path, "run")
    folder = convert(archive, "run")
    with monkeypatch.context() as patched:
        patched.setattr("helab.io_ops.helab_txy._cleared", lambda *_: (_ for _ in ()).throw(OSError(5, "I/O error")))
        [run] = question(clear(archive, "clear_converted_txy"))["runs"]
    assert run["why"] == "away" and "I/O error" in run["detail"] and txy_in(folder) == 2


# An older HeLab's cache

def load_in(archive: Archive, options: dict[str, Any]) -> None:
    """Every run loaded into another store too, which has seen the data root."""
    from helab.io_ops.browse import list_folder
    list_folder(str(archive.drive), lambda event: None, options)
    for source in archive.folders.values():
        assert any(event["kind"] == "cache_saved" for event in run_load(source, archive.tmp_path, options))


def test_an_older_cache_goes_as_a_whole_and_only_with_every_run_shown(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "archived", "there")
    older = {"directory": os.path.join(os.path.dirname(archive.options["directory"]), "store-v3")}
    load_in(archive, older)
    archive_away(archive, "archived")
    asked = question(clear(archive, "clear_legacy"))
    [run] = asked["runs"]
    assert asked["whole"] and run["path"] == str(archive.folders["archived"]) and run["txy_shots"] == 2
    assert os.path.isdir(older["directory"])
    archive_away(archive, "there")  # (Meanwhile: a run the user wasn't shown, so it is asked again.)
    assert len(question(clear(archive, "clear_legacy", answered=1, delete=[run["token"]]))["runs"]) == 2
    tokens = [run["token"] for run in question(clear(archive, "clear_legacy"))["runs"]]
    assert result(clear(archive, "clear_legacy", answered=1, delete=tokens))["bytes"] > 0
    assert not os.path.isdir(older["directory"])


def test_a_purge_of_store_v3s_cached_data_keeps_archived_runs_too(tmp_path: Path) -> None:
    from helab.io_ops.purge import cache_purge
    archive = Archive(tmp_path, "archived", "there")
    older = {"directory": str(tmp_path / "older" / "store-v3")}
    load_in(archive, older)
    archive_away(archive, "archived")
    events: list[Any] = []
    cache_purge(older, "datasets", time.time() + 3600, events.append)
    purged = result(events)
    assert purged["kept_gone"] == 1 and purged["removed"] == {"datasets": 1}


def test_every_clear_the_app_sends_is_one_the_helper_looks_for() -> None:
    from helab.utils.folder_cache import LOOKING_CLEARS, looks_first
    assert LOOKING_CLEARS | {"clear", "adopt"} == set(CLEARS)
    assert looks_first("clear", {}) and looks_first("clear", {"kinds": ["raw"]})
    assert not looks_first("clear", {"kinds": ["summaries", "listings"]})
    assert looks_first("adopt", {"make_room": True}) and not looks_first("adopt", {})
    assert not looks_first("clear_results", {}) and not looks_first("purge", {})

"""Pointing a run's cached data at the folder its files were moved to (``io_ops.repoint``): only for a match, checked
against the files there; anything else changes nothing and says what differs. Temp stores and folders only."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any

import numpy as np
import pytest

from helab.archive import records
from helab.io_ops import repoint as repointing, transfer
from helab.io_ops.events import RepointedRun
from helab.io_ops.repoint import cache_repoint, repoint
from helab.io_ops.save_held import save_held
from helab.utils.cache_store import PURGE_KINDS, CacheStore

from test_clears_look_first import clear, convert, question, result, txy_in, waiting_save
from test_convert_helab import write_raw as write_hits
from test_convert_on_read import HITS, asked, expected, shots_of
from test_only_copies import Archive, make_marker
from test_raw_fill import done, fill, write_raw
from test_raw_layers_store import entry as raw_entry
from test_txy_layers_store import part as txy_part, view as txy_view
from test_txy_loading import first, opened, run_load

pytestmark = pytest.mark.no_auto_data_root


def layout(store: CacheStore) -> dict[str, list[tuple[Any, ...]]]:
    """All the store says, but its write count: what "changes nothing" means (epochs of saves asked for included)."""
    tables = ("raw_layers", "txy_layers", "txy_segments", "txy_views", "datasets", "results", "folder_prefs",
              "convert_prefs", "folder_constants", "cache_policy", "txy_source_prefs", "folder_epochs", "retired_files")
    skip = {"raw_layers": ("seen_at", "gone_at"), "txy_layers": ("seen_at", "gone_at")}  # (A look marks these.)
    found = {}
    for table in tables:
        names = [str(row[1]) for row in store._conn.execute(f"PRAGMA table_info({table})")
                 if row[1] not in skip.get(table, ())]
        found[table] = sorted(store._conn.execute(f"SELECT {', '.join(names)} FROM {table}").fetchall(), key=repr)
    return found


def key_of(archive: Archive, path: Path) -> str:
    with opened(archive.options, archive.drive) as store:
        return store._path_key(str(path))


def move(archive: Archive, old: Path | str, new: Path, **options: Any) -> list[RepointedRun]:
    with opened(archive.options, archive.drive) as store:
        return repoint(store, str(old), str(new), lambda event: None, **options).runs


def run_moved(archive: Archive, name: str, to: str) -> Path:
    """The run folder (``<name>/data/run``) of a finished run, moved whole; where it is now."""
    target = archive.drive / to / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(archive.drive / name, target)
    return target / "data" / "run"


def cached(archive: Archive, folder: Path) -> tuple[int, int, int]:
    """The TXY shots, raw layers and views the store has of a folder."""
    with opened(archive.options, archive.drive) as store:
        layers = store.txy_layers(str(folder)).value or {}
        return (sum(len(layer.entries) for layer in layers.values()), len(store.raw_rows(str(folder)).value or {}),
                len(store.folder_views(str(folder))))


def test_a_moved_runs_cache_follows_it_and_a_load_reads_nothing_again(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run", "other")
    old = archive.folders["run"]
    new = run_moved(archive, "run", "2026 archive")
    with opened(archive.options, archive.drive) as store:
        store.set_prefs(str(old), False, True, 5.0)
        store.set_constants(str(old), {"trap_axial": 40.0}, 5.0)
        store.set_cache_policy(str(old), "raw", 5.0)
    [run] = move(archive, old, new)
    assert (run["outcome"], run["matched"], run["differ"], run["raw_shots"], run["txy_shots"]) == ("moved", 4, 0, 2, 2)
    assert run["path"] == str(old) and run["new"] == str(new) and run["bytes"] > 0
    assert cached(archive, old) == (0, 0, 0) and cached(archive, new) == (2, 2, 1)
    assert cached(archive, archive.folders["other"]) == (2, 2, 1)
    with opened(archive.options, archive.drive) as store:
        for path, there in ((old, False), (new, True)):
            assert bool((store.read_prefs([str(path)])[str(path)].value or {}).get("no_auto_load")) is there
            assert bool(store.read_constants([str(path)])[str(path)].value) is there
            assert (store.policy_of(str(path)) == "raw") is there
        store.set_cache_policy(str(new), "", 6.0)
    loaded = first(run_load(new, tmp_path, archive.options), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0
    assert result(clear(archive, "clear"))["kept_gone"] == 0  # (Its files are found where it is now.)


def test_a_runs_key_is_enough_and_the_old_drive_need_not_be_there(tmp_path: Path) -> None:
    """The run went to another drive, and the one it came from isn't connected any more."""
    archive = Archive(tmp_path, "run")
    key = key_of(archive, archive.folders["run"])
    other = tmp_path / "archive drive"
    other.mkdir()
    make_marker(other, archive.options)
    shutil.copytree(archive.folders["run"], other / "run_7")
    archive.drive.rename(tmp_path / "unplugged")
    events: list[Any] = []
    cache_repoint(archive.options, key, str(other / "run_7"), events.append)
    [done] = [event for event in events if event["kind"] == "repointed"]
    assert [run["outcome"] for run in done["runs"]] == ["moved"] and done["usage"] > 0
    assert {kind for event in events if event["kind"] == "removed" for kind in event["kinds"]} >= {
        "datasets", "raw", "txy", "results"}
    with opened(archive.options, other) as store:
        assert len(store.raw_rows(str(other / "run_7")).value or {}) == 2


def _delete(new: Path) -> None:
    (new / "d2.txt").unlink()


def _longer(new: Path) -> None:
    write_raw(new, 1, b"5,1\r\n5,2\r\n5,3\r\n")


def _same_size(new: Path) -> None:
    """Another run's file: as long, with other pulses, and even dated the same."""
    before = (new / "d1.txt").stat()
    data = (new / "d1.txt").read_bytes()
    (new / "d1.txt").write_bytes(data[:-3] + (b"9" if data[-3:-2] != b"9" else b"8") + data[-2:])
    os.utime(new / "d1.txt", ns=(before.st_atime_ns, before.st_mtime_ns))


def _other_txy(new: Path) -> None:
    text = (new / "d_txy_forc2.txt").read_text()
    (new / "d_txy_forc2.txt").write_text(text.replace("2.1", "2.7"))


def _no_txy(new: Path) -> None:
    (new / "d_txy_forc1.txt").unlink()


@pytest.mark.parametrize(("change", "name", "why"), [
    (_delete, "d2.txt", "missing"), (_longer, "d1.txt", "size"), (_same_size, "d1.txt", "contents"),
    (_other_txy, "d_txy_forc2.txt", "contents"), (_no_txy, "d_txy_forc1.txt", "missing")])
def test_one_file_that_differs_and_nothing_changes(tmp_path: Path, change: Any, name: str, why: str) -> None:
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    change(new)
    with opened(archive.options, archive.drive) as store:
        before = layout(store)
    [run] = move(archive, archive.folders["run"], new)
    assert (run["outcome"], run["reason"], run["matched"], run["differ"]) == ("refused", "differs", 3, 1)
    assert run["files"] == [{"name": name, "why": why}]
    with opened(archive.options, archive.drive) as store:
        assert layout(store) == before


def test_files_whose_times_the_copy_lost_match_by_their_contents(tmp_path: Path) -> None:
    """Drives store times more or less finely, and some copies set them to now."""
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    at = int(time.time() - 300) * 10**9
    for file in new.iterdir():
        os.utime(file, ns=(at, at))
    [run] = move(archive, archive.folders["run"], new)
    assert run["outcome"] == "moved" and cached(archive, new) == (2, 2, 1)
    loaded = first(run_load(new, tmp_path, archive.options), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0
    assert [entry[2] for entry in loaded["fingerprint"]] == [at, at]
    assert result(clear(archive, "clear"))["kept_gone"] == 0


def test_a_file_whose_time_differs_and_nothing_says_what_it_held_is_no_match(tmp_path: Path) -> None:
    """HeLab's TXY rows made from a raw file whose pulses (with their checksum) aren't cached."""
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    with opened(archive.options, archive.drive) as store:
        entries = [[shot, (new / f"d{shot}.txt").stat().st_size, (new / f"d{shot}.txt").stat().st_mtime_ns, "raw", 0, 2, 0, 1]
                   for shot in (1, 2)]
        store._conn.execute("UPDATE txy_layers SET layer = 'helab:x', entries = ?", (json.dumps(entries),))
        store._conn.execute("UPDATE txy_segments SET layer = 'helab:x'")
        store._conn.execute("DELETE FROM raw_layers WHERE shot = 1")
    then = time.time() - 300
    for shot in (1, 2):
        os.utime(new / f"d{shot}.txt", (then, then))
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "differs" and run["files"] == [{"name": "d1.txt", "why": "unknown"}] and run["matched"] == 1


def test_a_run_still_in_its_old_folder_moves_only_if_asked_for(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    copy = archive.drive / "copy"
    shutil.copytree(archive.folders["run"], copy)
    [run] = move(archive, archive.folders["run"], copy)
    assert run["reason"] == "original_there" and cached(archive, archive.folders["run"]) == (2, 2, 1)
    [run] = move(archive, archive.folders["run"], copy, original=True)
    assert run["outcome"] == "moved" and cached(archive, copy) == (2, 2, 1)
    assert cached(archive, archive.folders["run"]) == (0, 0, 0)


@pytest.mark.parametrize("changed", [None, "d1.txt", "d_txy_forc2.txt"])
def test_the_cache_of_a_run_packed_into_a_zip_follows_it_there(tmp_path: Path, changed: str | None) -> None:
    """Its files are read from the zip to be compared: contents that differ, even with the size and date the same, are no match."""
    archive = Archive(tmp_path, "run")
    old, zipped = archive.folders["run"], archive.drive / "run.zip"
    if changed:  # (Packed from other contents than HeLab cached.)
        file = old / changed
        was, content = file.stat(), file.read_bytes()
        file.write_bytes(content.replace(b"2.1", b"2.7") if "txy" in changed else content[:-3] + b"7" + content[-2:])
        assert file.read_bytes() != content and file.stat().st_size == was.st_size
        os.utime(file, ns=(was.st_atime_ns, was.st_mtime_ns))
    record = records.new("pack", str(old), str(zipped), {"compression": "deflate:1", "kinds": ["raw", "txy", "helab_txy", "other"]})
    transfer.run(record, str(tmp_path / "app"), lambda event: None)
    [run] = move(archive, old, zipped, original=True)
    if changed:
        assert run["reason"] == "differs" and run["files"] == [{"name": changed, "why": "contents"}]
        assert cached(archive, old) == (2, 2, 1)
        return
    assert (run["outcome"], run["matched"], run["differ"]) == ("moved", 4, 0) and cached(archive, zipped) == (2, 2, 1)
    loaded = first(run_load(zipped, tmp_path, archive.options), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0


def test_what_the_new_folder_already_has_stays(tmp_path: Path) -> None:
    """HeLab loaded the run where it is now before anyone pointed its old cache there."""
    archive = Archive(tmp_path, "run")
    old = archive.folders["run"]
    new = run_moved(archive, "run", "archive")
    run_load(new, tmp_path, archive.options)
    with opened(archive.options, archive.drive) as store:
        kept = {layer: row.segments for layer, row in (store.txy_layers(str(new)).value or {}).items()}
        store.set_prefs(str(old), True, False, 9.0)
        store.set_prefs(str(new), False, True, 5.0)
        done = repoint(store, str(old), str(new), lambda event: None)
    [run] = done.runs
    assert run["outcome"] == "moved" and cached(archive, new) == (2, 2, 1) and cached(archive, old) == (0, 0, 0)
    assert done.settings_left == [[str(new), "folder flags"]]
    with opened(archive.options, archive.drive) as store:
        assert {layer: row.segments for layer, row in (store.txy_layers(str(new)).value or {}).items()} == kept
        prefs = {path: read.value or {} for path, read in store.read_prefs([str(old), str(new)]).items()}
        assert prefs[str(new)]["no_auto_load"] and not prefs[str(new)]["no_cache"]
        assert prefs[str(old)]["no_cache"]  # (Neither choice was removed.)


@pytest.mark.parametrize("cleared", [True, False], ids=["cleared there", "others there"])
def test_no_folder_constants_are_lost(tmp_path: Path, cleared: bool) -> None:
    archive = Archive(tmp_path, "day/a")
    day, new = archive.drive / "day", archive.drive / "archived day"
    shutil.move(day, new)
    there = {} if cleared else {"trap_axial": 45.0}
    with opened(archive.options, archive.drive) as store:
        for path in (day, day / "a" / "data" / "run"):
            store.set_constants(str(path), {"trap_axial": 40.0}, 5.0)
        for path in (new, new / "a" / "data" / "run"):
            store.set_constants(str(path), {"trap_axial": 1.0}, 6.0)
            store.set_constants(str(path), there, 7.0)
        done = repoint(store, str(day), str(new), lambda event: None)
        assert done.runs[0]["outcome"] == "moved"
        for before, after in ((day, new), (day / "a" / "data" / "run", new / "a" / "data" / "run")):
            values = [(store.read_constants([str(path)])[str(path)].value or {}).get("values") for path in (before, after)]
            assert values == ([None, {"trap_axial": 40.0}] if cleared else [{"trap_axial": 40.0}, there])
        assert len(done.settings_left) == (0 if cleared else 2)


def test_a_new_folder_set_to_dont_cache_gets_nothing(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    with opened(archive.options, archive.drive) as store:
        store.set_prefs(str(new), True, False, 5.0)
    [run] = move(archive, archive.folders["run"], new)
    assert (run["outcome"], run["reason"]) == ("refused", "no_cache") and cached(archive, new) == (0, 0, 0)
    assert cached(archive, archive.folders["run"]) == (2, 2, 1)


def test_a_layer_whose_view_the_new_folder_doesnt_take_isnt_passed_off_as_this_readers(tmp_path: Path) -> None:
    """The new folder's view, of HeLab's TXY, has as many shots and stays; the old one's MATLAB layer is an older reader's."""
    archive = Archive(tmp_path, "run")
    old, new = archive.folders["run"], archive.drive / "archive"
    new.mkdir()
    for name in ("d1.txt", "d2.txt"):
        shutil.copy2(old / name, new / name)
    with opened(archive.options, archive.drive) as store:
        [(source, tag, info)] = store._conn.execute("SELECT source, tag, info FROM txy_views").fetchall()
        store._conn.execute("UPDATE txy_views SET info = ?", (json.dumps(
            {name: value for name, value in json.loads(info).items() if name != "txy_reader"}),))
        stats = {shot: (new / f"d{shot}.txt").stat() for shot in (1, 2)}
        layer = txy_part(store, "helab:abc", {1: 3, 2: 3}, kind="raw")
        layer = replace(layer, shots=tuple(replace(shot, size=stats[shot.shot].st_size, mtime_ns=stats[shot.shot].st_mtime_ns)
                                           for shot in layer.shots))
        view: Any = {**txy_view({1: 3, 2: 3}, "helab:abc"), "info": json.loads(info)}
        store.save_txy(str(new), str(source), str(tag), [layer], view, store.start_txy_job(str(new)))
    for name in ("d_txy_forc1.txt", "d_txy_forc2.txt"):
        shutil.copy2(old / name, new / name)
    shutil.rmtree(old)
    [run] = move(archive, old, new)
    assert run["outcome"] == "moved"

    def entries() -> str:
        with opened(archive.options, archive.drive) as store:
            return str(store._conn.execute("SELECT entries FROM txy_layers WHERE layer = 'matlab'").fetchone()[0])
    before = entries()
    run_load(new, tmp_path, archive.options)
    assert entries() != before  # (Read again, and saved in its place.)


def test_a_new_folder_with_a_cache_of_other_files_is_refused(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run", "other")
    new = archive.folders["other"]
    for file in new.iterdir():
        file.unlink()
    for file in archive.folders["run"].iterdir():
        shutil.move(file, new / file.name)
    os.utime(new / "d1.txt", (1.0, 1.0))
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "occupied" and archive.held() == {"run": (1, 2), "other": (1, 2)}


def test_other_refusals_say_why(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    old = archive.folders["run"]
    assert move(archive, old, old)[0]["reason"] == "same"
    assert move(archive, old, archive.drive / "nowhere")[0]["reason"] == "not_there"
    assert move(archive, archive.drive / "never loaded", archive.drive)[0]["reason"] == "nothing"
    outside = tmp_path / "no root"
    shutil.copytree(old, outside)
    assert move(archive, old, outside)[0]["reason"] == "no_root"
    waiting_save(archive)
    new = run_moved(archive, "new", "archive")
    assert move(archive, archive.folders["new"], new)[0]["reason"] == "waiting"


def test_a_save_during_the_check_moves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    compare = repointing._Mover._compare

    def meanwhile(mover: Any, *args: Any) -> Any:
        found = compare(mover, *args)
        with opened(archive.options, archive.drive) as store:
            store._conn.execute("DELETE FROM raw_layers WHERE shot = 2")
        return found
    monkeypatch.setattr(repointing._Mover, "_compare", meanwhile)
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "changed" and cached(archive, archive.folders["run"]) == (2, 1, 1)
    assert cached(archive, new) == (0, 0, 0)


def test_a_day_of_runs_moves_run_by_run_with_the_days_settings(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "day/a", "day/b", "day/c")
    for name in "abc":
        archive.folders[name] = archive.folders.pop(f"day/{name}")
    with opened(archive.options, archive.drive) as store:
        store.set_constants(str(archive.drive / "day"), {"trap_axial": 40.0}, 5.0)
    shutil.move(archive.drive / "day", archive.drive / "archived day")
    new = archive.drive / "archived day"
    (new / "b" / "data" / "run" / "d1.txt").unlink()
    key = key_of(archive, archive.drive / "day")
    runs = {Path(run["path"]).parts[-3]: run for run in move(archive, key, new)}
    assert {name: run["outcome"] for name, run in runs.items()} == {"a": "moved", "b": "refused", "c": "moved"}
    with opened(archive.options, archive.drive) as store:
        assert store.settings_folders(key) == [key]  # (A run is left there.)
    assert runs["a"]["constants_above"] == [str(archive.drive / "day")]
    write = archive.folders["b"].parts[-3:]
    write_raw(new.joinpath(*write), 1, b"")
    shutil.rmtree(new.joinpath(*write))
    # With only the runs named: the rest isn't looked at.
    assert [run["path"] for run in move(archive, key, new, only=[key + "/b/data/run"])] == [str(archive.folders["b"])]


def test_one_run_that_cant_be_read_doesnt_stop_the_others(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "day/a", "day/b", "day/c")
    shutil.move(archive.drive / "day", archive.drive / "archived day")
    with opened(archive.options, archive.drive) as store:
        rows = store.txy_layers(str(archive.folders["day/b"])).value or {}
        os.unlink(store._store_file(rows["matlab"].segments[rows["matlab"].entries[1].seq][0]))
    runs = move(archive, archive.drive / "day", archive.drive / "archived day")
    assert [(run["outcome"], run["reason"]) for run in runs] == [("moved", ""), ("refused", "failed"), ("moved", "")]
    assert "segment" in runs[1]["detail"]


def test_the_days_constants_stay_with_a_day_that_is_still_there(tmp_path: Path) -> None:
    """They are inherited by the runs below: another run of that day needs them, and the folder the moved ones are in now
    may hold others. The outcome says which constants no longer apply."""
    archive = Archive(tmp_path, "day/a", "day/b")
    day, shared = archive.drive / "day", archive.drive / "2026"
    with opened(archive.options, archive.drive) as store:
        store.set_constants(str(day), {"trap_axial": 40.0}, 5.0)
        store.set_prefs(str(day), False, True, 5.0)
    shared.mkdir()
    shutil.move(day / "a", shared / "a")
    shutil.move(day / "b", shared / "b")
    (day / "never loaded").mkdir()
    for only in ([key_of(archive, archive.folders["day/a"])], None):
        [run] = move(archive, day, shared, only=only) if only else move(archive, day, shared)
        assert run["outcome"] == "moved" and run["constants_above"] == [str(day)]
        with opened(archive.options, archive.drive) as store:
            assert store.settings_folders(store._path_key(str(day))) and not store.settings_folders(
                store._path_key(str(shared)))


def test_a_run_set_to_dont_cache_keeps_its_flag_when_its_day_moves(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "day/a")
    (archive.drive / "day" / "secret").mkdir()
    with opened(archive.options, archive.drive) as store:
        store.set_prefs(str(archive.drive / "day" / "secret"), True, False, 5.0)
    new = archive.drive / "archived day"
    shutil.move(archive.drive / "day", new)
    with opened(archive.options, archive.drive) as store:
        done = repoint(store, str(archive.drive / "day"), str(new), lambda event: None)
        assert done.settings == [[str(archive.drive / "day" / "secret"), str(new / "secret")]]
        assert (store.read_prefs([str(new / "secret")])[str(new / "secret")].value or {})["no_cache"]


def test_shots_only_the_old_folder_has_join_those_of_the_new_one(tmp_path: Path) -> None:
    """HeLab loaded the new folder while the copy was still running, so it has the first shot alone."""
    archive = Archive(tmp_path, "run")
    old = archive.folders["run"]
    new = archive.drive / "archive"
    new.mkdir()
    for name in ("d1.txt", "d_txy_forc1.txt"):
        shutil.copy2(old / name, new / name)
    run_load(new, tmp_path, archive.options)
    assert cached(archive, new)[0] == 1
    for name in ("d2.txt", "d_txy_forc2.txt"):
        shutil.copy2(old / name, new / name)
    shutil.rmtree(old)
    [run] = move(archive, old, new)
    assert run["outcome"] == "moved" and cached(archive, new) == (2, 2, 1) and cached(archive, old) == (0, 0, 0)
    with opened(archive.options, archive.drive) as store:
        layer = (store.txy_layers(str(new)).value or {})["matlab"]
        assert len(layer.segments) == 2 and layer.bytes == sum(size for _, size in layer.segments.values())
        assert layer.rows == 4
        data = store.read_txy_shots(str(new), "matlab").value or {}
        assert {shot: float(rows[0][0]) for shot, rows in data.items()} == {1: 1.0, 2: 2.0}
        assert store.sweep().deleted_files >= 0
    loaded = first(run_load(new, tmp_path, archive.options), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0


@pytest.mark.parametrize("older", ["old folder", "new folder"])
def test_joined_shots_an_older_reader_made_are_read_again(tmp_path: Path, older: str) -> None:
    """The shots of a layer both folders have come from two caches: a view says which TXY reader made its data, so when
    those differ none of it passes for this reader's (a number cut at a NUL byte would stay)."""
    archive = Archive(tmp_path, "run")
    old, new = archive.folders["run"], archive.drive / "archive"
    new.mkdir()
    for name in ("d1.txt", "d_txy_forc1.txt"):
        shutil.copy2(old / name, new / name)
    run_load(new, tmp_path, archive.options)
    for name in ("d2.txt", "d_txy_forc2.txt"):
        shutil.copy2(old / name, new / name)
    with opened(archive.options, archive.drive) as store:
        key = store._path_key(str(old if older == "old folder" else new))
        (info,) = store._conn.execute("SELECT info FROM txy_views WHERE path = ?", (key,)).fetchone()
        store._conn.execute("UPDATE txy_views SET info = ? WHERE path = ?", (json.dumps(
            {name: value for name, value in json.loads(info).items() if name != "txy_reader"}), key))
    shutil.rmtree(old)
    [run] = move(archive, old, new)
    assert run["outcome"] == "moved"
    assert first(run_load(new, tmp_path, archive.options), "loaded")["load_counts"]["read"] == 2
    assert first(run_load(new, tmp_path, archive.options), "loaded")["load_counts"]["read"] == 0


def test_a_job_already_running_in_the_new_folder_doesnt_replace_what_moved(tmp_path: Path) -> None:
    """It may have read an earlier version of the files, before the copy was complete."""
    archive = Archive(tmp_path, "run")
    old = archive.folders["run"]
    new = run_moved(archive, "run", "archive")
    with opened(archive.options, archive.drive) as store:
        for _ in range(10):  # (Later jobs by their number than any of the old folder's.)
            store.start_raw_job(str(new))
        raw, txy = store.start_raw_job(str(new)), store.start_txy_job(str(new))
        [run] = repoint(store, str(old), str(new), lambda event: None).runs
        assert run["outcome"] == "moved"

        def held() -> list[Any]:
            return [store._conn.execute(f"SELECT {columns} FROM {table}").fetchall() for table, columns in (
                ("raw_layers", "shot, file, sha256, mtime_ns"), ("txy_layers", "layer, entries"),
                ("txy_segments", "seq, file, live_shots"), ("txy_views", "source, tag, fingerprint, info"))]
        before = held()
        saved = store.save_raw_batch(str(new), [raw_entry(store, 1)], raw)
        assert saved.refused == (1,) and not saved.saved
        [(source, tag)] = store._conn.execute("SELECT source, tag FROM txy_views").fetchall()
        store.save_txy(str(new), str(source), str(tag), [txy_part(store, "matlab", {1: 7})], txy_view({1: 7}), txy)
        assert held() == before
        again = store.start_raw_job(str(new))  # (One that starts now reads what is there now.)
        assert store.save_raw_batch(str(new), [raw_entry(store, 1)], again).saved == (1,)


@pytest.mark.parametrize("name", ["d2.txt", "d_txy_forc2.txt"])
@pytest.mark.parametrize("ahead", [-1.0, 3600.0], ids=["just written", "in the future"])
def test_a_file_that_may_still_be_being_written_moves_nothing_yet(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, ahead: float) -> None:
    from helab.io_ops import fingerprints
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    at = time.time() + ahead
    os.utime(new / name, (at, at))
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 5.0)
    reads: list[str] = []
    read = repointing._Mover._read

    def reading(mover: Any, path: str, *args: Any) -> Any:
        reads.append(path)
        return read(mover, path, *args)
    monkeypatch.setattr(repointing._Mover, "_read", reading)
    [run] = move(archive, archive.folders["run"], new)
    assert (run["outcome"], run["reason"]) == ("refused", "unsettled") and name in run["detail"] and not reads
    assert cached(archive, archive.folders["run"]) == (2, 2, 1)
    os.utime(new / name, (at - 7200, at - 7200))
    [run] = move(archive, archive.folders["run"], new)
    assert run["outcome"] == "moved"


def test_files_that_change_while_they_are_compared_move_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    compare = repointing._Mover._compare

    def changing(mover: Any, *args: Any) -> Any:
        match = compare(mover, *args)
        write_raw(new, 1, b"5,1\r\n5,2\r\n")
        return match
    monkeypatch.setattr(repointing._Mover, "_compare", changing)
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "changed" and cached(archive, archive.folders["run"]) == (2, 2, 1)


def test_pulses_and_txy_of_different_contents_are_no_match(tmp_path: Path) -> None:
    """The raw file was rewritten between its conversion and its caching, with the same size and time."""
    archive = Archive(tmp_path, "run")
    folder = convert(archive, "run")
    from helab.convert.provenance import open_index
    index = open_index(os.path.dirname(folder), write=True)
    index.conn.execute("UPDATE shots SET raw_sha256 = 'another'")
    [record] = [one for one in index.shots(os.path.basename(folder)).values() if one.shot == 1]
    index.close()
    with opened(archive.options, archive.drive) as store:
        entries = [[1, record.txy_size, record.txy_mtime_ns, "txy", 0, 2, 0, 1]]
        store._conn.execute("UPDATE txy_layers SET layer = 'helab:x', entries = ?", (json.dumps(entries),))
        store._conn.execute("UPDATE txy_segments SET layer = 'helab:x'")
    new = run_moved(archive, "run", "archive")
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "differs" and run["files"] == [{"name": "d1.txt", "why": "unknown"}]


def test_a_days_settings_go_with_its_last_run(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "day/a")
    with opened(archive.options, archive.drive) as store:
        store.set_constants(str(archive.drive / "day"), {"trap_axial": 40.0}, 5.0)
    shutil.move(archive.drive / "day", archive.drive / "archived day")
    assert [run["outcome"] for run in move(archive, archive.drive / "day", archive.drive / "archived day")] == ["moved"]
    with opened(archive.options, archive.drive) as store:
        read = store.read_constants([str(archive.drive / name) for name in ("day", "archived day")])
        assert [bool(item.value) for item in read.values()] == [False, True]


def test_after_one_folders_settings_moved_the_next_still_waits_for_its_runs(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "day/1/a", "day/3/c")
    day, new = archive.drive / "day", archive.drive / "archived day"
    (day / "0").mkdir()
    with opened(archive.options, archive.drive) as store:
        for name, at in (("0", 40.0), ("3", 50.0)):  # ("0" holds no run: its constants move first.)
            store.set_constants(str(day / name), {"trap_axial": at}, 5.0)
    shutil.move(day, new)
    (new / "3" / "c" / "data" / "run" / "d1.txt").unlink()
    assert [run["outcome"] for run in move(archive, day, new)] == ["moved", "refused"]
    with opened(archive.options, archive.drive) as store:
        read = store.read_constants([str(folder / name) for folder in (day, new) for name in ("0", "3")])
        assert [bool(item.value) for item in read.values()] == [False, True, True, False]


def converted_on_read(tmp_path: Path) -> tuple[Archive, dict[str, Any]]:
    """A run with raw files alone, converted by its load, and that load's TXY choice."""
    archive = Archive(tmp_path)
    source = archive.drive / "run" / "data" / "run"
    source.mkdir(parents=True)
    for shot in (1, 2):
        write_hits(source, shot, HITS[shot])
    archive.folders["run"] = source
    choice = asked()
    assert first(run_load(source, tmp_path, archive.options, txy=choice), "loaded")["load_counts"]["converted"] == 2
    return archive, choice


def times_lost(folder: Path) -> int:
    at = int(time.time() - 300) * 10**9
    for file in folder.iterdir():
        os.utime(file, ns=(at, at))
    return at


def save_as_live(archive: Archive, choice: dict[str, Any], held: Path) -> None:
    """The rows of ``converted_on_read``, held in RAM, saved as Live saves them, in place of the load's."""
    with opened(archive.options, archive.drive) as store:
        fingerprint, info = store._conn.execute("SELECT fingerprint, info FROM txy_views").fetchone()
        for table in ("txy_views", "txy_layers", "txy_segments"):
            store._conn.execute(f"DELETE FROM {table}")
    held.mkdir()
    for shot in (1, 2):
        np.save(held / f"{shot}.npy", expected(shot), allow_pickle=False)
    sent: list[Any] = []
    save_held(str(archive.folders["run"]), sent.append, archive.options, [item[:3] for item in json.loads(fingerprint)],
              [], str(held), txy=choice, held_txy=json.loads(info)["txy"])
    assert first(sent, "cache_saved")


@pytest.mark.parametrize("live", [False, True], ids=["a load's", "Live's"])
def test_shots_converted_when_read_arent_converted_again_where_the_times_changed(tmp_path: Path, live: bool) -> None:
    archive, choice = converted_on_read(tmp_path)
    assert done(fill(archive.folders["run"], archive.options))["saved"] == 2  # (Their checksums.)
    if live:
        save_as_live(archive, choice, tmp_path / "held")
    new = run_moved(archive, "run", "archive")
    at = times_lost(new)
    assert move(archive, archive.folders["run"], new)[0]["outcome"] == "moved"
    loaded = first(run_load(new, tmp_path, archive.options, txy=choice), "loaded")
    assert loaded["load_counts"].get("converted", 0) == 0 and loaded["load_counts"]["reused_disk"] == 2
    assert [entry[2] for entry in loaded["fingerprint"]] == [at, at]


def test_rows_live_saved_while_their_raw_file_was_away_stay_that_shots(tmp_path: Path) -> None:
    """Their key says a TXY's then, in the layer's entry and in the view's alike: the move leaves both as they are, so the
    view still finds them."""
    archive, choice = converted_on_read(tmp_path)
    source = archive.folders["run"]
    assert done(fill(source, archive.options))["saved"] == 2
    (source / "d1.txt").rename(tmp_path / "d1.txt")
    save_as_live(archive, choice, tmp_path / "held")
    (tmp_path / "d1.txt").rename(source / "d1.txt")
    new = run_moved(archive, "run", "archive")
    times_lost(new)
    assert move(archive, source, new)[0]["outcome"] == "moved"
    with opened(archive.options, archive.drive) as store:
        [view] = [json.loads(text) for (text,) in store._conn.execute("SELECT fingerprint FROM txy_views")]
        [layer] = (store.txy_layers(str(new)).value or {}).values()
        assert [item[5][2] for item in view] == ["txy", "raw"]
        assert {item[0]: tuple(item[5]) for item in view} == {
            shot: (entry.size, entry.mtime_ns, entry.kind) for shot, entry in layer.entries.items()}
    shots = shots_of(run_load(new, tmp_path, archive.options, txy=choice))
    assert sorted(shots) == [1, 2] and all(np.array_equal(rows, expected(shot)) for shot, rows in shots.items())


@pytest.mark.parametrize("recorded", [True, False])
def test_the_checksum_a_conversion_kept_of_its_raw_file_is_enough(tmp_path: Path, recorded: bool) -> None:
    """Rows converted when read, whose pulses aren't cached, of files the converter wrote TXY of too."""
    from helab.convert.provenance import open_index
    archive, _ = converted_on_read(tmp_path)
    source = archive.folders["run"]
    index = open_index(os.path.dirname(convert(archive, "run")), write=True)
    for shot in (1, 2):
        index.conn.execute("UPDATE shots SET raw_sha256 = ? WHERE shot = ?", (
            hashlib.sha256((source / f"d{shot}.txt").read_bytes()).hexdigest() if recorded else "", shot))
    index.close()
    new = run_moved(archive, "run", "archive")
    then = time.time() - 300
    for shot in (1, 2):
        os.utime(new / f"d{shot}.txt", (then, then))
    [run] = move(archive, source, new)
    assert (run["outcome"], run["differ"]) == (("moved", 0) if recorded else ("refused", 2))


def beside(archive: Archive) -> str:
    """The run's cached TXY as read from HeLab's own text of shot 1, beside its raw file; that file's name."""
    name = "d_txy_helab_m19v1_1.txt"
    file = archive.folders["run"] / name
    file.write_text("1.5,2,3\n")
    then = time.time() - 600
    os.utime(file, (then, then))
    with opened(archive.options, archive.drive) as store:
        entries = [[1, file.stat().st_size, file.stat().st_mtime_ns, "txy", 0, 2, 0, 1]]
        store._conn.execute("UPDATE txy_layers SET layer = 'helab:x', entries = ?", (json.dumps(entries),))
        store._conn.execute("UPDATE txy_segments SET layer = 'helab:x'")
        store._conn.execute("DELETE FROM txy_views")
    return name


def test_helabs_txy_beside_the_raw_files_must_be_settled_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.io_ops import fingerprints
    archive = Archive(tmp_path, "run")
    name = beside(archive)
    new = run_moved(archive, "run", "archive")
    old, now = archive.folders["run"], (new / name).stat().st_mtime
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 1000.0)
    for shot in (1, 2):
        os.utime(new / f"d{shot}.txt", (now - 3600, now - 3600))
    [run] = move(archive, old, new)
    assert (run["outcome"], run["reason"]) == ("refused", "unsettled") and "TXY of shot 1" in run["detail"]
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 100.0)
    assert move(archive, old, new)[0]["outcome"] == "moved"


def test_helabs_txy_beside_the_raw_files_that_changes_meanwhile_moves_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = Archive(tmp_path, "run")
    name = beside(archive)
    new = run_moved(archive, "run", "archive")
    compare = repointing._Mover._compare

    def changing(mover: Any, *args: Any) -> Any:
        match = compare(mover, *args)
        (new / name).write_text("1.5,2,3\n1.6,2,3\n")
        return match
    monkeypatch.setattr(repointing._Mover, "_compare", changing)
    [run] = move(archive, archive.folders["run"], new)
    assert run["reason"] == "changed" and cached(archive, archive.folders["run"])[:2] == (1, 2)


def test_a_conversion_recorded_just_before_keeps_the_new_folders_converted_txy(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another process records a shot of the new folder as the move of the records begins."""
    from helab.convert import provenance
    archive = Archive(tmp_path, "run")
    folder = convert(archive, "run")
    root, name = os.path.split(folder)
    [record] = [one for one in provenance.read_shots(root, name).values() if one.shot == 1]
    index = provenance.open_index(root, write=True)

    class Late:
        """The connection, with the other process's write just before the lock is taken."""
        def __init__(self, conn: Any) -> None:
            self.conn = conn

        def __getattr__(self, called: str) -> Any:
            return getattr(self.conn, called)

        def execute(self, sql: str, *args: Any) -> Any:
            if sql == "BEGIN IMMEDIATE":
                other = provenance.open_index(root, write=True)
                other.record("theirs", "root://u/new", "/new", replace(record, txy_size=77), 600.0)
                other.close()
            return self.conn.execute(sql, *args)
    renamed: list[str] = []
    monkeypatch.setattr(index, "conn", Late(index.conn))
    assert not index.move_folder(name, "theirs", "root://u/new", "/new", {}, lambda: renamed.append("done"), lambda: None)
    index.close()
    assert not renamed and len(provenance.read_shots(root, name)) == 2
    assert [one.txy_size for one in provenance.read_shots(root, "theirs").values()] == [77]


def test_helabs_converted_txy_go_along(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    before = convert(archive, "run")
    new = run_moved(archive, "run", "archive")
    assert move(archive, archive.folders["run"], new)[0]["outcome"] == "moved"
    assert not os.path.isdir(before)
    archive.folders["run"] = new
    from helab.io_ops.convert import folder_for
    after = folder_for(os.path.dirname(archive.options["directory"]), key_of(archive, new))
    assert txy_in(after) == 2 and "clear_question" not in [event["kind"] for event in clear(archive, "clear_converted_txy")]
    assert txy_in(after) == 0  # (Its raw files were found by its records: it could go.)


def test_store_v3s_datasets_move_too(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    older = {"directory": str(tmp_path / "older" / "store-v3")}
    from test_clears_look_first import load_in
    load_in(archive, older)
    archive.options = older
    new = run_moved(archive, "run", "archive")
    at = int(time.time() - 300) * 10**9
    for file in new.iterdir():
        os.utime(file, ns=(at, at))
    assert move(archive, archive.folders["run"], new)[0]["outcome"] == "moved"
    with opened(older, archive.drive) as store:
        assert store.held(store._path_key(str(new)), PURGE_KINDS) and not store.held(
            store._path_key(str(archive.folders["run"])), PURGE_KINDS)
    loaded = first(run_load(new, tmp_path, older), "loaded")
    assert loaded["load_counts"]["reused_disk"] == 2 and loaded["load_counts"]["read"] == 0


def test_an_archived_run_of_the_clears_list_can_be_pointed_at_its_folder(tmp_path: Path) -> None:
    """What the list's button does: the run's key is in the question."""
    archive = Archive(tmp_path, "run")
    new = run_moved(archive, "run", "archive")
    [run] = question(clear(archive, "clear"))["runs"]
    assert move(archive, run["key"], new)[0]["outcome"] == "moved"
    assert result(clear(archive, "clear"))["kept_gone"] == 0 and cached(archive, new) == (0, 0, 0)

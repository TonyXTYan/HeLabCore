"""Cached TXY data and raw pulses that may be the only copy (their run folder moved, deleted or on a drive that isn't
connected) are kept by Settings › Cache's purges by age, which look for the files first (``cache_purge``), and
counted by a data root's Clear cached data…. Temp stores and folders only."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import time
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from helab.io_ops.admin import cache_admin
from helab.io_ops.purge import cache_purge
from helab.utils.folder_cache import FolderCache
from helab.utils.io_service import IOService
from helab.utils.folder_info import CLEAR_OFFLINE
from helab.views.CacheTab import kept_text
from test_cache_tab import finish, frozen_cache, make_tab
from test_raw_fill import done, fill, write_raw
from test_txy_loading import data_folder, opened, run_load, v4_options
from test_txy_ui import v4_ages

pytestmark = pytest.mark.no_auto_data_root
LATER = 3600.0


class Archive:
    """A data root (``drive``) with run folders loaded and their raw pulses cached, in a store-v4."""

    def __init__(self, tmp_path: Path, *names: str) -> None:
        self.tmp_path, self.options = tmp_path, v4_options(tmp_path)
        self.drive = tmp_path / "drive"
        self.drive.mkdir()
        make_marker(self.drive, self.options)
        self.folders: dict[str, Path] = {}
        for name in names:
            source = data_folder(self.drive / name)
            for shot in (1, 2):
                write_raw(source, shot)
            run_load(source, tmp_path, self.options)
            assert done(fill(source, self.options))["saved"] == 2
            self.folders[name] = source

    def held(self) -> dict[str, tuple[int, int]]:
        """The TXY layers and raw layers the store has, by folder name."""
        found: dict[str, tuple[int, int]] = {}
        with opened(self.options, self.drive) as store:
            for name in self.folders:
                counts = [int(store._conn.execute(f"SELECT COUNT(*) FROM {table} WHERE path LIKE ?",
                                                  (f"root://%/{name}/data/run",)).fetchone()[0])
                          for table in ("txy_layers", "raw_layers")]
                found[name] = (counts[0], counts[1])
        return found

    def purge(self, what: str = "all") -> dict[str, Any]:
        events: list[Any] = []
        cache_purge(self.options, what, time.time() + LATER, events.append)
        [result] = [event for event in events if event["kind"] == "admin_result"]
        return dict(result)


def make_marker(folder: Path, options: dict[str, Any] | None = None) -> None:
    from helab.io_ops.markers import create_root
    create_root(str(folder), options, lambda event: None)


@pytest.mark.parametrize("what", ["raw", "txy", "all"])
def test_a_purge_keeps_what_was_archived_since_it_was_loaded(tmp_path: Path, what: str) -> None:
    """The usual end of a run: its folder is loaded, then moved off the drive whole. Nothing lists it again, so the
    store never marked its layers as only copies, and a purge by age took them."""
    archive = Archive(tmp_path, "archived", "there")
    assert archive.held() == {"archived": (1, 2), "there": (1, 2)}
    shutil.move(archive.drive / "archived", tmp_path / "elsewhere")
    result = archive.purge(what)
    held = archive.held()
    assert held["archived"] == (1, 2)
    assert held["there"] == (0 if what != "raw" else 1, 0 if what != "txy" else 2)
    assert (result["kept_gone"], result["kept_away"]) == (1, 0) and result["bytes"] > 0
    # Marked now, so every later question counts it.
    with opened(archive.options, archive.drive) as store:
        inventory = store.inventory()
        assert inventory["raw"]["only_copy"] == 2 and inventory["txy"]["only_copy_folders"] == 1


def test_a_purge_keeps_one_deleted_raw_files_pulses(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d1.txt").unlink()
    result = archive.purge("raw")
    with opened(archive.options, archive.folders["run"]) as store:
        assert set(store.raw_rows(str(archive.folders["run"])).value or {}) == {1}
    assert (result["kept_gone"], result["kept_away"]) == (1, 0)


def test_a_purge_keeps_a_runs_data_when_another_run_has_taken_its_place(tmp_path: Path) -> None:
    """The run was archived and a new one recorded in a folder of the same name, with the same shot numbers."""
    archive = Archive(tmp_path, "run")
    shutil.move(archive.drive / "run", tmp_path / "elsewhere")
    source = data_folder(archive.drive / "run")
    for shot in (1, 2):
        (source / f"d_txy_forc{shot}.txt").write_text("9,9,9\n")
        write_raw(source, shot, b"5,1\r\n")
    result = archive.purge()
    assert (result["kept_gone"], result["kept_away"]) == (0, 1) and archive.held() == {"run": (1, 2)}


@pytest.mark.skipif(os.name == "nt", reason="links need rights on Windows")
def test_a_link_to_nothing_costs_its_shot_only(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "run")
    (archive.folders["run"] / "d9.txt").symlink_to(tmp_path / "nowhere")
    assert archive.purge()["kept_gone"] == 0 and archive.held() == {"run": (0, 0)}


@pytest.mark.parametrize("away", ["drive gone", "another drive there", "listing fails"])
def test_a_purge_keeps_what_it_cant_look_at_and_marks_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              away: str) -> None:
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
    result = archive.purge()
    assert (result["kept_gone"], result["kept_away"]) == (0, 1)
    if away != "listing fails":
        shutil.rmtree(archive.drive, ignore_errors=True)
        (tmp_path / "unplugged").rename(archive.drive)
    monkeypatch.undo()
    assert archive.held() == {"run": (1, 2)}
    with opened(archive.options, archive.drive) as store:
        inventory = store.inventory()
        assert inventory["raw"]["only_copy"] == 0 and inventory["txy"]["only_copy_folders"] == 0
    # Connected again: found, so removed.
    result = archive.purge()
    assert (result["kept_gone"], result["kept_away"]) == (0, 0) and archive.held() == {"run": (0, 0)}


def test_a_sighting_dated_ahead_vouches_for_nothing(tmp_path: Path) -> None:
    """This computer's clock was an hour ahead when the folder was loaded; then the folder was archived."""
    archive = Archive(tmp_path, "run")
    with opened(archive.options, archive.drive) as store, store.transaction():
        for table in ("raw_layers", "txy_layers"):
            store._conn.execute(f"UPDATE {table} SET seen_at = ?", (time.time() + 3000,))
    shutil.move(archive.drive / "run", tmp_path / "elsewhere")
    assert archive.purge()["kept_gone"] == 1 and archive.held() == {"run": (1, 2)}


def test_the_local_purge_alone_takes_no_layer(tmp_path: Path) -> None:
    """``cache_admin`` never touches source folders, so it can't tell an only copy: it leaves the layers."""
    archive = Archive(tmp_path, "run")
    cache_admin(archive.options, "purge", lambda event: None, what="all", cutoff=time.time() + LATER)
    assert archive.held() == {"run": (1, 2)}


def test_a_roots_usage_counts_its_layers_and_only_copies(tmp_path: Path) -> None:
    archive = Archive(tmp_path, "a", "b")
    os.remove(archive.folders["a"] / "d1.txt")
    os.remove(archive.folders["a"] / "d_txy_forc1.txt")
    archive.purge("raw")  # (Marks shot 1's pulses, removes the others.)
    events: list[Any] = []
    cache_admin(archive.options, "inventory", events.append)
    with opened(archive.options, archive.drive) as store:
        [usage] = store.root_usage().values()
        layers = sum(int(store._conn.execute(f"SELECT SUM(bytes) FROM {table}").fetchone()[0])
                     for table in ("raw_layers", "txy_layers"))
    assert usage["only_copy_shots"] == 1 and usage["only_copy_folders"] == 1
    assert usage["bytes"] >= layers > 0 and usage["folders"] == 2
    [inventory] = [event["inventory"] for event in events if event["kind"] == "inventory"]
    [cached] = [row["cached"] for row in inventory["roots"] if row.get("cached")]
    assert cached["only_copy_shots"] == 1


# Settings › Cache

def purges(service: IOService) -> list[Any]:
    return [request for request in service.pending if request.operation == "cache_purge"]


def test_the_tab_says_what_a_purge_kept_and_doesnt_start_one_offline(
        qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    service, cache = frozen_cache(monkeypatch)
    try:
        tab, _ = make_tab(qtbot, cache, tmp_path)
        v4_ages(tab)
        tab.purge_raw()
        [request] = purges(service)
        assert request.payload["what"] == "raw" and "cutoff" in request.payload and tab._job == request.owner
        finish(service, request, {"kind": "admin_result", "action": "purge", "next_deadline": None,
                                  "kept_gone": 1, "kept_away": 2})
        assert tab.message == kept_text(1, 2) == (
            "Kept: 1 folder whose files are gone (only copies) and 2 folders HeLab couldn't check "
            "(drive not connected, or files changed)")
        service.pending.clear()
        tab._job = ""
        monkeypatch.setattr(FolderCache, "offline", property(lambda self: True))
        v4_ages(tab)
        tab.purge_raw()
        assert not purges(service) and tab.message == CLEAR_OFFLINE
    finally:
        service.shutdown()

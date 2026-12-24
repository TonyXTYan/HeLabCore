"""A cache whose records are lost is kept whole beside a new one, and a file no row names isn't deleted for that alone
(``helab.utils.store_aside``, ``CacheStore._publish`` and ``_sweep_orphans``): it may be the only copy of an archived
run's raw pulses."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

from PyQt6.QtWidgets import QWidget
import pytest
from pytestqt.qtbot import QtBot

from helab.cache_cli import CliError, _read_only
from helab.io_ops.admin import cache_admin
from helab.utils import cache_move, cache_store, store_aside
from helab.utils.cache_store import ORPHAN_MIN_AGE, CacheStore, StoreError
from helab.utils.legacy_store import LegacyStore, LegacyUnavailable
from test_raw_layers_store import RUN, X, entry

pytestmark = [pytest.mark.no_auto_data_root, pytest.mark.usefixtures("v0_0_8_read_through")]
DAY = 24 * 3600


def tree(folder: str | Path) -> dict[str, bytes]:
    """Every file with its contents, but what SQLite makes to read (its index, an empty log)."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in Path(folder).rglob("*")
            if path.is_file() and not path.name.endswith("-shm")
            and not (path.name.endswith("-wal") and not path.stat().st_size)}


@pytest.fixture
def closed_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """This process has no file of a store open as it renames it: Windows would refuse."""
    rename = os.rename

    def check(source: str, target: str) -> None:
        if sys.platform == "linux":
            held = [os.readlink(link) for link in Path("/proc/self/fd").iterdir() if link.is_symlink()]
            assert not [file for file in held if file.startswith(f"{source}{os.sep}")]
        rename(source, target)

    monkeypatch.setattr(os, "rename", check)


def age(root: Path, seconds: float = DAY) -> None:
    old = time.time() - seconds
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))


@pytest.fixture
def archived(tmp_path: Path) -> Path:
    """A store of yesterday with a run's raw pulses, and nothing left open."""
    root = tmp_path / "caches" / "store-v4"
    with CacheStore(str(root)) as store:
        store.save_raw_batch(RUN, [entry(store, shot) for shot in (1, 2)], store.start_raw_job(RUN))
        store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    age(root)
    return root


def lose(root: Path, how: str) -> None:
    database = root / "records.sqlite"
    if how == "missing":
        database.unlink()
    elif how == "empty":
        database.write_bytes(b"")
    elif how == "zeros":
        database.write_bytes(bytes(database.stat().st_size))
    elif how == "text":
        database.write_bytes(b"not a database" * 100)
    elif how == "cut":
        database.write_bytes(database.read_bytes()[:3 * 4096])
    elif how == "no tables":
        database.unlink()
        conn = sqlite3.connect(database)
        conn.executescript("CREATE TABLE other (x); INSERT INTO other VALUES (1);")
        conn.close()


@pytest.mark.usefixtures("closed_first")
@pytest.mark.parametrize("how", ["missing", "empty", "zeros", "text", "cut", "no tables"])
def test_a_store_whose_records_are_lost_is_kept_whole(archived: Path, how: str) -> None:
    lose(archived, how)
    before = tree(archived)
    assert any(name.startswith("raw/") for name in before)
    events: list[Any] = []
    cache_admin({"directory": str(archived)}, "sweep", events.append)  # (What every start runs.)
    [kept] = events[-1]["kept_stores"]
    assert tree(kept["path"]) == before and kept["bytes"] >= sum(map(len, before.values()))
    assert kept["name"].startswith("store-v4.kept-") and Path(kept["path"]).parent == archived.parent
    with CacheStore(str(archived)) as store:  # (A new store, which works.)
        assert store.set_aside == "" and store.read_raw(RUN, 1).missing
        store.save_raw_batch(RUN, [entry(store, 1)], store.start_raw_job(RUN))
        store.sweep(time.time() + 30 * DAY)
        assert store.read_raw(RUN, 1).found and [item["name"] for item in store.inventory()["kept_stores"]] == [kept["name"]]
    assert tree(kept["path"]) == before


def test_a_log_beside_an_empty_records_file_is_kept(archived: Path) -> None:
    """SQLite deletes the ``-wal`` of an empty database as it opens it; the log may hold the records."""
    with CacheStore(str(archived)) as store:
        store.save_raw_batch(X, [entry(store, 3)], store.start_raw_job(X))
        shutil.copytree(archived, archived.parent / "copy")
    shutil.rmtree(archived)
    (archived.parent / "copy").rename(archived)
    (archived / "records.sqlite").write_bytes(b"")
    for folder in ("raw", "txy", "datasets", "results"):
        shutil.rmtree(archived / folder)
    log = (archived / "records.sqlite-wal").read_bytes()
    assert log
    caches = str(archived.parent)  # (Nor by what looks at a store before it is opened.)
    assert cache_move.store_id_at(caches) is None and cache_move.verify(caches, "x")
    cache_move.checkpoint(caches)
    with pytest.raises(LegacyUnavailable):
        LegacyStore(str(archived))
    with pytest.raises(CliError, match="lost its records"):
        _read_only(archived / "records.sqlite")
    with CacheStore(str(archived)) as store:
        assert Path(store.set_aside, "records.sqlite-wal").read_bytes() == log


@pytest.mark.parametrize("left", ["nothing", "an empty database", "a killed writer's files"])
def test_a_store_that_never_held_anything_is_simply_begun(tmp_path: Path, left: str) -> None:
    """The first start's helper killed, or the disk full, while it made the store."""
    root = tmp_path / "caches" / "store-v4"
    if left != "nothing":
        with CacheStore(str(root)) as store:
            if left == "a killed writer's files":
                Path(store.raw_dir, "tmp-x").write_bytes(b"part")
                Path(store.raw_dir, ".DS_Store").write_bytes(b"the system's")
        for path in root.glob("records.sqlite*"):
            path.unlink()
        (root / "records.sqlite").touch()
    with CacheStore(str(root)) as store:
        assert store.set_aside == "" and store.kept_stores() == []


@pytest.mark.parametrize("error", ["database is locked", "disk I/O error", "unable to open database file"])
def test_a_store_that_cant_be_read_now_stays_where_it_is(archived: Path, monkeypatch: pytest.MonkeyPatch, error: str) -> None:
    monkeypatch.setattr(cache_store, "_sleep", lambda seconds: None)

    def connect(self: CacheStore, busy_timeout: float, read_only: bool) -> sqlite3.Connection:
        raise sqlite3.OperationalError(error)
    monkeypatch.setattr(CacheStore, "_connect", connect)
    before = tree(archived)
    with pytest.raises(StoreError):
        CacheStore(str(archived))
    assert tree(archived) == before and store_aside.kept_stores(str(archived.parent)) == []


def test_nothing_is_begun_over_a_store_that_cant_be_set_aside(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows: a file in it is open."""
    lose(archived, "missing")
    before = tree(archived)

    def in_use(source: str, target: str) -> None:
        raise PermissionError(13, "in use")
    monkeypatch.setattr(os, "rename", in_use)
    with pytest.raises(StoreError, match="couldn't be set aside .*Nothing was deleted"):
        CacheStore(str(archived))
    assert tree(archived) == before
    monkeypatch.undo()
    with CacheStore(str(archived)) as store:  # (The next one can.)
        assert tree(store.set_aside) == before


def test_a_full_disk_keeps_the_old_store_and_the_next_start_goes_on(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lose(archived, "empty")
    before = tree(archived)
    create = CacheStore._create

    def full(self: CacheStore, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA max_page_count = 2")
        create(self, conn)
    monkeypatch.setattr(CacheStore, "_create", full)
    with pytest.raises(StoreError, match="full"):
        CacheStore(str(archived))
    monkeypatch.undo()
    with CacheStore(str(archived)) as store:
        store.sweep(time.time() + DAY)
        [kept] = store.kept_stores()  # (One: the half-made new store held nothing.)
        assert tree(kept["path"]) == before


@pytest.mark.parametrize("key", ["store_id", "layout_version", "format"])
@pytest.mark.parametrize("value", ["'x' || value", "CAST(x'ff31' AS TEXT)"], ids=["not JSON", "not UTF-8"])
@pytest.mark.usefixtures("closed_first")
def test_damage_in_what_every_answer_rests_on_is_found(archived: Path, key: str, value: str) -> None:
    """The database opens, but its ``meta`` doesn't read."""
    with sqlite3.connect(archived / "records.sqlite") as conn:
        conn.execute(f"UPDATE meta SET value = {value} WHERE key = ?", (key,))
    conn.close()
    before = tree(archived)
    with CacheStore(str(archived)) as store:
        assert tree(store.set_aside) == before and store.read_raw(RUN, 1).missing


@pytest.mark.usefixtures("closed_first")
def test_damage_sqlite_cant_even_quote_is_found(archived: Path) -> None:
    """A table's name isn't text any more: SQLite's message names the table, and Python can't read the message."""
    database = archived / "records.sqlite"
    whole = database.read_bytes()
    assert b"CREATE TABLE meta" in whole  # (Twice where SQLite moved it and left the old copy.)
    database.write_bytes(whole.replace(b"CREATE TABLE meta", b"CREATE \xffABLE meta").replace(b"tablemeta", b"table\xffeta"))
    before = tree(archived)
    with CacheStore(str(archived)) as store:
        assert tree(store.set_aside) == before and store.read_raw(RUN, 1).missing


@pytest.mark.parametrize("ending", sorted({os.sep, os.sep * 2, os.altsep or os.sep}))
def test_a_path_ending_in_a_separator_names_the_store_too(archived: Path, ending: str) -> None:
    """The kept store is beside the new one, never a folder inside itself (which no rename can make)."""
    lose(archived, "missing")
    before = tree(archived)
    path = store_aside.set_aside(f"{archived}{ending}")
    assert Path(path).parent == archived.parent and not archived.exists() and tree(path) == before
    assert [kept["path"] for kept in store_aside.kept_stores(str(archived.parent))] == [path]


@pytest.fixture
def by_link(archived: Path, tmp_path: Path) -> tuple[str, Path]:
    """A path to ``archived`` with a ``..`` after a link, and a store of its own where the path's text alone leads."""
    if sys.platform == "win32":
        pytest.skip("Windows drops a .. by the text, and making a link needs rights there")
    shutil.copytree(archived, tmp_path / "store-v4")
    (archived.parent / "inner").mkdir()
    (tmp_path / "link").symlink_to(archived.parent / "inner")
    path = f"{tmp_path / 'link'}/../store-v4"
    assert os.path.samefile(path, archived) and os.path.samefile(os.path.normpath(path), tmp_path / "store-v4")
    return path, tmp_path / "store-v4"


@pytest.mark.parametrize("how", ["missing", "empty", "text", "no tables"])
@pytest.mark.parametrize("ending", ["", "/"])
def test_the_store_the_path_leads_to_is_the_one_looked_at_and_renamed(archived: Path, by_link: tuple[str, Path], how: str,
                                                                      ending: str) -> None:
    path, neighbour = by_link
    lose(archived, how)
    lost, other = tree(archived), tree(neighbour)
    assert store_aside.problem(path + ending)
    kept = store_aside.set_aside(path + ending)
    assert tree(kept) == lost and not archived.exists() and tree(neighbour) == other
    assert [os.path.realpath(kept)] == [os.path.realpath(found["path"]) for found in
                                        store_aside.kept_stores(str(archived.parent))]


@pytest.mark.parametrize("how", ["missing", "empty", "text", "no tables"])
def test_a_whole_store_stays_whatever_lies_where_its_path_reads(archived: Path, by_link: tuple[str, Path], how: str) -> None:
    path, neighbour = by_link
    lose(neighbour, how)
    before, other = tree(archived), tree(neighbour)
    assert store_aside.problem(path) == "" and store_aside.set_aside(path) == ""
    with CacheStore(path) as store:
        assert store.set_aside == "" and store.read_raw(RUN, 1).found
    with CacheStore(path, reading=True) as store:
        assert store.read_raw(RUN, 1).found
    assert cache_move._database_ok(f"{path}/records.sqlite")
    assert set(tree(archived)) == set(before) and tree(neighbour) == other


def test_the_stores_kept_are_looked_for_beside_the_store_in_use(archived: Path, by_link: tuple[str, Path]) -> None:
    path, _ = by_link
    lose(archived, "text")
    with CacheStore(path) as store:
        [kept] = store.kept_stores()
        assert os.path.samefile(kept["path"], store.set_aside)


def test_a_newer_helabs_store_is_never_set_aside(archived: Path) -> None:
    with sqlite3.connect(archived / "records.sqlite") as conn:
        conn.execute("UPDATE meta SET value = '5' WHERE key = 'layout_version'")
        conn.execute("UPDATE meta SET value = 'another way' WHERE key = 'created_at'")
    conn.close()
    assert store_aside.problem(str(archived)) == "" and store_aside.set_aside(str(archived)) == ""


def test_no_store_is_set_aside_while_another_helper_opens_it(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite opens its files by path up to the first read: that helper would read the old records with the new log."""
    lose(archived, "missing")
    monkeypatch.setattr(store_aside, "LOCK_SECONDS", 0.1)
    with store_aside.in_place(), store_aside.in_place():  # (Openings share it.)
        with pytest.raises(store_aside.NotKept):
            store_aside.set_aside(str(archived))
    monkeypatch.undo()  # (Windows may take a moment to give a lock back.)
    assert store_aside.set_aside(str(archived))


@pytest.mark.skipif(sys.platform == "win32", reason="an open file can't be deleted there")
def test_a_helper_with_the_old_store_open_doesnt_say_it_saved(archived: Path) -> None:
    with CacheStore(str(archived)) as late:
        (archived / "records.sqlite").unlink()
        with CacheStore(str(archived)) as store:
            assert store.set_aside
            store.save_raw_batch(RUN, [entry(store, 1)], store.start_raw_job(RUN))
            with pytest.raises(StoreError, match="replaced"):
                late.save_raw_batch(X, [entry(late, 3)], late.start_raw_job(X))
            assert store.read_raw(RUN, 1).found and store.inventory()["lost_rows"]["count"] == 0


KILLED = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute("PRAGMA cache_size = 1")
conn.execute("BEGIN IMMEDIATE")
conn.execute("CREATE TABLE half (x)")
conn.executemany("INSERT INTO half VALUES (?)", [("y" * 900,)] * 200)
os._exit(1)
"""


def test_a_store_whose_making_was_killed_is_made_again(tmp_path: Path) -> None:
    """SQLite's journal must be played back first, which a read-only look can't."""
    root = tmp_path / "caches" / "store-v4"
    root.mkdir(parents=True)
    database = root / "records.sqlite"
    subprocess.run([sys.executable, "-c", KILLED, str(database)], timeout=60)
    assert database.stat().st_size and Path(f"{database}-journal").stat().st_size
    with CacheStore(str(root)) as store:
        assert store.set_aside == "" and store.usage() >= 0


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs rights there")
def test_a_store_behind_a_link_is_named_too(archived: Path) -> None:
    disk = archived.parent.parent / "bigger-disk"
    archived.rename(disk)
    archived.symlink_to(disk)
    lose(disk, "empty")
    before = tree(disk)
    with CacheStore(str(archived)) as store:
        [kept] = store.kept_stores()
    assert tree(disk) == before and kept["bytes"] >= sum(map(len, before.values()))


OPEN = """
import sys, time
from helab.utils.cache_store import CacheStore
while time.time() < float(sys.argv[2]):
    pass
with CacheStore(sys.argv[1]) as store:
    store.write_raw_file(b"new")
    print(store.set_aside)
"""


@pytest.mark.parametrize("how", ["missing", "zeros"])
def test_helpers_that_find_it_at_once_set_it_aside_once(archived: Path, how: str) -> None:
    """The others go on with the new store."""
    lose(archived, how)
    before = tree(archived)
    at = str(time.time() + 3)
    helpers = [subprocess.Popen([sys.executable, "-c", OPEN, str(archived), at], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True) for _ in range(6)]
    answers = [helper.communicate(timeout=120) for helper in helpers]
    assert [helper.returncode for helper in helpers] == [0] * 6, answers
    [aside] = [out.strip() for out, _ in answers if out.strip()]
    assert tree(aside) == before
    assert [kept["path"] for kept in store_aside.kept_stores(str(archived.parent))] == [aside]


# Files no row names, in a store whose records are there

def test_a_file_whose_row_was_lost_is_kept(archived: Path) -> None:
    """The records went back to an earlier state (a ``-wal`` deleted, a backup of the database put back)."""
    earlier = (archived / "records.sqlite").read_bytes()
    with CacheStore(str(archived)) as store:
        late = entry(store, 3)
        store.save_raw_batch(X, [late], store.start_raw_job(X))
    for path in archived.glob("records.sqlite*"):
        path.unlink()
    (archived / "records.sqlite").write_bytes(earlier)
    with CacheStore(str(archived)) as store:
        assert store.set_aside == "" and store.read_raw(RUN, 1).found and store.read_raw(X, 3).missing
        assert store.sweep(time.time() + 30 * DAY).deleted_files == 0
        assert os.path.exists(store._store_file(late.file)) and store.inventory()["orphans"]["count"] == 1
        store.write_raw_file(b"being saved")
        assert store.inventory()["lost_rows"] == {"count": 1, "bytes": os.path.getsize(store._store_file(late.file))}


def test_only_an_unfinished_save_has_the_mark(archived: Path) -> None:
    def marks() -> list[str]:
        return [path.name for path in archived.rglob("unsaved-*")]
    with CacheStore(str(archived)) as store:
        assert marks() == []
        batch = [entry(store, shot) for shot in (3, 4)]
        assert len(marks()) == 2
        store.save_raw_batch(X, batch, store.start_raw_job(X))
        assert marks() == [] and store.inventory()["orphans"]["count"] == 0
        killed = store.write_raw_file(b"never saved")
    with CacheStore(str(archived)) as store:
        assert store.sweep().deleted_files == 0
        assert store.sweep(time.time() + ORPHAN_MIN_AGE + 1).deleted_files == 1
        assert not os.path.exists(store._store_file(killed)) and marks() == []


STOPPED = """
import os, sys
from helab.utils.cache_store import CacheStore
from test_raw_layers_store import X, entry
store, stop = CacheStore(sys.argv[1]), sys.argv[2]
remove = os.remove

def stopping(path):
    if "unsaved-" in str(path):
        if stop == "before the mark goes":
            os._exit(7)
        remove(path)
        if stop == "before the commit":
            os._exit(7)
    else:
        remove(path)

os.remove = stopping
store.save_raw_batch(X, [entry(store, 3)], store.start_raw_job(X))
os._exit(7)
"""


@pytest.mark.parametrize("stop", ["before the mark goes", "before the commit", "after the commit"])
def test_a_committed_file_survives_a_kill_and_then_the_loss_of_its_row(archived: Path, stop: str) -> None:
    """Wherever its writer was killed: a file once committed has no mark, so a database put back to an earlier state
    doesn't make it a leftover."""
    earlier, files = (archived / "records.sqlite").read_bytes(), {path.name for path in (archived / "raw").iterdir()}
    path = os.pathsep.join([str(Path(__file__).parent), str(Path(__file__).parents[1]), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run([sys.executable, "-c", STOPPED, str(archived), stop], timeout=120, capture_output=True,
                          env={**os.environ, "PYTHONPATH": path})
    assert done.returncode == 7, done.stderr.decode()
    left = {path.name for path in (archived / "raw").iterdir()} - files
    [saved] = [name for name in left if not name.startswith("unsaved-")]
    with CacheStore(str(archived)) as store:
        committed = store.read_raw(X, 3).found
        assert committed == (stop == "after the commit")
    assert (f"unsaved-{saved}" in left) == (stop == "before the mark goes")
    for name in ("records.sqlite-wal", "records.sqlite-shm"):
        (archived / name).unlink(missing_ok=True)
    (archived / "records.sqlite").write_bytes(earlier)
    age(archived)
    with CacheStore(str(archived)) as store:
        store.sweep()
        assert store.read_raw(X, 3).missing and store.read_raw(RUN, 1).found
        assert (archived / "raw" / saved).exists() == (stop != "before the mark goes")


class FullAtCommit:
    """A connection whose disk fills up at the commit."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self.conn, name)

    def execute(self, sql: str, *values: Any) -> sqlite3.Cursor:
        if sql == "COMMIT":
            raise sqlite3.OperationalError("database or disk is full")
        return self.conn.execute(sql, *values)


def test_a_save_whose_commit_fails_is_unfinished_again(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with CacheStore(str(archived)) as store:
        tried, conn = entry(store, 3), store._conn
        monkeypatch.setattr(store, "_conn", FullAtCommit(conn))
        with pytest.raises((StoreError, sqlite3.Error), match="full"):
            with store.transaction():
                conn.execute("INSERT INTO retired_files (file, retired_at) VALUES (?, 0)", (tried.file,))
        monkeypatch.setattr(store, "_conn", conn)
        assert os.path.exists(store._mark(tried.file)) and not store._named(tried.file)
        assert store.sweep(time.time() + ORPHAN_MIN_AGE + 1).deleted_files == 1
        assert not os.path.exists(store._store_file(tried.file)) and store.read_raw(RUN, 1).found


def test_nothing_is_committed_while_its_mark_cant_go(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with CacheStore(str(archived)) as store:
        remove, refused = os.remove, [0]

        def busy(path: Any) -> None:
            if "unsaved-" in str(path) and refused[0]:
                refused[0] -= 1
                raise PermissionError(13, "open elsewhere")
            remove(path)

        monkeypatch.setattr(os, "remove", busy)
        monkeypatch.setattr(cache_store, "_sleep", lambda seconds: None)
        refused[0] = 99
        with pytest.raises(StoreError, match="open elsewhere"):
            store.save_raw_batch(X, [entry(store, 3)], store.start_raw_job(X))
        assert store.read_raw(X, 3).missing
        refused[0] = 2  # (As a virus scanner on Windows.)
        store.save_raw_batch(X, [entry(store, 4)], store.start_raw_job(X))
        assert store.read_raw(X, 4).found


def test_a_mark_left_beside_a_saved_file_goes_alone(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk lost the removal of the mark."""
    with CacheStore(str(archived)) as store:
        remove = os.remove
        monkeypatch.setattr(os, "remove", lambda path: None if "unsaved-" in str(path) else remove(path))
        kept = entry(store, 3)
        store.save_raw_batch(X, [kept], store.start_raw_job(X))
        monkeypatch.undo()
        assert os.path.exists(store._mark(kept.file))
        assert store.sweep().deleted_files == 0  # (At once: without its row, the file would count as never saved.)
        assert not os.path.exists(store._mark(kept.file)) and store.read_raw(X, 3).found


def test_a_file_in_use_is_never_deleted_as_replaced(archived: Path) -> None:
    with CacheStore(str(archived)) as store:
        row = store.raw_rows(RUN).value
        assert row is not None
        with store.transaction():
            store._retire(row[1].file, 0.0)
        assert store.sweep().deleted_files == 0
        assert store.read_raw(RUN, 1).found and store.next_deadline() is None


def test_a_save_and_the_sweep_never_leave_a_row_without_its_file(archived: Path) -> None:
    """A writer stopped for over an hour (a sleeping computer) saves as another HeLab's sweep runs."""
    outcomes = set()
    for turn in range(40):
        with CacheStore(str(archived)) as store:
            late = entry(store, 3, rows=5, mtime_ns=turn + 1)
            old = time.time() - DAY
            for path in (store._store_file(late.file), store._mark(late.file)):
                os.utime(path, (old, old))
            guard = store.start_raw_job(X)

            def sweep() -> None:
                with CacheStore(str(archived)) as other:
                    time.sleep(turn * 0.0001)
                    other.sweep()
            other = threading.Thread(target=sweep)
            other.start()
            try:
                store.save_raw_batch(X, [late], guard)
            except StoreError:
                outcomes.add("swept")
                assert not os.path.exists(store._store_file(late.file))
            else:
                outcomes.add("saved")
            finally:
                other.join()
            for row in (store.raw_rows(X).value or {}).values():
                assert os.path.exists(store._store_file(row.file))
    assert outcomes


def test_a_full_disk_leaves_the_records_and_files_it_had(archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with CacheStore(str(archived)) as store:
        late = [entry(store, shot, rows=2000) for shot in range(3, 40)]
        pages = store._conn.execute("PRAGMA page_count").fetchone()[0]
        store._conn.execute(f"PRAGMA max_page_count = {pages}")
        with pytest.raises(StoreError, match="full"):
            store.save_raw_batch(X, late, store.start_raw_job(X))
    with CacheStore(str(archived)) as store:
        assert store.set_aside == "" and store.read_raw(RUN, 1).found and store.read_raw(RUN, 2).found
        store.sweep(time.time() + ORPHAN_MIN_AGE + 1)
        assert store.read_raw(RUN, 1).found and store.inventory()["orphans"]["count"] == 0


# What the user sees

def test_a_kept_cache_is_said_once_and_stays_in_settings(qtbot: QtBot, archived: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.utils.folder_cache import FolderCache
    from helab.utils.io_service import IOService
    from helab.views.CacheDialogs import CacheDialogs, kept_text
    lose(archived, "missing")
    events: list[Any] = []
    cache_admin({"directory": str(archived)}, "sweep", events.append)
    kept = events[-1]["kept_stores"]
    service = IOService()
    try:
        cache = FolderCache(service)
        parent = QWidget()
        qtbot.addWidget(parent)
        shown: list[str] = []
        monkeypatch.setattr("helab.utils.file_manager.show", shown.append)
        dialogs = CacheDialogs(cache, parent, lambda: None)
        cache._note_kept(kept)
        assert dialogs.dialog is not None
        text = dialogs.dialog.text() + dialogs.dialog.informativeText()
        assert kept[0]["path"] in text and "Nothing in it was deleted" in text and "never removes it" in text
        button = next(button for button in dialogs.dialog.buttons() if button.text() == "Show the folder")
        button.click()
        assert shown == [str(archived.parent)]
        qtbot.wait(10)
        dialogs.next()
        assert dialogs.dialog is None  # (Said once,)
        dialogs.detach()
        again = CacheDialogs(cache, parent, lambda: None)
        again.next()
        assert again.dialog is None  # (also after a restart.)
        cache._note_kept([*kept, {**kept[0], "name": "store-v4.kept-20270101-000000-abcd"}])
        assert again.dialog is not None  # (Another one.)
        again.detach()
        assert kept[0]["name"] in kept_text({"kept_stores": kept}) and kept_text({}) == ""
    finally:
        service.shutdown()

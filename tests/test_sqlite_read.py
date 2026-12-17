"""A read never rewrites a store, on every supported Python (``helab/utils/sqlite_read``).

A writer commits rows into a WAL database and dies without closing, so the rows are only in the
``-wal`` and no other connection is open: the state a crash, or a copy of a live store, leaves. A
reader then opens it, reads every row and closes, as the last connection. A normal connection would
checkpoint there, rewriting ``records.sqlite`` and deleting the ``-wal`` (the control case shows this
SQLite does). Each of HeLab's read-only openers must leave both byte for byte as they were, and still
read the rows that are only in the ``-wal``.

``CAN_SKIP_CHECKPOINT`` off runs the Python 3.11 path (``mode=ro`` only) on any Python, so 3.12 and
later check it too; on 3.11 it is the path that runs anyway.
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import sqlite3
import subprocess
import sys
from typing import Callable

import pytest

from helab.utils import cache_move, legacy_store, sqlite_read

ROWS = 300

WRITER = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("CREATE TABLE t (i INTEGER PRIMARY KEY, v BLOB)")
conn.execute("BEGIN")
for _ in range(int(sys.argv[2])):
    conn.execute("INSERT INTO t (v) VALUES (?)", (os.urandom(64),))
conn.execute("COMMIT")
os._exit(0)  # A crash: no close, so no checkpoint.
"""


def _store(folder: pathlib.Path) -> str:
    """``folder/store-v4/records.sqlite`` with ROWS rows, all of them only in its ``-wal``."""
    (folder / "store-v4").mkdir(parents=True)
    database = str(folder / "store-v4" / "records.sqlite")
    subprocess.run([sys.executable, "-c", WRITER, database, str(ROWS)], check=True)
    assert os.path.getsize(database + "-wal") > 0
    return database


def _files(database: str) -> dict[str, str]:
    """The database's and its ``-wal``'s contents, hashed (absent if gone)."""
    found = {}
    for suffix in ("", "-wal"):
        path = database + suffix
        found[suffix or "db"] = (hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
                                 if os.path.exists(path) else "absent")
    return found


def _uri(database: str) -> str:
    return pathlib.Path(os.path.abspath(database)).as_uri()


def _legacy(database: str) -> sqlite3.Connection:
    store = object.__new__(legacy_store.LegacyStore)
    store.database = database
    return store._open()


OPENERS: dict[str, Callable[[str], sqlite3.Connection | None]] = {
    "connect_read_only": lambda db: sqlite_read.connect_read_only(_uri(db), timeout=5),
    "cache_move": lambda db: cache_move._connect_read_only(os.path.dirname(os.path.dirname(db)), "store-v4"),
    "legacy_store": _legacy,
}


def test_a_normal_connection_closing_last_rewrites_the_store(tmp_path: pathlib.Path) -> None:
    """The control: what the openers must not do, shown on this Python's SQLite."""
    database = _store(tmp_path)
    before = _files(database)
    conn = sqlite3.connect(database)
    conn.execute("PRAGMA query_only = 1")
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == ROWS
    conn.close()
    after = _files(database)
    assert after["db"] != before["db"] and after["-wal"] == "absent"


@pytest.mark.parametrize("skip", [True, False], ids=["this Python's path", "the 3.11 path"])
@pytest.mark.parametrize("opener", OPENERS)
def test_a_read_leaves_the_store_and_its_wal_unchanged(
        tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, opener: str, skip: bool) -> None:
    if skip and not sqlite_read.CAN_SKIP_CHECKPOINT:
        pytest.skip("this Python can't skip the checkpoint (3.11): its path is the other case")
    if not skip:
        monkeypatch.setattr(sqlite_read, "CAN_SKIP_CHECKPOINT", False)
        monkeypatch.setattr(legacy_store, "CAN_SKIP_CHECKPOINT", False)
        monkeypatch.setattr(sqlite_read, "skip_checkpoint_on_close", lambda conn: None)
        monkeypatch.setattr(legacy_store, "skip_checkpoint_on_close", lambda conn: None)
    database = _store(tmp_path)
    before = _files(database)
    conn = OPENERS[opener](database)
    assert conn is not None
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == ROWS
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO t (v) VALUES (x'00')")
    conn.close()
    assert _files(database) == before


def test_the_3_11_path_opens_a_copy_without_its_shm(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A move's copy carries no ``-shm``; a read-only open makes one in the copy's writable folder."""
    monkeypatch.setattr(sqlite_read, "CAN_SKIP_CHECKPOINT", False)
    monkeypatch.setattr(sqlite_read, "skip_checkpoint_on_close", lambda conn: None)
    database = _store(tmp_path)
    if os.path.exists(database + "-shm"):
        os.remove(database + "-shm")
    before = _files(database)
    conn = OPENERS["cache_move"](database)
    assert conn is not None
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == ROWS
    conn.close()
    assert _files(database) == before

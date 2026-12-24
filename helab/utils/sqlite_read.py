"""Reading an SQLite store without ever rewriting it, on every supported Python.

A connection that closes last on a WAL database checkpoints: it copies the ``-wal`` into the database
file and deletes the ``-wal``. A read must never do that to a store (a move's verification, store-v3
beside store-v4, the cache CLI). Two things stop it:

- ``SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`` through ``sqlite3.Connection.setconfig``, Python 3.12 and later.
- ``mode=ro``: a read-only connection can't write the database file, so it never checkpoints. It still
  reads rows that are only in the ``-wal``, and may make a ``-shm`` beside it. Without a ``-shm`` it
  opens only where the folder is writable (it makes one), as a normal connection would.

Tested on Python 3.11 with SQLite 3.45 and 3.53 (2026-12-16): a normal connection under
``PRAGMA query_only`` checkpointed on close and deleted the ``-wal``; ``mode=ro`` left the database and
the ``-wal`` byte for byte as they were. ``immutable=1`` is not a substitute: it ignores the ``-wal``,
so it misses committed rows. ``tests/test_sqlite_read.py`` keeps that check.

Standard library only.
"""
from __future__ import annotations

import os
import pathlib
import sqlite3
import sys

# True where a connection can be told never to checkpoint on close (Python 3.12 and later). Without
# it, only a ``mode=ro`` connection is safe for reading a store.
CAN_SKIP_CHECKPOINT = sys.version_info >= (3, 12)


def skip_checkpoint_on_close(conn: sqlite3.Connection) -> None:
    """Tell ``conn`` never to checkpoint when it closes, where Python can (3.12 and later). On 3.11
    this does nothing: open with ``mode=ro`` there (``connect_read_only``)."""
    if sys.version_info >= (3, 12):
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)


def empty(database: str | os.PathLike[str]) -> bool:
    """Whether the file is there and holds nothing: SQLite, read only too, deletes the ``-wal`` beside such a database
    as it opens it, and the log may hold its records (``store_aside``). Ask before connecting."""
    try:
        return os.stat(database).st_size == 0
    except OSError:
        return False


def file_uri(database: str | os.PathLike[str]) -> str:
    """The ``file:`` URI of the very file every other call opens by this path. Percent-encoded, so "%", "?" or "#" in a
    folder's name aren't read as URI syntax. Not through ``os.path.abspath``: it drops a ``..`` after a link by its text
    alone, and the URI would name another folder's database than the one beside the files used."""
    return pathlib.Path(database).absolute().as_uri()


def connect_read_only(uri: str, timeout: float) -> sqlite3.Connection:
    """``uri`` (a ``file:`` URI, no query) opened with ``mode=ro`` under ``PRAGMA query_only``, and never
    checkpointing on close where Python can say so: it can't rewrite the store on any Python."""
    conn = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=timeout, isolation_level=None)
    try:
        skip_checkpoint_on_close(conn)
        conn.execute("PRAGMA query_only = 1")
    except BaseException:
        conn.close()
        raise
    return conn

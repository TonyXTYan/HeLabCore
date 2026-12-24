"""A store whose records are lost: kept whole beside a new one, never cleaned up.

The records database says which file holds which run's data. Without it nothing in the folder can be told from a killed
writer's leftovers, though a file may be the only copy of an archived run's raw pulses. So a store whose database is
missing, empty or damaged is renamed as a whole to ``<store>.kept-<date>-<time>-<4 hex>`` (``set_aside``) before SQLite
writes to it (opening an empty database deletes the ``-wal`` beside it), and a new store starts in its place. HeLab
never removes such a folder: ``kept_stores`` finds them for Settings › Cache and the notice.

One process at a time decides (``store.lock`` in the app folder), and looks again once it holds the lock: two helpers
may find the same store at once, and the second must not take the first one's new store. Every opening shares that lock
until its first read (``in_place``), so none gets one store's database with the other's log. A database that is only busy,
unreachable or of another layout is not lost. Standard library, ``sqlite_read`` and
``cache_locks`` only.
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import time
from typing import Iterator, TypedDict
import uuid

from helab.utils.sqlite_read import file_uri

DATABASE = "records.sqlite"
DATA_DIRS = ("datasets", "results", "raw", "txy")
# A file being written, and the empty mark beside a finished one until a row names it (``CacheStore._publish``).
TEMPORARY = "tmp-"
UNSAVED = "unsaved-"
LOCK_NAME = "store.lock"
LOCK_SECONDS = 10.0
_DATA_FILE = re.compile(r"[0-9a-f]{32}\.(?:blosc|hlb|npz)")
_KEPT = re.compile(r"store-v[0-9]+\.kept-[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")


class KeptStore(TypedDict):
    name: str
    path: str
    bytes: int


class NotKept(OSError):
    """The store couldn't be set aside; nothing was changed."""


class RecordsLost(Exception):
    """The store has data, or a records file, but no records to be read: why."""


def is_data(name: str) -> bool:
    """Whether ``name`` is a finished data file's (``CacheStore`` names them), not the system's or another program's."""
    return _DATA_FILE.fullmatch(name) is not None


def has_data(root: str) -> bool:
    """Whether the store holds a finished data file (one still marked too: its mark may have failed to go)."""
    for folder in DATA_DIRS:
        try:
            if any(map(is_data, os.listdir(os.path.join(root, folder)))):
                return True
        except (FileNotFoundError, NotADirectoryError):
            continue
    return False


def missing(root: str) -> str:
    """Why the store has no records database though it had one ("" if it has one, or is new): seen without SQLite."""
    database = os.path.join(root, DATABASE)
    sizes: list[int | None] = []
    for path in (database, database + "-wal"):
        try:
            sizes.append(os.stat(path).st_size)
        except FileNotFoundError:
            sizes.append(None)
    if sizes[0] or not (sizes[1] or has_data(root)):
        return ""
    return "its records file is missing" if sizes[0] is None else "its records file is empty"


def damaged(exc: sqlite3.Error) -> bool:
    """Whether SQLite says the file itself isn't a (whole) database: not busy, unreachable or a read that failed."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
    # (Python's own, without a code: text that isn't UTF-8, which HeLab never writes.)
    return any(text in str(exc) for text in ("malformed", "not a database", "decode to UTF-8"))


def check_meta(conn: sqlite3.Connection) -> None:
    """``RecordsLost`` unless ``meta``, which every answer rests on, reads as this HeLab writes it."""
    try:
        # (Read whole first: a row half way, held by the error's traceback, would keep the file open after ``close``.)
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
        meta = {str(key): json.loads(value) for key, value in rows}
    except (ValueError, TypeError) as exc:
        raise RecordsLost(f"its records file is damaged ({exc})") from exc
    if not isinstance(meta.get("layout_version"), int) or not isinstance(meta.get("store_id"), str):
        raise RecordsLost("its records file is damaged (it doesn't say which store it is)")


def problem(root: str) -> str:
    """Why the store's records are lost ("" if they aren't, or that can't be told now). A newer HeLab's never are."""
    if why := missing(root):
        return why
    database = os.path.join(root, DATABASE)
    if not os.path.exists(database):
        return ""
    try:
        conn = sqlite3.connect(f"{file_uri(database)}?mode=ro", uri=True, timeout=5)
        try:
            if (conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone() is None
                    or (row := conn.execute("SELECT value FROM meta WHERE key = 'layout_version'").fetchone()) is None):
                return "its records file has no records" if has_data(root) else ""
            layout = os.path.basename(os.path.normpath(root)).rpartition("store-v")[2]
            if str(row[0]).isdigit() and layout.isdigit() and int(row[0]) > int(layout):
                return ""
            check_meta(conn)
            found = str(conn.execute("PRAGMA quick_check(1)").fetchone()[0])
        finally:
            conn.close()
    except RecordsLost as exc:
        return str(exc)
    except UnicodeDecodeError as exc:  # (SQLite's own message for it quotes the damaged text.)
        return f"its records file is damaged ({exc})"
    except sqlite3.Error as exc:
        return f"its records file is damaged ({exc})" if damaged(exc) else ""
    return "" if found == "ok" else f"its records file is damaged ({found})"


@contextlib.contextmanager
def in_place() -> Iterator[None]:
    """While a store is being opened: no other process sets one aside meanwhile, for SQLite opens its files one by one,
    by path, up to the first read. Shared by every opening. Without the app folder nothing can be set aside either."""
    from helab.utils.app_dirs import app_folder
    from helab.utils.cache_locks import shared
    with contextlib.ExitStack() as stack:
        try:
            if not stack.enter_context(shared(os.path.join(app_folder(), LOCK_NAME), LOCK_SECONDS)):
                raise NotKept("another HeLab process is setting a damaged one aside")
        except NotKept:
            raise
        except OSError:
            pass
        yield


def set_aside(root: str) -> str:
    """Rename the store ``root`` out of the way if its records are lost (looked at again under the lock); its new
    path, or "" if there was nothing to do. ``NotKept`` if it can't be renamed (Windows: a file in it is open)."""
    from helab.utils.app_dirs import app_folder
    from helab.utils.cache_locks import FileLock
    lock = FileLock(os.path.join(app_folder(), LOCK_NAME))
    deadline = time.monotonic() + LOCK_SECONDS
    while not lock.try_lock(str(os.getpid())):
        if time.monotonic() >= deadline:
            raise NotKept("another HeLab process is looking at it")
        time.sleep(0.05)
    try:
        if not problem(root):
            return ""
        # (Only a separator at the end goes: ``normpath`` would also drop a ``..`` after a link, and name another folder.)
        store = root.rstrip(os.sep + (os.altsep or ""))
        kept = f"{store}.kept-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
        try:
            os.rename(store, kept)
        except OSError as exc:
            raise NotKept(exc.strerror or str(exc)) from exc
        return kept
    finally:
        with contextlib.suppress(OSError):
            lock.unlock()


def folder_of(root: str) -> str:
    """The cache folder the store ``root`` is in (a ``..`` after a link stays, as in ``sqlite_read.file_uri``)."""
    return str(pathlib.Path(root).absolute().parent)


def kept_stores(caches_dir: str) -> list[KeptStore]:
    """The stores set aside in the cache folder, oldest first, with their bytes on disk. Nothing is opened."""
    found: list[KeptStore] = []
    with contextlib.suppress(OSError):
        for entry in os.scandir(caches_dir):
            if _KEPT.fullmatch(entry.name) and entry.is_dir():  # (A link to it too, as the store was.)
                found.append({"name": entry.name, "path": entry.path, "bytes": folder_bytes(entry.path)})
    return sorted(found, key=lambda kept: kept["name"].partition(".kept-")[2])


def folder_bytes(folder: str) -> int:
    """Bytes of the regular files under ``folder`` (links aren't followed)."""
    total = 0
    for top, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                info = os.lstat(os.path.join(top, name))
                total += info.st_size if stat.S_ISREG(info.st_mode) else 0
    return total

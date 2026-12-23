"""Moving the disk cache folder, and recovering a move a crash interrupted (roadmap S9).

A move is recorded in ``cache-move.json`` in the per-user app folder (outside every cache)
before anything is touched, and after each step:

- rename (same disk): ``started`` → ``renamed`` → ``setting_updated``
- copy (another disk): ``started`` → ``copied`` → ``verified`` → ``setting_updated`` → ``old_deleted``

The **cutover** is the ``dir_caches`` setting naming the destination, saved and synced; the
source is deleted only after it is recorded. Recovery (:func:`recover`) checks the folders
themselves and uses the step only where they can't tell. Every action is idempotent, so a
crash during recovery is recovered the same way next time.

**What is deleted** of a copied cache's old folder: its files one by one, each only if this move copied it (its list
``cache-move.files.json``, beside the record: size, modification time and SHA-256) and it hasn't changed since, the
databases last; then the folders that are empty. The folder itself is known by a marker the move put in it: its path
may name another folder or disk by then. Sizes aren't enough to trust the copy (a power cut can leave a file with its
size and no data), so each copied file is flushed to the disk and read back before ``verified``, and a recovery,
which runs at a later start, reads the copy again before it deletes anything. Whatever can't be shown to be in the
new cache stays, and the user is told where; a move recorded by a HeLab without the list deletes nothing.

**Which folder is the cache**: until the setting names the new folder, a doubt about it leaves the old one the cache.
From then on HeLab may have saved to the new one, so it stays the cache while its disk is away; only damage to it, with
the old folder still whole, goes back.

**Two stores** (caching v2): a cache folder may hold store-v3 and store-v4. The whole folder moves;
the newest layout present is the **primary** store (``primary``): its ``store_id`` tells the folders
apart, and only it is checkpointed before a copy (store-v3 beside a store-v4 is never written: it is
copied with its ``-wal`` as it stands). The record keeps every store's id (``store_ids``) and the
copy is verified store by store. Connections here never checkpoint on close.

The pure-Python parts run in an isolated helper (check, move, cleanup, abort) or at startup;
nothing here starts Qt. ``crash`` hooks let tests stop a move after any meaningful transition.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import stat
import sys
import time
from typing import Any, Callable, Iterable

from helab.io_ops.events import MoveCheckFields
from helab.utils import cache_location
from helab.utils import sqlite_read, store_v4
from helab.utils.cache_store import LAYOUT_VERSION, STORE_DIRNAME
from helab.utils.number_format import byte_size

RECORD_NAME = "cache-move.json"
FILES_NAME = "cache-move.files.json"  # What the move copied (``Files``).
TRIES = 5  # Starts that try to delete what is left of an old folder.
RENAME, COPY = "rename", "copy"
# Not a move: the target already holds a HeLab cache, to use as it is.
ADOPT = "adopt"
STEPS = {RENAME: ("started", "renamed", "setting_updated"),
         COPY: ("started", "copied", "verified", "setting_updated", "old_deleted")}
# SQLite's shared-memory index is rebuilt when the database opens; it is never copied.
SKIP_SUFFIXES = ("-shm",)
# What the system keeps beside other files (macOS writes and removes ``._name`` with ``name`` on a disk that can't hold
# its attributes): neither copied nor worth keeping.
SYSTEM_FILES = (".DS_Store", "Thumbs.db", "desktop.ini")
CHUNK = 4 * 1024 * 1024

Crash = Callable[[str], None]
# A copied file by its path in the cache folder ("/" between names): size, modification time (ns), SHA-256.
Files = dict[str, tuple[int, int, str]]


def _no_crash(point: str) -> None:
    pass


class MoveError(Exception):
    """A move that can't go on, in plain words for the user."""


class MoveCancelled(Exception):
    pass


# The move record

def record_path(app_dir: str) -> str:
    return os.path.join(app_dir, RECORD_NAME)


def read_record(app_dir: str) -> dict[str, Any] | None:
    try:
        with open(record_path(app_dir), encoding="utf-8") as file:
            record = json.load(file)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        # Written atomically, so a record is whole or absent; anything else isn't ours.
        return None
    if not (isinstance(record, dict) and record.get("method") in STEPS
            and record.get("step") in STEPS[record["method"]]
            and all(isinstance(record.get(key), str) for key in ("from", "to", "store_id"))):
        return None
    return record


def write_record(app_dir: str, record: dict[str, Any]) -> None:
    _write_json(app_dir, RECORD_NAME, record)


def _write_json(app_dir: str, name: str, data: dict[str, Any]) -> None:
    """Atomically: a temp file, fsync, then rename over the old one."""
    os.makedirs(app_dir, exist_ok=True)
    path = os.path.join(app_dir, name)
    with open(path + ".tmp", "w", encoding="utf-8") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(path + ".tmp", path)
    _fsync_dir(app_dir)


def write_files(app_dir: str, record: dict[str, Any], files: Files, folders: list[str]) -> None:
    _write_json(app_dir, FILES_NAME, {"id": record["id"], "files": files, "folders": folders})


def read_files(app_dir: str, record: dict[str, Any]) -> tuple[Files, list[str]] | None:
    """What this move copied (its files and folders), or None: a move recorded by a HeLab that kept no list."""
    try:
        with open(os.path.join(app_dir, FILES_NAME), encoding="utf-8") as file:
            data = json.load(file)
        if not record.get("id") or data["id"] != record["id"]:
            return None
        files = {str(name): (int(size), int(changed), str(digest)) for name, (size, changed, digest) in data["files"].items()}
        folders = [str(name) for name in data["folders"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if any(os.path.isabs(name) or ".." in name.split("/") for name in (*files, *folders)):
        return None  # (Never a path outside the folder.)
    return files, folders


def set_step(app_dir: str, record: dict[str, Any], step: str) -> dict[str, Any]:
    record = {**record, "step": step}
    write_record(app_dir, record)
    return record


def delete_record(app_dir: str) -> None:
    try:
        os.remove(record_path(app_dir))
    except FileNotFoundError:
        pass
    _forget_files(app_dir)
    _fsync_dir(app_dir)


def _forget_files(app_dir: str) -> None:
    try:
        os.remove(os.path.join(app_dir, FILES_NAME))
    except OSError:
        pass  # Without its record it means nothing; the next move writes its own.


def _fsync_dir(path: str) -> None:
    if os.name == "nt":
        return  # Directories can't be opened for fsync on Windows; the rename is durable there.
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fsync_file(descriptor: int) -> None:
    try:
        os.fsync(descriptor)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS):  # (A share that can't: nothing better to do.)
            raise


def _flush_disk(path: str) -> None:
    """macOS: have the drive itself write what it was sent (``fsync`` there stops at the drive's own memory)."""
    if sys.platform == "darwin":
        import fcntl
        try:
            with open(path, "rb") as file:
                fcntl.fcntl(file.fileno(), fcntl.F_FULLFSYNC)
        except OSError:
            pass


def sha256(path: str) -> str:
    """A file's SHA-256, read from its disk where the OS can be asked to (Linux, macOS), not from its memory of a
    write just made."""
    found = hashlib.sha256()
    with open(path, "rb", buffering=0) as file:
        try:
            if sys.platform == "linux":
                os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            elif sys.platform == "darwin":
                import fcntl
                fcntl.fcntl(file.fileno(), fcntl.F_NOCACHE, 1)
        except OSError:
            pass
        while block := file.read(CHUNK):
            found.update(block)
    return found.hexdigest()


# The store, read without opening it for writing

# The store folders a cache folder may hold, newest layout first, with their layouts.
STORES = ((store_v4.DIRNAME, store_v4.LAYOUT), (STORE_DIRNAME, LAYOUT_VERSION))


def _database(cache_dir: str, dirname: str) -> str:
    return os.path.join(cache_dir, dirname, "records.sqlite")


def primary(cache_dir: str, name: str | None = None) -> str:
    """The folder name of the primary store in ``cache_dir``: ``name`` (the live store's, when the move
    was told it: C2-6) if it is there, else the newest store there (store-v3 when there is none)."""
    if name is not None and os.path.isfile(_database(cache_dir, name)):
        return name
    return next((found for found, _ in STORES if os.path.isfile(_database(cache_dir, found))), STORE_DIRNAME)


def dirname_for(layout: int | None) -> str | None:
    """The store folder of a layout (``cache_store.live_layout()``), None when not given or unknown."""
    return next((name for name, found in STORES if found == layout), None)


def _connect_read_only(cache_dir: str, dirname: str | None = None) -> sqlite3.Connection | None:
    """A store's database for reading only (the primary one unless ``dirname``), or None if there is
    none (never created here). On Python 3.12 and later, opened normally with ``query_only`` and never
    checkpointing on close, so reading never rewrites the database. On 3.11, which can't say that,
    opened with ``mode=ro`` (``utils/sqlite_read``): a copy carries no ``-shm``, and a read-only open
    makes one where the folder is writable, as the copy's is."""
    database = _database(cache_dir, dirname or primary(cache_dir))
    if not os.path.isfile(database) or sqlite_read.empty(database):
        return None
    from helab.utils.sqlite_read import CAN_SKIP_CHECKPOINT, connect_read_only, skip_checkpoint_on_close
    if not CAN_SKIP_CHECKPOINT:
        return connect_read_only(pathlib.Path(os.path.abspath(database)).as_uri(), timeout=5)
    conn = sqlite3.connect(database, timeout=5)
    skip_checkpoint_on_close(conn)
    conn.execute("PRAGMA query_only = 1")
    return conn


def _passenger(cache_dir: str, dirname: str, name: str | None = None) -> bool:
    """store-v3 beside a primary store-v4: read only through ``LegacyStore`` (caching v2), never
    checkpointed. (With the switch off, store-v3 is the primary, and a store-v4 left from a developer's
    run is the one carried along.)"""
    return dirname == STORE_DIRNAME and primary(cache_dir, name) != STORE_DIRNAME


def _store_id(cache_dir: str, dirname: str, layout: int, name: str | None = None) -> str | None:
    if _passenger(cache_dir, dirname, name):
        from helab.utils.legacy_store import LegacyStore, LegacyUnavailable
        try:
            with LegacyStore(os.path.join(cache_dir, dirname)) as legacy:
                return legacy.store_id
        except LegacyUnavailable:
            return None
    try:
        conn = _connect_read_only(cache_dir, dirname)
        if conn is None:
            return None
        try:
            meta = {key: json.loads(value) for key, value in conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('store_id', 'layout_version')")}
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        return None
    if meta.get("layout_version") != layout or not isinstance(meta.get("store_id"), str):
        return None
    return str(meta["store_id"])


def store_ids_at(cache_dir: str) -> dict[str, str]:
    """Every readable store's ``store_id`` in ``cache_dir``, by folder name."""
    return {name: found for name, layout in STORES if (found := _store_id(cache_dir, name, layout)) is not None}


def store_id_at(cache_dir: str, name: str | None = None) -> str | None:
    """The ``store_id`` of the primary store in ``cache_dir`` if it holds one with its layout, else None."""
    chosen = primary(cache_dir, name)
    return _store_id(cache_dir, chosen, dict(STORES)[chosen], name)


def valid_at(cache_dir: str, store_id: str, name: str | None = None) -> bool:
    return store_id_at(cache_dir, name) == store_id


def verify(cache_dir: str, store_id: str, store_ids: dict[str, str] | None = None, name: str | None = None) -> str:
    """Why the copy in ``cache_dir`` isn't the cache ``store_id`` (its primary store's), or "" if it is:
    each store (the primary; and every one ``store_ids`` names, from the move's record) has a database
    passing ``integrity_check``, with the same id and layout, and every file its rows name exists with
    its recorded size."""
    wanted = {primary(cache_dir, name): store_id, **(store_ids or {})}
    for dirname, expected in wanted.items():
        problem = _verify_store(cache_dir, dirname, expected, name)
        if problem:
            return problem
    return ""


def _verify_store(cache_dir: str, dirname: str, store_id: str, name: str | None = None) -> str:
    files: list[tuple[str, int]]
    if _passenger(cache_dir, dirname, name):
        from helab.utils.legacy_store import LegacyStore, LegacyUnavailable
        try:
            with LegacyStore(os.path.join(cache_dir, dirname)) as legacy:
                if not legacy.integrity_ok():
                    return "the copied database is damaged"
                files = legacy.named_files()
        except LegacyUnavailable as exc:
            return f"the copied database can't be read ({exc})"
        return _check_files(cache_dir, dirname, store_id, files, name)
    try:
        conn = _connect_read_only(cache_dir, dirname)
        if conn is None:
            return "the copied cache has no database"
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return "the copied database is damaged"
            files = conn.execute("SELECT file, bytes FROM datasets UNION ALL "
                                 "SELECT file, bytes FROM pending_saves").fetchall()
            # (Saved results' files are ``results/<name>``, beside ``datasets/``, and raw layers'
            # ``raw/<name>``, and TXY segments' ``txy/<name>``; a store from before result caching has no such
            # tables.)
            for table in ("results", "pending_results", "raw_layers", "txy_segments"):
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                                (table,)).fetchone() is not None:
                    files += conn.execute(f"SELECT file, bytes FROM {table}").fetchall()
            if any(column[1] == "parts" for column in conn.execute("PRAGMA table_info(pending_saves)")):
                # (A waiting layer unit's segment files.)
                files += [(str(part["file"]), int(part["bytes"])) for (parts,) in conn.execute(
                    "SELECT parts FROM pending_saves") for part in json.loads(parts or "[]")]
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        return f"the copied database can't be read ({exc})"
    return _check_files(cache_dir, dirname, store_id, files, name)


def _check_files(cache_dir: str, dirname: str, store_id: str, files: list[tuple[str, int]],
                 name: str | None = None) -> str:
    if _store_id(cache_dir, dirname, dict(STORES)[dirname], name) != store_id:
        return "the copied database is not the same cache"
    root = os.path.join(cache_dir, dirname)
    datasets = os.path.join(root, "datasets")
    for file, size in files:
        path = (os.path.join(root, *file.split("/")) if "/" in file else os.path.join(datasets, file))
        try:
            if os.path.getsize(path) != int(size):
                return f"a copied data file has the wrong size ({file})"
        except OSError:
            return f"a data file is missing from the copy ({file})"
    return ""


def _primary(record: dict[str, Any]) -> str | None:
    """The move's primary store folder (a record from before C2-6 has none: the newest there)."""
    found = record.get("primary")
    return found if isinstance(found, str) and found in dict(STORES) else None


def _record_ids(record: dict[str, Any]) -> dict[str, str] | None:
    """The move's other stores' ids (a record from before two stores has none)."""
    found = record.get("store_ids")
    return {str(k): str(v) for k, v in found.items()} if isinstance(found, dict) else None


def checkpoint(cache_dir: str, name: str | None = None) -> None:
    """Write everything committed into the primary store's ``records.sqlite`` and empty the WAL, so
    the copy needs no ``-wal`` file. Every helper has stopped, so nothing else holds it. (An older
    store beside it is copied as it stands, its ``-wal`` included: never written from here.)"""
    database = _database(cache_dir, primary(cache_dir, name))
    if not os.path.isfile(database) or sqlite_read.empty(database):
        return
    try:
        conn = sqlite3.connect(database, timeout=5)
        try:
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise MoveError(f"the cache database couldn't be prepared for copying ({exc})") from exc
    if busy:
        raise MoveError("the cache is still in use; try again in a moment")


# Checks

def folder_bytes(path: str) -> int:
    total = 0
    for folder, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def _existing(path: str) -> str:
    """``path``, or its nearest existing parent."""
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def _is_link(path: str) -> bool:
    """A symbolic link or, on Windows, a junction."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) == getattr(
        stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def first_link(folder: str) -> str:
    """A link below ``folder`` ("" if none): a copy would leave out what a linked folder holds."""
    for current, folders, files in os.walk(folder):
        for name in (*folders, *files):
            if _is_link(os.path.join(current, name)):
                return os.path.join(current, name)
    return ""


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def same_disk(source: str, target: str) -> bool:
    return os.stat(source).st_dev == os.stat(_existing(target)).st_dev


def check_target(source: str, target: str, app_dir: str = "", layout: int | None = None) -> MoveCheckFields:
    """Whether the cache in ``source`` can move to ``target``: ``problem`` ("" if it can, else
    why, in plain words), ``bytes`` to move, ``free`` space there and the ``method``.
    A target that already holds a HeLab cache (``layout``: the live store's) is used as it is
    (``ADOPT``), nothing moved: e.g. one HeLab stopped using while its drive was away.
    ``app_dir`` holds the move's record and locks, which must stay put: a cache folder
    containing it can't be moved."""
    size = folder_bytes(source)
    result: MoveCheckFields = {"bytes": size, "free": None, "method": "", "problem": ""}
    name = os.path.basename(os.path.normpath(target)) or target

    def refuse(problem: str) -> MoveCheckFields:
        result["problem"] = problem
        return result
    if not os.path.isabs(target):
        return refuse("Choose a full folder path.")
    if app_dir and (_inside(app_dir, source) or _inside(app_dir, target)):
        return refuse(f"The cache folder contains HeLab's own folder ({app_dir}), which can't move with it. "
                      "Move the cache by hand while HeLab is closed, or choose its folder again.")
    if _inside(target, source):
        return refuse("The new folder can't be inside the current cache folder.")
    adopt = False
    if os.path.exists(target):
        if not os.path.isdir(target):
            return refuse(f"{target} is a file, not a folder.")
        adopt = store_id_at(target, dirname_for(layout)) is not None
        if os.listdir(target) and not adopt:
            return refuse(f"'{name}' isn't empty. Choose an empty or new folder.")
        if adopt and any(found.startswith(MARKER) for found in os.listdir(target)) and (
                problem := verify(target, str(store_id_at(target, dirname_for(layout))), store_ids_at(target),
                                  dirname_for(layout))):
            return refuse(f"'{name}' holds what an interrupted cache move left, and it isn't whole ({problem}). "
                          "Choose another folder.")
    if problem := cache_location.cache_location_problem(target):
        return refuse(f"'{name}' is {problem}, where the cache can't work safely.")
    parent = _existing(target)
    probe = os.path.join(parent, f".helab-probe-{os.getpid()}")
    try:
        with open(probe, "w", encoding="utf-8"):
            pass
        os.remove(probe)
    except OSError:
        return refuse(f"HeLab can't write to '{os.path.basename(parent) or parent}'.")
    if adopt:
        result["method"] = ADOPT
        return result
    method = RENAME if same_disk(source, target) else COPY
    result["method"] = method
    free = shutil.disk_usage(parent).free
    result["free"] = free
    if method == COPY and (link := first_link(source)):
        return refuse(f"The cache folder holds a link ({link}), which a move to another disk would leave behind. "
                      "Put the folder it leads to in its place first.")
    if method == COPY and free < size:
        volume = os.path.basename(_mount(parent)) or _mount(parent)
        return refuse(f"Not enough space on '{volume}': needs {byte_size(size, 'disk')}, {byte_size(free, 'disk')} free.")
    return result


def _mount(path: str) -> str:
    path = os.path.abspath(path)
    while not os.path.ismount(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


# The move (in a helper; the cutover is the app's)

def staging_path(target: str) -> str:
    """Where a copy is made before it takes the target's name: a sibling, so the final rename is
    on the same disk. Only HeLab writes there, so undoing a copy never deletes anything else."""
    parent, name = os.path.split(os.path.normpath(target))
    return os.path.join(parent, f".{name}.helab-moving")


MARKER = ".helab-move-"


def marker_name(move_id: str) -> str:
    return f"{MARKER}{move_id}"


def old_marker_name(move_id: str) -> str:
    """The old folder's own marker, never copied: what tells it from the copy, from a backup of the cache and from
    anything else that has its path later."""
    return f"{MARKER}from-{move_id}"


def _system_file(name: str) -> bool:
    return name in SYSTEM_FILES or name.startswith("._")


def _is_old(record: dict[str, Any]) -> bool:
    """Whether the folder at the old path is still the old folder: it has its marker, and isn't the copy by another
    path (a second drive letter or mount). A record from before the marker says nothing about it: yes."""
    if not record.get("marks"):
        return True
    return (os.path.isfile(os.path.join(record["from"], old_marker_name(str(record["id"]))))
            and not any(_same_file(record["from"], path) for path in (_staging(record), record["to"])))


def _staging(record: dict[str, Any]) -> str:
    return str(record.get("staging") or staging_path(record["to"]))


def _unmark(record: dict[str, Any]) -> None:
    """The old folder is just the cache again (a stray marker is harmless)."""
    if record.get("id"):
        try:
            os.remove(os.path.join(record["from"], old_marker_name(str(record["id"]))))
        except OSError:
            pass


def owned(path: str, record: dict[str, Any]) -> bool:
    """Whether ``path`` is this move's copy: it holds the marker the move put in the staging
    folder it created. Nothing else is ever deleted as "the copy"."""
    return bool(record.get("id")) and os.path.isfile(os.path.join(path, marker_name(str(record["id"]))))


def start(source: str, target: str, app_dir: str, method: str, move_id: str = "",
          layout: int | None = None) -> dict[str, Any]:
    """Record the move before touching anything; the store's id tells the folders apart later,
    and ``id`` this move from any other (a later move's record is never touched)."""
    if read_record(app_dir) is not None:
        raise MoveError("an earlier cache move hasn't finished (restart HeLab to finish it)")
    # The live store is the primary when the caller says which (``cache_store.live_layout()``, C2-6).
    name = primary(source, dirname_for(layout))
    store_id = store_id_at(source, name)
    if store_id is None:
        raise MoveError("the current cache folder has no readable cache to move")
    if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
        raise MoveError(f"'{os.path.basename(os.path.normpath(target))}' isn't empty anymore")
    record = {"from": source, "to": target, "method": method, "step": "started", "store_id": store_id,
              "store_ids": store_ids_at(source), "primary": name, "id": move_id or os.urandom(8).hex(),
              "staging": staging_path(target), "marks": method == COPY}  # (The old folder gets a marker of its own.)
    write_record(app_dir, record)
    return record


def move(record: dict[str, Any], app_dir: str, progress: Callable[[int, int], None],
         cancelled: Callable[[], bool], crash: Crash = _no_crash) -> dict[str, Any]:
    """Rename, or checkpoint, copy and verify; returns the record at ``renamed``/``verified``.
    Raises :class:`MoveError` or :class:`MoveCancelled` before the cutover; the caller then
    calls :func:`abort`."""
    source, target = record["from"], record["to"]
    crash("started")
    if record["method"] == RENAME:
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if os.path.isdir(target):
                os.rmdir(target)  # Empty (checked): a rename needs the name free on Windows.
            os.rename(source, target)
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                raise MoveError("the folders are on different disks after all; try again") from exc
            raise MoveError(f"the cache folder couldn't be renamed ({exc.strerror or exc})") from exc
        crash("rename")
        record = set_step(app_dir, record, "renamed")
        crash("renamed")
        return record
    staging = record.get("staging") or staging_path(target)
    try:
        os.makedirs(os.path.dirname(staging), exist_ok=True)
        os.mkdir(staging)  # Created by this move, exclusively; then marked as its own.
    except FileExistsError:
        raise MoveError(f"a folder is in the way ({staging}); delete it and try again") from None
    for folder, name in ((staging, marker_name(str(record["id"]))), (source, old_marker_name(str(record["id"])))):
        with open(os.path.join(folder, name), "w", encoding="utf-8"):
            pass
    checkpoint(source, _primary(record))
    files: Files = {}
    folders: list[str] = []
    # (Half of the progress: the other half is reading the copy back.)
    _copy_tree(source, staging, lambda done, total: progress(done, 2 * total), cancelled, files, folders,
               old_marker_name(str(record["id"])))
    # The copy takes the target's name only if the target is still empty (or absent).
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(target):
            os.rmdir(target)
        os.rename(staging, target)
    except OSError as exc:
        raise MoveError(f"'{os.path.basename(os.path.normpath(target))}' isn't empty anymore "
                        f"({exc.strerror or exc})") from exc
    _fsync_dir(os.path.dirname(target))
    _flush_disk(os.path.join(target, marker_name(str(record["id"]))))
    crash("copy")
    record = set_step(app_dir, record, "copied")
    crash("copied")
    if cancelled():
        raise MoveCancelled()
    problem = verify(target, record["store_id"], _record_ids(record), _primary(record))
    size = sum(found[0] for found in files.values())
    done = size
    for name, (bytes_, _, digest) in files.items():
        if problem:
            break
        if cancelled():
            raise MoveCancelled()
        try:
            if sha256(_path(target, name)) != digest:
                problem = f"a copied file doesn't hold what was copied ({name})"
        except OSError as exc:
            problem = f"a copied file can't be read ({name}: {exc.strerror or exc})"
        done += bytes_
        progress(done, 2 * size)
    if problem:
        raise MoveError(f"The copy failed verification: {problem}.")
    crash("verify")
    write_files(app_dir, record, files, folders)
    record = set_step(app_dir, record, "verified")
    crash("verified")
    return record


def _path(folder: str, name: str) -> str:
    """A listed file's path in ``folder``."""
    return os.path.join(folder, *name.split("/"))


def _copy_tree(source: str, target: str, progress: Callable[[int, int], None], cancelled: Callable[[], bool],
               copied: Files, copied_folders: list[str], skip: str) -> None:
    """Copy all but ``skip`` (the old folder's marker), each file flushed to its disk; ``copied`` and
    ``copied_folders`` get what was."""
    total = folder_bytes(source)
    done = 0
    os.makedirs(target, exist_ok=True)
    for folder, dirs, files in os.walk(source):
        dirs.sort()
        below = os.path.relpath(folder, source)
        parts = [] if below == os.curdir else below.split(os.sep)
        destination = os.path.join(target, *parts)
        os.makedirs(destination, exist_ok=True)
        if parts:
            copied_folders.append("/".join(parts))
        for name in sorted(files):
            if cancelled():
                raise MoveCancelled()
            if name.endswith(SKIP_SUFFIXES) or _system_file(name) or (not parts and name == skip):
                continue
            path = os.path.join(folder, name)
            try:
                found = _copy_file(path, os.path.join(destination, name))
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise MoveError("The disk filled up while copying the cache.") from exc
                raise MoveError(f"Copying {name} failed: {exc.strerror or exc}") from exc
            copied["/".join([*parts, name])] = found
            done += found[0]
            progress(done, total)
    for name in reversed(["", *copied_folders]):  # (Once each has everything in it.)
        _fsync_dir(_path(target, name) if name else target)


def _copy_file(source: str, target: str) -> tuple[int, int, str]:
    """Copy a file with its times and flush it to its disk; its size, modification time and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    with open(source, "rb", buffering=0) as reading, open(target, "xb", buffering=0) as writing:
        before = os.fstat(reading.fileno())
        while block := reading.read(CHUNK):
            digest.update(block)
            view = memoryview(block)
            while view:
                view = view[writing.write(view):]
            size += len(block)
        after = os.fstat(reading.fileno())
        _fsync_file(writing.fileno())
    if size != before.st_size or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise OSError(errno.EBUSY, "it changed while it was copied")
    shutil.copystat(source, target)
    return size, before.st_mtime_ns, digest.hexdigest()


def abort(app_dir: str, record: dict[str, Any], *, before_cutover: bool = False) -> list[str]:
    """Undo a move before its cutover, then delete the record. A copy is deleted (its staging
    folder, or the target once it took that name: only ever HeLab's own copy); a rename is
    renamed back. ``before_cutover``: a verified copy whose setting couldn't be saved is
    discarded too. Returns folders left for the user; the record then stays for recovery."""
    if record["step"] in ("setting_updated", "old_deleted"):
        return []  # After the cutover: never undone.
    left: list[str] = []
    if record["method"] == RENAME:
        if (not valid_at(record["from"], record["store_id"], _primary(record))
                and valid_at(record["to"], record["store_id"], _primary(record))):
            try:
                os.rename(record["to"], record["from"])
            except OSError:
                return [record["to"]]
    else:
        steps = ("started", "copied", "verified") if before_cutover else ("started", "copied")
        if record["step"] in steps:
            left = _remove_copy(record)
            if not left:
                _unmark(record)
    if not left:
        delete_record(app_dir)
    return left


def _remove_copy(record: dict[str, Any]) -> list[str]:
    """Delete this move's copy (the staging folder, or the target once it took that name), only
    where this move's marker shows it is the copy, and where the old folder still holds all it does (else it
    stays, and is among those returned)."""
    return [path for path in _copies(record) if _only_in(path, record) or not _remove_owned(path, record)]


def _copies(record: dict[str, Any]) -> list[str]:
    """The folders that hold this move's copy: the staging folder, or the target once it took that name."""
    return [path for path in (_staging(record), record["to"])
            if owned(path, record) and not _inside(path, record["from"])]


def _only_in(copy: str, record: dict[str, Any]) -> str:
    """Why this move's unchecked copy may hold something the old folder doesn't ("" if it can't)."""
    source = str(record["from"])
    marker = marker_name(str(record["id"]))
    found = [os.path.relpath(os.path.join(folder, name), copy) for folder, _, names in os.walk(copy) for name in names]
    if not [name for name in found if name != marker]:
        return ""
    if not record.get("marks"):
        return f"an older HeLab made it, and nothing shows that {source} is still the folder it was made from"
    if not _is_old(record) or not valid_at(source, record["store_id"], _primary(record)):
        return f"{source} isn't there or can't be read (is its drive connected?)"
    for name in found:
        if name == marker or _part_of_database(name):
            continue  # (The database is ``valid_at``'s.)
        try:
            if os.path.getsize(os.path.join(source, name)) >= os.path.getsize(os.path.join(copy, name)):
                continue
        except OSError:
            pass
        return f"it holds {name}, which {source} doesn't"
    return ""


def _part_of_database(name: str) -> bool:
    return name.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm"))


def _remove_owned(path: str, record: dict[str, Any]) -> bool:
    """Delete a copy this move made; whether it is gone. The databases go first, so a part of it is never taken for a
    cache, and the marker last, so the next start knows what is left."""
    marker = os.path.join(path, marker_name(str(record["id"])))
    found = [os.path.join(folder, name) for folder, _, names in os.walk(path) for name in names]
    try:
        for file in sorted(found, key=lambda file: not _part_of_database(file)):
            if file != marker:
                _remove(file)
        for folder, names, _ in os.walk(path, topdown=False):
            for name in names:
                child = os.path.join(folder, name)
                if _is_link(child):
                    os.remove(child)
                else:
                    os.rmdir(child)
        _remove(marker)
        os.rmdir(path)
    except OSError:
        return not os.path.exists(path)
    return True


def _remove(path: str) -> None:
    """Delete a file, one marked read-only too (which Windows won't delete as it is)."""
    try:
        os.remove(path)
    except PermissionError:
        if sys.platform != "win32":
            raise
        os.chmod(path, stat.S_IWRITE)
        os.remove(path)


def store_at(record: dict[str, Any]) -> str:
    """Which of the move's folders holds the store now ("" if neither)."""
    for path in (record["from"], record["to"]):
        if valid_at(path, record["store_id"], _primary(record)):
            return str(path)
    return ""


def cutover(app_dir: str, record: dict[str, Any], write_setting: Callable[[str], bool],
            crash: Crash = _no_crash) -> dict[str, Any] | None:
    """Point the setting at the destination: written and synced first, then recorded. None if
    the setting couldn't be saved (still before the cutover)."""
    if not write_setting(record["to"]):
        return None
    crash("setting")
    record = set_step(app_dir, record, "setting_updated")
    crash("setting_updated")
    return record


def undo_rename(app_dir: str, record: dict[str, Any]) -> bool:
    """A rename whose setting couldn't be saved: rename it back. False if that fails too; the
    record then stays, HeLab uses the destination this session and the next start repairs the
    setting (the store is valid at the destination only)."""
    try:
        os.rename(record["to"], record["from"])
    except OSError:
        return False
    try:
        delete_record(app_dir)
    except OSError:
        pass  # Renamed back; the next start finds the store at the source and deletes the record.
    return True


def cleanup(app_dir: str, record: dict[str, Any], crash: Crash = _no_crash) -> list[str]:
    """``finish``, only the folder left for the next start."""
    return finish(app_dir, record, crash)[0]


def finish(app_dir: str, record: dict[str, Any], crash: Crash = _no_crash,
           keep: Iterable[str] = ()) -> tuple[list[str], str]:
    """After the cutover: delete the old folder (copy only: ``_delete_old``, all but the files ``keep`` names), then
    the record. Returns the folder if something in it couldn't be deleted (the record then stays, so the next start
    goes on), and why something in it was kept, in plain words ("" if nothing was)."""
    if record["step"] not in ("setting_updated", "old_deleted"):
        return [], ""  # Before the cutover: nothing may be deleted, and the record is still needed.
    kept = ""
    if record["method"] == COPY and record["step"] == "setting_updated":
        if not valid_at(record["to"], record["store_id"], _primary(record)):
            return [], (f"The new folder {record['to']} can't be read now, so the old folder {record['from']} was "
                        "kept. HeLab looks again at the next start.")
        left, kept = _delete_old(app_dir, record, frozenset(keep), crash)
        crash("cleanup")
        if left:
            return left, kept
        record = set_step(app_dir, record, "old_deleted")
        crash("old_deleted")
    if record.get("id"):
        try:
            os.remove(os.path.join(record["to"], marker_name(str(record["id"]))))
        except OSError:
            pass  # A stray marker in the cache folder is harmless.
    delete_record(app_dir)
    return [], kept


def _delete_old(app_dir: str, record: dict[str, Any], keep: frozenset[str], crash: Crash) -> tuple[list[str], str]:
    """Delete from the old folder the files this move copied (the module's docstring); as ``finish`` returns."""
    source, target = record["from"], record["to"]
    if not os.path.lexists(source):
        return [], ""
    listed = read_files(app_dir, record)
    if listed is None:
        return [], (f"The old folder {source} was kept: an older HeLab began this move, without a list of what it "
                    "copied. Delete it yourself once you have seen that the new cache has everything.")
    if not _is_old(record) or _inside(source, target) or _inside(target, source):
        return [], f"{source} was left alone: the folder there now isn't the old cache folder."
    files, folders = listed
    stuck: set[str] = set()
    real = os.path.realpath(source)
    parents: dict[str, bool] = {}

    def in_place(name: str) -> bool:
        """Whether the folder ``name`` is in is really there, not through a link put in its place."""
        parent = name.rpartition("/")[0]
        if parent not in parents:
            path = _path(real, parent) if parent else real
            parents[parent] = os.path.normcase(os.path.realpath(path)) == os.path.normcase(path)
        return parents[parent]

    def as_copied(name: str) -> bool:
        """Whether ``name`` is still the file that was copied. (With another date, by its contents: a FAT disk's shift
        with the clock.)"""
        if name not in files:
            return False
        size, changed, digest = files[name]
        try:
            found = os.lstat(_path(source, name))
            return stat.S_ISREG(found.st_mode) and found.st_size == size and (
                found.st_mtime_ns == changed or sha256(_path(source, name)) == digest)
        except OSError:
            return False
    # The databases last: until then, what is left is still known as this cache.
    for name in sorted(files, key=lambda name: (_part_of_database(name), name)):
        path = _path(source, name)
        side = [f"{path}-wal", f"{path}-shm"] if name.endswith(".sqlite") else []
        if os.path.lexists(path):
            if name in keep or not as_copied(name) or not in_place(name) or _same_file(path, _path(target, name)):
                continue
            if side and _size(side[0]) and not as_copied(f"{name}-wal"):
                continue  # (Written to since: its last rows are only here.)
        elif not (side and in_place(name) and not _size(side[0])):
            continue  # (Deleted before an interruption. What SQLite made beside a database may still be there.)
        try:
            for made in (path, *side):
                if os.path.lexists(made):
                    _remove(made)
        except OSError:
            stuck.update((path, *side))
        crash("file-deleted")
    rest = [os.path.join(folder, name) for folder, _, names in os.walk(source) for name in names]
    system = [path for path in rest if _system_file(os.path.basename(path))]
    marker = os.path.join(source, old_marker_name(str(record["id"])))
    others = [path for path in rest if path not in stuck and path not in system and path != marker]
    kept = ""
    if others:
        count = f"{len(others)} files" if len(others) != 1 else "A file"
        kept = (f"{count} in the old folder {source} {'were' if len(others) != 1 else 'was'} kept, not known to be in "
                f"the new cache (such as {os.path.relpath(others[0], source)}).")
    if stuck:
        return [source], kept
    if not others:
        for path in system:
            try:
                _remove(path)
            except OSError:
                pass
    for folder in sorted(folders, key=lambda name: -name.count("/")):
        if in_place(f"{folder}/"):
            try:
                os.rmdir(_path(source, folder))
            except OSError:
                pass  # (Not empty, or in use.)
    _unmark(record)
    if not others:
        try:
            os.rmdir(source)
        except OSError:
            pass  # (Empty but for folders HeLab didn't copy, or in use, or a link.)
    return [], kept


def _size(path: str) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _same_file(path: str, other: str) -> bool:
    try:
        return os.path.samefile(path, other)
    except OSError:
        return False


def _lost(app_dir: str, record: dict[str, Any], switched: bool) -> tuple[str, list[str]]:
    """Before a recovery trusts the copy: why it isn't whole any more ("" if it is), and the old folder's files to
    keep all the same. The store is verified again (its databases, every file they name with its size), then each
    copied file whose original is still there is read. A file in a store with other data is damage (HeLab never
    rewrites one). One that is gone is too, unless HeLab has used the copy (``switched``): then it dropped the file if
    the database, verified once more, doesn't name it. Elsewhere in the cache folder nothing says which it is, so
    the original is kept."""
    source, target = record["from"], record["to"]
    ids = _record_ids(record) or {}
    main = _primary(record) or primary(target)

    def check() -> str:
        # (An older store beside the one in use may have been cleared since.)
        return verify(target, record["store_id"], {name: found for name, found in ids.items() if name == main
                                                   or not switched or os.path.isdir(os.path.join(target, name))}, main)
    problem = check()
    listed = read_files(app_dir, record)
    if problem or listed is None:
        return problem, []
    keep: list[str] = []
    gone = False
    for name, (_, _, digest) in listed[0].items():
        if not os.path.lexists(_path(source, name)):
            continue
        store = name.partition("/")[0]
        in_store = store == main or store in ids
        copy = _path(target, name)
        if in_store and not os.path.lexists(copy) and not name.endswith("-wal"):
            if not switched:
                return f"a file is missing from it ({name})", []
            gone = True
            continue
        if _part_of_database(name):
            if not in_store and not _database_ok(copy.removesuffix("-wal")):
                keep.append(name)
            continue
        try:
            if sha256(copy) == digest:
                continue
        except FileNotFoundError:
            pass
        except OSError as exc:
            return f"a file in it can't be read ({name}: {exc.strerror or exc})", []
        if in_store:
            return f"a file in it doesn't hold what was copied ({name})", []
        keep.append(name)
    return (check() if gone else ""), keep


def _database_ok(path: str) -> bool:
    if not os.path.isfile(path) or sqlite_read.empty(path):
        return False
    try:
        conn = sqlite3.connect(pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            return bool(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        finally:
            conn.close()
    except sqlite3.Error:
        return False


# Recovery at startup, before any cache is opened

def _set_aside(app_dir: str) -> None:
    """Nothing left to recover: keep the record for the log under another name, so it no longer
    holds up the cache at every start."""
    try:
        os.replace(record_path(app_dir), os.path.join(app_dir, f"cache-move.failed-{int(time.time())}.json"))
    except OSError:
        pass
    _forget_files(app_dir)


def usable_after_recovery(app_dir: str, setting: str) -> bool:
    """Whether HeLab may open the cache the setting names: no move is left to recover, or the
    setting already names the move's store (e.g. only a partial copy is left to delete)."""
    record = read_record(app_dir)
    return record is None or valid_at(setting, record["store_id"], _primary(record))


def recover(app_dir: str, read_setting: Callable[[], str], write_setting: Callable[[str], bool],
            crash: Crash = _no_crash) -> str:
    """Resolve a leftover move record (see the roadmap's table); what was repaired, for the user,
    or "" if there was nothing to do. The record stays if something is left for next time."""
    record = read_record(app_dir)
    if record is None:
        return ""
    source, target, store_id = record["from"], record["to"], record["store_id"]
    # A folder that is now somewhere the cache can't work (e.g. made a link into a synced
    # folder) is never opened, used or trusted: as if it held no store.
    at_from = not cache_location.cache_location_problem(source) and valid_at(source, store_id, _primary(record))
    at_to = not cache_location.cache_location_problem(target) and valid_at(target, store_id, _primary(record))

    def use(path: str) -> bool:
        return read_setting() == path or write_setting(path)
    if record["method"] == RENAME:
        if at_to and (not at_from or record["step"] != "started"):
            if not use(target):
                return f"HeLab finished moving the cache to {target} but couldn't save that setting; it tries again."
            delete_record(app_dir)
            return f"An interrupted cache move to {target} was finished."
        if at_from:
            if not use(source):
                return "An interrupted cache move was undone, but the setting couldn't be saved; it tries again."
            delete_record(app_dir)
            return f"An interrupted cache move was undone; the cache stays in {source}."
        if record["step"] != "started" and not use(target):  # (Renamed: it is there once its drive is.)
            return f"HeLab moved the cache to {target} but couldn't save that setting; it tries again."
        _set_aside(app_dir)
        return (f"A cache move from {source} to {target} was interrupted, and neither folder holds a readable cache now. "
                "Is the drive connected? If so, HeLab starts a new, empty cache.")
    step = record["step"]
    # HeLab may have saved to the new folder: from the moment the setting named it, recorded or not.
    switched = step in ("setting_updated", "old_deleted") or read_setting() == target
    if step in ("started", "copied"):
        # The copy was never verified: the source is the cache.
        if not use(source):
            return "An interrupted cache move was undone, but the setting couldn't be saved; it tries again."
        crash("recover-setting")
        for path in _copies(record):
            if why := _only_in(path, record):
                _unmark(record)
                _set_aside(app_dir)
                return f"An interrupted cache move was undone, but HeLab kept the unfinished copy in {path}: {why}."
        if _remove_copy(record):
            return f"An interrupted cache move was undone. Its partial copy in {target} couldn't be deleted (safe to delete)."
        _unmark(record)
        delete_record(app_dir)
        return f"An interrupted cache move was undone; the cache stays in {source}."
    if step == "old_deleted" and at_to:
        delete_record(app_dir)
        return ""
    # verified or later: the copy was checked, so the move goes forward (unless it is now unreadable).
    if not at_to:
        return _without_copy(app_dir, record, at_from and _is_old(record), switched, use)
    problem, keep = _lost(app_dir, record, switched)
    if problem:
        # In doubt, both folders stay. Not used yet: the old one is still the cache. Else the new one may hold more.
        if not use(target if switched else source):
            return f"The copy of the cache in {target} isn't whole, and HeLab couldn't save which folder to use; it tries again."
        _unmark(record)
        _set_aside(app_dir)
        if switched:
            return (f"The cache in {target}, moved there from {source}, isn't whole any more ({problem}). HeLab uses it "
                    f"and deleted nothing more from {source}, in case you need its files.")
        return (f"The copy of the cache in {target} isn't whole any more ({problem}), so the move was undone: the cache is "
                f"in {source}{'' if at_from else ' (which can not be read now: is its drive connected?)'}. "
                "Nothing was deleted.")
    if step == "verified":
        if not use(target):
            return f"HeLab finished moving the cache to {target} but couldn't save that setting; it tries again."
        crash("recover-setting")
        record = set_step(app_dir, record, "setting_updated")
        crash("recover-recorded")
    left, kept = finish(app_dir, record, crash, keep)
    if left:
        safe = f"{kept} The rest is safe to delete" if kept else "What is left is safe to delete"
        tries = int(record.get("tries") or 0) + 1
        if tries < TRIES:
            write_record(app_dir, {**record, "tries": tries})
            return (f"The cache now lives in {target}. The old folder {source} couldn't be fully deleted. {safe}; HeLab "
                    "tries again next time.")
        delete_record(app_dir)  # (Until then no other move can start.)
        return (f"The cache now lives in {target}. The old folder {source} still couldn't be fully deleted, and HeLab "
                f"stops trying. {safe}.")
    return f"An interrupted cache move to {target} was finished.{' ' if kept else ''}{kept}"


def _without_copy(app_dir: str, record: dict[str, Any], at_from: bool, switched: bool, use: Callable[[str], bool]) -> str:
    """``recover`` for a checked copy that can't be read now: its disk is away, or it is damaged. The old folder is the
    cache again if HeLab never used the copy, or if the copy is there and damaged while the old folder is whole; else
    the setting stays, and works again once the disk is back."""
    source, target = record["from"], record["to"]
    if at_from and switched:
        listed = read_files(app_dir, record)
        whole = (all(os.path.isfile(_path(source, name)) for name in listed[0]) if listed is not None
                 else not verify(source, record["store_id"], _record_ids(record), _primary(record)))
        if not whole or not os.path.isdir(target):
            _set_aside(app_dir)
            return (f"The cache in {target} is unreadable (is its drive connected?). HeLab uses it again once it can be read. "
                    f"The old folder {source} {'is still there' if whole else 'was already partly deleted'}, without what "
                    "was saved since the move.")
    if at_from:
        if not use(source):
            return (f"The cache copy in {target} was unreadable; HeLab goes back to {source} but couldn't "
                    "save that setting; it tries again.")
        _unmark(record)
        delete_record(app_dir)
        since = f" What was saved since the move may still be in {target}." if switched else ""
        return f"The cache copy in {target} was unreadable; HeLab kept using {source}.{since}"
    _set_aside(app_dir)
    return (f"A cache move from {source} to {target} was interrupted. The copy is unreadable now, and {source} isn't there "
            f"or isn't the old folder any more. Is a drive not connected? HeLab uses {target if switched else source} "
            "again once it can be read.")


__all__ = ["COPY", "RENAME", "STORE_DIRNAME", "MoveCancelled", "MoveError", "abort", "check_target", "cleanup",
           "cutover", "finish", "move", "read_record", "recover", "start", "store_id_at", "verify", "write_record"]

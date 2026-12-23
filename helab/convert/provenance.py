"""HeLab's own TXY files and the index of what made them.

HeLab writes a shot's TXY as ``d_txy_helab_<tag>_<N>.txt`` (Q18.4: ``<tag>`` the profile's,
``profile.file_tag``; ``.txt`` like MATLAB's ``d_txy_forc<N>.txt``), byte for byte in MATLAB's format,
so the file carries no header. What made it is a row in one SQLite file per base (Q26.2, Q19.8),
``<base>/converted-txy/index.sqlite`` (``TxyIndex``; base the cache or the temp folder): a ``folders``
table (HeLab's folder for a source folder, by its name: the source's key and path, the TXY bytes there,
when it was last used) and a ``shots`` table (``Provenance``: the raw file's fingerprint (size, mtime,
SHA-256), the profile's name, version, tag and content hash, the backend, and the TXY's size, mtime,
SHA-256 and hit count). Never in a source folder, even when the TXY goes beside the raw files: there
the name's tag says which profile made it, and it is current while it is newer than its raw file
(``beside_stale``). Files of the untagged names of HeLab before Q18.4 (``d_txy_helab_<N>.txy``) and
the per-shot ``d_txy_helab_<tag>_<N>.json`` and ``folder.json`` of the builds before the index are
not read any more: ignored, never removed but by Settings › Cache's Clear.

**The row is written before the TXY's rename** (``txy.write_atomic``'s ``before_rename``), with the
size and mtime of the very file being renamed (a rename keeps both), so a quick check that sees
HeLab's folder changed finds the row already there, and a conversion stopped between the two leaves a
row that matches no TXY on disk: the shot is converted again. A failed write removes its row only if
it is still its own (``forget``: another conversion may have written its own since).

The index is rebuildable: missing, unreadable, busy for a reader or of another schema, it only means
shots convert again. A writer that finds it damaged (SQLite's "malformed" or "not a database") or of
a newer schema sets it aside, with its ``-wal``/``-shm``, as ``index-damaged-<UTC>-<8 hex>.sqlite`` (or
``index-newer-…``; ``SET_ASIDE_PATTERN``) and starts a new one (on Windows, not while another process
has it open: the conversion then fails with ``IndexUnavailable`` and is tried again later). Settings ›
Cache's Clear removes damaged ones; a newer HeLab's index, live or set aside, is never ours to clear.

**Journal mode WAL** (as the store's): each write is one short ``BEGIN IMMEDIATE`` transaction with a
busy timeout, tried again where SQLite answers busy at once rather than risk a deadlock
(``_patient``), so the app's helpers and ``helab convert`` write side by side. WAL because readers
never block the writer and a commit deletes no journal file: with a rollback journal (DELETE), two
processes writing a row each in turn starved each other past the 10 s timeout on Windows (CI run
40879735789). WAL's shared memory needs a local disk: the cache folder is never on a network share
(``cache_location`` refuses one), but the temp folder is the user's to set, so an index made where
``cache_location_problem`` objects (a network drive, a UNC path, a synced folder) uses a rollback
journal instead (``DELETE``; ``io_ops.convert.journal_for``). Its ``-wal``/``-shm`` files are
SQLite's own: never housekeeping's, counted with the index's bytes, never removed by Clear; the last
connection to close checkpoints the ``-wal`` into the index and removes both.

**The Clear fence** (A19.2). Settings › Cache's Clear (``io_ops.helab_txy.clear_converted``) first
sets a new random token in the index's ``fence`` table (``TxyIndex.set_fence``), then removes. A
conversion into the cache or temp folder reads the token when it starts (``fence_of``) and, for each
TXY, checks it in the row's transaction (``record(fence=…)``) and again in a ``BEGIN IMMEDIATE`` it
holds across the rename alone (``hold``, ``release``): a Clear that set its token before either check
rejects the write (``Cleared``: the temporary file goes, its row is forgotten, the shot waits and is
converted at the next check), and one that set it after has to wait for the rename, so it finds the
TXY and removes it. The table was added within schema 1 (``user_version`` stays 1, so HeLab 0.0.7a1
reads and writes the index as before, and neither sets nor checks the token): an additive change keeps
the version. TXY written beside the raw files aren't fenced: Clear never removes them.

``stale`` says why a TXY no longer stands for its raw file and the profile asked for (no row, the
raw file or the TXY changed, another profile hash), so a shot is converted again when a profile
improves. Profiles with one hash convert every file alike, so the backend and the profile's name and
version are recorded but don't make a TXY stale.

Qt-free; standard library only.
"""
from __future__ import annotations

import contextlib
from dataclasses import astuple, dataclass, fields
import os
import re
import secrets
import sqlite3
import time
import urllib.parse
from typing import Any, Callable, Iterable, Literal, Mapping, TypeVar, overload

from helab.utils.sqlite_read import connect_read_only

# The tag (``profile.NAME_TAG``: a built-in's, or ``u`` and hex digits, up to 33 characters, Q23.6) and the
# shot as HeLab writes them: ASCII digits, no leading zeros (``txy_name``). Groups ``tag`` and ``shot``.
_NAME = r"d_txy_helab_(?P<tag>[a-z][a-z0-9]{1,32})_(?P<shot>0|[1-9][0-9]*)"
TXY_PATTERN = re.compile(rf"^{_NAME}\.txt$", re.ASCII)
# The same name without groups, for patterns that join several (``io_ops.convert.partial``).
BARE_NAME = r"d_txy_helab_[a-z][a-z0-9]{1,32}_(?:0|[1-9][0-9]*)"

INDEX_NAME = "index.sqlite"
# ``PRAGMA user_version`` of the index this HeLab writes (0: a new file).
SCHEMA = 1
# How long a statement waits for another process's transaction (each is a row or two).
BUSY_SECONDS = 10.0
# An index set aside (damaged, or of a newer schema), and its SQLite companions if it had any.
SET_ASIDE_PATTERN = re.compile(
    r"^index-(?:damaged|newer)-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\.sqlite(?:-journal|-wal|-shm)?$", re.ASCII)
_COMPANIONS = ("-journal", "-wal", "-shm")
# SQLite's primary result codes for a file that isn't a sound database (SQLITE_CORRUPT, SQLITE_NOTADB),
# and for another connection's lock (SQLITE_BUSY, SQLITE_LOCKED).
_DAMAGED_CODES = (11, 26)
_BUSY_CODES = (5, 6)
# Journal modes a new index is made in (``open_index``'s ``journal``): WAL where its folder is local,
# a rollback journal where it may not be (the caller's choice: ``io_ops.convert.journal_for``).
WAL, DELETE = "wal", "delete"
T = TypeVar("T")


def txy_name(tag: str, shot: int) -> str:
    return f"d_txy_helab_{tag}_{shot}.txt"


def parse_txy_name(name: str) -> tuple[str, int] | None:
    """A HeLab TXY name's tag and shot, or None for any other name."""
    found = TXY_PATTERN.fullmatch(name)
    return (found["tag"], int(found["shot"])) if found else None


def beside_stale(raw_mtime_ns: int, txy_mtime_ns: int) -> str | None:
    """Why a TXY beside its raw file is out of date, or None (Q18.4: no record is kept there, so a
    TXY of the profile's tag is current while it is newer than the raw file)."""
    if txy_mtime_ns <= raw_mtime_ns:
        return "the raw file is newer than the TXY"
    return None


@dataclass(frozen=True, kw_only=True)
class Provenance:
    shot: int
    raw_name: str
    raw_size: int
    raw_mtime_ns: int
    raw_sha256: str
    profile_name: str
    profile_version: int
    profile_hash: str
    profile_tag: str
    profile_calibrated: bool
    backend: str
    # Where the TXY went: "beside" (next to the raw file), "cache" or "temp"; its file name, and its
    # size and mtime as written (the temporary file's, which the rename keeps).
    output: str
    txy_name: str
    txy_size: int
    txy_mtime_ns: int
    txy_sha256: str
    hits: int
    converted_at: float
    helab_version: str
    read_seconds: float
    parse_seconds: float
    reconstruct_seconds: float
    format_seconds: float
    write_seconds: float


_FIELDS = tuple(field.name for field in fields(Provenance))
_SQL_TYPES = {"int": "INTEGER", "bool": "INTEGER", "float": "REAL", "str": "TEXT"}
_TYPES: dict[str, type | tuple[type, ...]] = {"int": int, "bool": int, "float": (int, float), "str": str}
# The Clear fence (A19.2), added within schema 1: one row, the token the last Clear set, and when.
# Made by the first Clear of an index without it; read as no token while it isn't there.
FENCE_TABLE = ("CREATE TABLE IF NOT EXISTS fence (one INTEGER PRIMARY KEY CHECK (one = 1), token TEXT NOT NULL,"
               " cleared_at REAL NOT NULL)")
# The token of an index no Clear has fenced (or of none: missing, unreadable).
NO_FENCE = ""
_TABLES = (
    # HeLab's folder for a source folder (``io_ops.convert.folder_for``), by its name: which source it
    # stands for (updated when it moved), its TXY's bytes (beside ones aren't there), when last used.
    "CREATE TABLE folders (folder TEXT PRIMARY KEY, key TEXT NOT NULL, source TEXT NOT NULL,"
    " bytes INTEGER NOT NULL, last_used REAL NOT NULL)",
    "CREATE TABLE shots (folder TEXT NOT NULL, "
    + ", ".join(f"{field.name} {_SQL_TYPES[str(field.type)]} NOT NULL" for field in fields(Provenance))
    + ", PRIMARY KEY (folder, profile_tag, shot))",
    FENCE_TABLE,
)


def stale(record: Provenance | None, *, raw_size: int, raw_mtime_ns: int, profile_hash: str,
          txy: tuple[int, int] | None) -> str | None:
    """Why a shot's TXY should be made again, or None when it is current: ``txy`` is the TXY's size
    and mtime now (None: no TXY), the raw values are its file's now."""
    if txy is None:
        return "no TXY"
    if record is None:
        return "no provenance record"
    if (record.raw_size, record.raw_mtime_ns) != (raw_size, raw_mtime_ns):
        return "the raw file changed since it was converted"
    if (record.txy_size, record.txy_mtime_ns) != txy:
        return "the TXY changed since it was written"
    if record.profile_hash != profile_hash:
        return f"converted with another profile ({record.profile_name} v{record.profile_version})"
    return None


class IndexUnavailable(OSError):
    """The index can't be written now (busy past the timeout, the disk, permissions): a conversion
    then fails as a failed TXY write does, and is tried again."""


class Cleared(Exception):
    """A Clear of HeLab's TXY set a new fence token since this conversion started: the TXY isn't
    renamed into place (nor its row kept), and the shot is converted again by a later conversion."""


def damaged(error: sqlite3.Error) -> bool:
    """SQLite says the file isn't a sound database (not busy, not missing)."""
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in _DAMAGED_CODES
    text = str(error)
    return "malformed" in text or "not a database" in text


def _busy(error: sqlite3.Error) -> bool:
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in _BUSY_CODES
    return "locked" in str(error) or "busy" in str(error)


def _patient(conn: sqlite3.Connection, action: Callable[[], T]) -> T:
    """``action`` on ``conn`` (one short transaction that rolls itself back when it fails), tried again
    while another connection's lock is in the way, for up to ``BUSY_SECONDS`` in all. SQLite waits out
    a lock by itself (the busy timeout) except where waiting could deadlock: then it answers busy at
    once, and the transaction must be tried again (seen on Windows with two writers creating the
    index). Each attempt's own busy timeout is what is left of ``BUSY_SECONDS``, and so is the last
    sleep, so the whole wait stays within it."""
    deadline = time.monotonic() + BUSY_SECONDS
    delay = 0.005
    try:
        while True:
            conn.execute(f"PRAGMA busy_timeout = {max(1, int((deadline - time.monotonic()) * 1000))}")
            try:
                return action()
            except sqlite3.OperationalError as error:
                left = deadline - time.monotonic()
                if not _busy(error) or left <= 0:
                    raise
            time.sleep(min(delay, left))
            delay = min(2 * delay, 0.1)
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.execute(f"PRAGMA busy_timeout = {int(BUSY_SECONDS * 1000)}")


def set_aside(path: str, reason: str) -> str:
    """Rename the index at ``path`` (and its ``-wal``/``-shm``/``-journal`` first, so a new index never
    takes them for its own) to ``index-<reason>-<UTC>-<8 hex>.sqlite`` beside it; returns the new name's path."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    aside = os.path.join(os.path.dirname(path), f"index-{reason}-{stamp}-{secrets.token_hex(4)}.sqlite")
    for suffix in _COMPANIONS:
        if os.path.lexists(path + suffix):
            os.rename(path + suffix, aside + suffix)
    os.rename(path, aside)
    return aside


def _row(values: tuple[Any, ...]) -> Provenance | None:
    """A ``shots`` row (without its folder) as a record, or None when a value isn't of its type."""
    checked: dict[str, Any] = {}
    for field, value in zip(fields(Provenance), values):
        kind = str(field.type)
        if not isinstance(value, _TYPES[kind]) or isinstance(value, bool):
            return None
        if kind == "float" and isinstance(value, int):
            value = float(value)
        checked[field.name] = bool(value) if kind == "bool" else value
    return Provenance(**checked)


class TxyIndex:
    """One base's ``converted-txy/index.sqlite``: open with ``open_index``, close after use (the
    app's helpers and ``helab convert`` each hold it only while they look or write)."""

    def __init__(self, conn: sqlite3.Connection, path: str, journal: str = WAL) -> None:
        # ``journal``: the mode a replacement is made in if this one is found damaged (its base's).
        self.conn, self.path, self.journal = conn, path, journal
        self.root = os.path.dirname(path)
        self._held = False

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> TxyIndex:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # Reads (a reader's errors are the caller's: ``read_shots`` treats any as no rows).

    def shots(self, folder: str, *, tag: str = "",
              shots: Iterable[int] | None = None) -> dict[tuple[str, int], Provenance]:
        """``folder``'s rows by (tag, shot): of ``tag`` only unless "", of ``shots`` only unless None."""
        query = f"SELECT {', '.join(_FIELDS)} FROM shots WHERE folder = ?"
        arguments: list[Any] = [folder]
        if tag:
            query += " AND profile_tag = ?"
            arguments.append(tag)
        wanted = None if shots is None else set(shots)
        found: dict[tuple[str, int], Provenance] = {}
        for values in self.conn.execute(query, arguments):
            record = _row(tuple(values))
            if record is not None and (wanted is None or record.shot in wanted):
                found[(record.profile_tag, record.shot)] = record
        return found

    def fence(self) -> str:
        """The token the last Clear set (``NO_FENCE``: none, or an index without the table). Its
        errors are the caller's."""
        try:
            row = self.conn.execute("SELECT token FROM fence WHERE one = 1").fetchone()
        except sqlite3.OperationalError as error:
            if "no such table" in str(error):
                return NO_FENCE
            raise
        return NO_FENCE if row is None else str(row[0])

    def _check_fence(self, fence: str) -> None:
        if self.fence() != fence:
            raise Cleared("HeLab's converted TXY were cleared while this conversion ran")

    def folders(self) -> list[tuple[str, str, str, int, float]]:
        """Every folder's (name, key, source, bytes, last used)."""
        return [(str(row[0]), str(row[1]), str(row[2]), int(row[3]), float(row[4])) for row in self.conn.execute(
            "SELECT folder, key, source, bytes, last_used FROM folders ORDER BY folder")]

    # Writes: each a short transaction.

    def _write(self, statements: list[tuple[str, tuple[Any, ...]]], fence: str | None = None) -> int:
        """Run ``statements`` in one ``BEGIN IMMEDIATE`` transaction; returns the first's rows changed.
        With ``fence``, only while the index's token is still that one (else ``Cleared``, nothing
        written). A damaged index is set aside and the statements run once more in a new one (whose
        token is none: a fenced write then fails as ``Cleared``); any other failure is ``IndexUnavailable``."""
        for attempt in range(2):
            try:
                return _patient(self.conn, lambda: self._transaction(statements, fence))
            except sqlite3.Error as error:
                if attempt or not damaged(error):
                    raise IndexUnavailable(f"HeLab's TXY index couldn't be written ({error})") from error
            self.conn.close()
            try:
                set_aside(self.path, "damaged")
            except OSError as error:
                raise IndexUnavailable(f"HeLab's TXY index is damaged and couldn't be set aside ({error})") from error
            self.conn = open_index(self.root, write=True, journal=self.journal).conn
        raise AssertionError("unreachable")

    def _transaction(self, statements: list[tuple[str, tuple[Any, ...]]], fence: str | None = None) -> int:
        changed = -1
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if fence is not None:
                self._check_fence(fence)
            for statement, arguments in statements:
                count = self.conn.execute(statement, arguments).rowcount
                changed = count if changed < 0 else changed
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    self.conn.execute("ROLLBACK")
            raise
        return max(changed, 0)

    @staticmethod
    def _bytes(folder: str) -> tuple[str, tuple[Any, ...]]:
        return ("UPDATE folders SET bytes = (SELECT coalesce(sum(txy_size), 0) FROM shots"
                " WHERE folder = ?1 AND output != 'beside') WHERE folder = ?1", (folder,))

    def record(self, folder: str, key: str, source: str, record: Provenance, now: float, *,
               fence: str | None = None) -> None:
        """Write ``record`` (replacing the shot's row of its tag) and the folder's row: its source
        and key as this conversion saw them, its bytes, used now. With ``fence`` (the token when the
        conversion started), only while no Clear has set another since (else ``Cleared``)."""
        columns = ", ".join(_FIELDS)
        self._write([
            ("INSERT INTO folders (folder, key, source, bytes, last_used) VALUES (?, ?, ?, 0, ?)"
             " ON CONFLICT (folder) DO UPDATE SET key = excluded.key, source = excluded.source,"
             " last_used = excluded.last_used", (folder, key, source, now)),
            (f"INSERT OR REPLACE INTO shots (folder, {columns}) VALUES ({', '.join('?' * (len(_FIELDS) + 1))})",
             (folder, *astuple(record))),
            self._bytes(folder)], fence)

    def forget(self, folder: str, record: Provenance) -> bool:
        """Remove ``record``'s row if it is still this one (its TXY's SHA-256 and mtime): another
        conversion may have written its own since. Whether it was removed."""
        return bool(self._write([
            ("DELETE FROM shots WHERE folder = ? AND profile_tag = ? AND shot = ? AND txy_sha256 = ?"
             " AND txy_mtime_ns = ?", (folder, record.profile_tag, record.shot, record.txy_sha256,
                                       record.txy_mtime_ns)),
            self._bytes(folder)]))

    def forget_removed(self, folder: str, removed: Iterable[tuple[str, int, int]]) -> None:
        """Drop the rows of TXY removed from ``folder`` ((name, size, mtime): only rows naming that
        very file), and the folder's row once no shot of it is left (beside ones keep it)."""
        statements: list[tuple[str, tuple[Any, ...]]] = [
            ("DELETE FROM shots WHERE folder = ? AND txy_name = ? AND txy_size = ? AND txy_mtime_ns = ?"
             " AND output != 'beside'", (folder, *entry)) for entry in removed]
        self._write([*statements, self._bytes(folder),
                     ("DELETE FROM folders WHERE folder = ?1 AND NOT EXISTS (SELECT 1 FROM shots WHERE folder = ?1)",
                      (folder,))])

    def move_folder(self, folder: str, to: str, key: str, source: str, raw_times: Mapping[tuple[int, int], int],
                    rename: Callable[[], None], undo: Callable[[], None]) -> bool:
        """``folder`` and its shots' records as ``to``, for the source folder ``key`` at ``source`` whose raw files are the
        same ones ((shot, time then) → time now, in ns): ``rename``, which renames the folder itself, is called under the write lock, so both
        change or neither. False when ``to`` has records already."""
        renamed = False
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            # (Under the write lock: a conversion of another process may have recorded shots there just before it.)
            if self.conn.execute("SELECT 1 FROM shots WHERE folder = ?", (to,)).fetchone():
                self.conn.execute("ROLLBACK")
                return False
            self.conn.execute("DELETE FROM folders WHERE folder = ?", (to,))
            self.conn.execute("UPDATE folders SET folder = ?, key = ?, source = ? WHERE folder = ?",
                              (to, key, source, folder))
            self.conn.execute("UPDATE shots SET folder = ? WHERE folder = ?", (to, folder))
            self.conn.executemany("UPDATE shots SET raw_mtime_ns = ? WHERE folder = ? AND shot = ? AND raw_mtime_ns = ?",
                                  [(now, to, shot, then) for (shot, then), now in raw_times.items() if now != then])
            rename()
            renamed = True
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    self.conn.execute("ROLLBACK")
            if renamed:
                undo()
            raise
        return True

    def set_fence(self, now: float) -> str:
        """A Clear's first step: a new token (making the table in an index without it), so every
        conversion started before it writes no TXY from here on; returns it."""
        token = secrets.token_hex(8)
        self._write([(FENCE_TABLE, ()),
                     ("INSERT OR REPLACE INTO fence (one, token, cleared_at) VALUES (1, ?, ?)", (token, now))])
        return token

    def hold(self, fence: str) -> None:
        """Take the index's write lock and keep it, while the token is still ``fence`` (else
        ``Cleared``, the lock let go): a conversion's TXY is renamed into place under it, so a Clear's
        ``set_fence`` comes either before (and this refuses) or after the rename (and the Clear finds
        the file). Hold it for the rename alone, then ``release``. Busy past ``BUSY_SECONDS``:
        ``IndexUnavailable``, nothing held."""
        if self._held:
            raise RuntimeError("The index's write lock is already held")

        def take() -> None:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._check_fence(fence)
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    self.conn.execute("ROLLBACK")
                raise
        try:
            _patient(self.conn, take)
        except sqlite3.Error as error:
            raise IndexUnavailable(f"HeLab's TXY index couldn't be locked ({error})") from error
        self._held = True

    def release(self) -> None:
        """Let go of the lock ``hold`` took (nothing was written under it); nothing when none is held."""
        if not self._held:
            return
        self._held = False
        if self.conn.in_transaction:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")

    def vacuum(self) -> None:
        """Give the file back the space of rows removed (SQLite reuses it otherwise, but never shrinks
        the file): after a Clear, which the user asked for and which is rare."""
        _patient(self.conn, lambda: self.conn.execute("VACUUM"))

    def touch(self, folder: str, now: float, older: float) -> bool:
        """Mark ``folder`` used at ``now`` if its last use is ``older`` seconds before or more (a load took
        a TXY from it: one small write an hour at most). False when that skipped it (its row is there,
        used more recently); True when written or it has no row. One statement, its own transaction;
        its errors are the caller's (a load ignores them, and never sets the index aside)."""
        if self.conn.execute("UPDATE folders SET last_used = ? WHERE folder = ? AND last_used <= ?",
                             (now, folder, now - older)).rowcount:
            return True
        return self.conn.execute("SELECT 1 FROM folders WHERE folder = ?", (folder,)).fetchone() is None


def _uri(path: str) -> str:
    """SQLite's ``file:`` URI of an absolute path, every character but letters, digits and ``_.-~``
    quoted, so a Windows drive, a UNC ``\\\\server\\share`` (no URI authority) and ``?``, ``#`` or ``%`` in a
    name all stay in the path."""
    return "file:" + urllib.parse.quote(path, safe="")


def _connect(path: str, mode: str) -> sqlite3.Connection:
    return sqlite3.connect(f"{_uri(os.path.abspath(path))}?mode={mode}", uri=True, timeout=BUSY_SECONDS,
                           isolation_level=None)


def _prepare(conn: sqlite3.Connection, journal: str) -> int:
    """The index's schema, its tables made first in a new file (``user_version`` 0), in ``journal`` mode."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version == 0:
        conn.execute(f"PRAGMA journal_mode = {journal}")  # (Kept in the file: every later connection uses it.)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] == 0:  # (Not made meanwhile.)
                for table in _TABLES:
                    conn.execute(table)
                conn.execute(f"PRAGMA user_version = {SCHEMA}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
            raise
        version = SCHEMA
    if version == SCHEMA:
        conn.execute("SELECT count(*) FROM folders").fetchone()
    return version


@overload
def open_index(root: str, *, write: Literal[True], journal: str = ...) -> TxyIndex: ...


@overload
def open_index(root: str, *, write: Literal[False], journal: str = ...) -> TxyIndex | None: ...


def open_index(root: str, *, write: bool, journal: str = WAL) -> TxyIndex | None:
    """The index in ``root`` (a base's ``converted-txy`` folder). A reader (``write`` False) gets None
    when there is none, or it can't be read or is of another schema. A writer gets one it can write,
    created if missing (in ``journal`` mode: ``WAL``, or ``DELETE`` for a folder that may not be local),
    a damaged or newer one set aside first (``set_aside``); otherwise ``IndexUnavailable``."""
    path = os.path.join(root, INDEX_NAME)
    if not write:
        if not os.path.isfile(path):
            return None
        conn: sqlite3.Connection | None = None
        try:
            conn = _connect(path, "rw")
            if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA:
                conn.close()
                return None
            return TxyIndex(conn, path, journal)
        except sqlite3.Error:
            if conn is not None:
                conn.close()
            return None
    for attempt in range(2):
        try:
            os.makedirs(root, exist_ok=True)
            conn = _connect(path, "rwc")
        except (OSError, sqlite3.Error) as error:
            raise IndexUnavailable(f"HeLab's TXY index couldn't be opened ({error})") from error
        try:
            writer = conn
            version = _patient(writer, lambda: _prepare(writer, journal))
            if version == SCHEMA:
                return TxyIndex(conn, path, journal)
            reason = "newer" if version > SCHEMA else "damaged"
        except sqlite3.Error as error:
            if not damaged(error):
                conn.close()
                raise IndexUnavailable(f"HeLab's TXY index couldn't be opened ({error})") from error
            reason = "damaged"
        conn.close()
        if attempt:
            break
        try:
            set_aside(path, reason)
        except OSError as error:
            raise IndexUnavailable(f"HeLab's TXY index is {reason} and couldn't be set aside ({error})") from error
    raise IndexUnavailable("HeLab's TXY index is still unusable after setting it aside")


def read_shots(root: str, folder: str, *, tag: str = "", shots: Iterable[int] | None = None,
               repair: bool = False) -> dict[tuple[str, int], Provenance]:
    """``TxyIndex.shots`` of the index in ``root``, or nothing when it can't be read (its shots then
    convert again). ``repair`` (a conversion, which writes next): one found damaged is set aside."""
    index = open_index(root, write=False)
    if index is None:
        return {}
    try:
        rows = index.shots(folder, tag=tag, shots=shots)
    except sqlite3.Error as error:
        index.close()  # (First: Windows renames no file a handle holds open.)
        if repair and damaged(error):
            with contextlib.suppress(OSError):
                set_aside(index.path, "damaged")
        return {}
    index.close()
    return rows


def read_shots_only(root: str, folder: str, *, tag: str = "",
                    shots: Iterable[int] | None = None) -> dict[tuple[str, int], Provenance]:
    """``read_shots`` for a reader that must change nothing: the index is opened ``mode=ro``, and one that is
    there but can't be read (busy, damaged, another schema) is ``IndexUnavailable``, never "no shots". Nothing
    when there is no index."""
    path = os.path.join(root, INDEX_NAME)
    if not os.path.isfile(path):
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = connect_read_only(_uri(os.path.abspath(path)), BUSY_SECONDS)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA:
            raise IndexUnavailable(f"HeLab's TXY index is of another HeLab (schema {version}, this one reads {SCHEMA})")
        return TxyIndex(conn, path).shots(folder, tag=tag, shots=shots)
    except sqlite3.Error as error:
        raise IndexUnavailable(f"HeLab's TXY index couldn't be read ({error})") from error
    finally:
        if conn is not None:
            conn.close()


def fence_of(root: str) -> str:
    """The fence token of the index in ``root`` when a conversion starts (``NO_FENCE`` when there is
    none or it can't be read: a token set meanwhile, or found later, then refuses its writes, which
    only means its shots convert again)."""
    index = open_index(root, write=False)
    if index is None:
        return NO_FENCE
    try:
        return index.fence()
    except sqlite3.Error:
        return NO_FENCE
    finally:
        index.close()


def index_schema(root: str) -> int | None:
    """The ``user_version`` of the index in ``root``: None when there is none or it can't be read
    (damaged, or busy); ``SCHEMA`` is this HeLab's, above it a newer HeLab's (never ours to change)."""
    path = os.path.join(root, INDEX_NAME)
    if not os.path.isfile(path):
        return None
    try:
        conn = _connect(path, "rw")
    except sqlite3.Error:
        return None
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        conn.close()

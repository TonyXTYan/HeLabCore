"""Looking in the folders cached data came from, before any of it is removed (Clear, Make room, the purges by age).

The store marks a layer as an only copy when a listing of its folder doesn't find its files, so a folder moved or deleted
as a whole, never listed again, keeps no mark. ``Looker.look`` lists one folder now and compares each thing cached of it
(``cache_store.HeldItem``) with the files there: only what was read from files that are all there, with the same size and
time, may be removed unasked (``Looker.there``, by ID: any save since makes it another). What isn't there, was changed, or
is in a folder that can't be looked at now (its drive isn't connected, an error) may be the only copy. A look holds for
``FRESH`` seconds: after a pause or a long Clear, a folder is looked at again just before anything of it goes. It also marks
layers seen or gone, as a listing does. It reads source folders, so it runs in the background lane, never in
``cache_admin``'s."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import time
from typing import Any, Iterable, Literal, Mapping, TYPE_CHECKING

from helab.io_ops import fingerprints, helab_txy
from helab.io_ops.infra import Emit, Heartbeat, _entry_stat, _isdir, _read_marker, _scandir, _stat
from helab.utils import file_kinds

if TYPE_CHECKING:
    from helab.io_ops.events import UnfoundRun
    from helab.utils.cache_store import CacheStore, Held, HeldItem

Prints = dict[int, tuple[int, int]]  # shot → (size, mtime_ns)
NOT_CONNECTED = "Its drive isn't connected"
FRESH = 20.0  # Seconds.
# How long after a look began a folder whose modification time hasn't changed since is still as it was seen (nothing added,
# removed or renamed); after that, e.g. a long pause, it is listed again.
CONFIRMS = 600.0
INTERRUPTED = "HeLab was interrupted while it looked at the folders"
OTHER_ROOT = "Its folder belongs to another data root now"


@dataclass
class Found:
    """What one folder held when looked at: ``there`` with its files by kind, ``gone`` (no such folder in its data
    root, which is there), or ``away`` (it can't be told now: ``detail`` says why)."""
    state: Literal["there", "gone", "away"]
    detail: str = ""
    raw: Prints = field(default_factory=dict)
    matlab: Prints = field(default_factory=dict)
    names: dict[tuple[str, int], str] = field(default_factory=dict)  # ("raw" or "matlab", shot) → its file's name.
    # HeLab's TXY of each shot, beside the raw files and in HeLab's own folders (any profile).
    helab: dict[int, set[tuple[int, int]]] = field(default_factory=dict)
    modified_ns: int | None = None  # The folder's own modification time, just before it was listed (``_quick_mtime``).

    def source(self, layer: str, kind: str, shot: int, size: int, mtime_ns: int) -> tuple[int, int] | None:
        """The file a TXY layer's entry came from, as it is now; None when it isn't there."""
        if kind == "raw":
            return self.raw.get(shot)
        if layer == "matlab":
            return self.matlab.get(shot)
        held = self.helab.get(shot)
        if not held:
            return None
        return (size, mtime_ns) if (size, mtime_ns) in held else min(held)


class Looker:
    """Looks at the folders of one store. ``there``: by folder (as stored), the IDs of the cached data whose files its last
    look found as they were read."""

    def __init__(self, store: CacheStore, send: Emit, *, temps: str = "") -> None:
        self.store = store
        self.beat = Heartbeat(send, "looking for the files")
        self.there: dict[str, frozenset[str]] = {}
        self.found: dict[str, Found] = {}
        self._at: dict[str, tuple[float, float]] = {}  # When what a look saw was last known to hold (steady, wall).
        self._began: dict[str, tuple[float, float]] = {}  # When the look began.
        self._roots: dict[str, bool] = {}
        self._options = {"cache_base": os.path.dirname(os.path.abspath(store.root)), "temps": temps}

    def look(self, key: str) -> Found:
        """List one folder (``root://<uuid>/…``), compare what is cached of it, and mark its layers by what is there;
        nothing is marked when that can't be told."""
        # (Dated by its beginning: a pause or a slow share in the middle of it makes what it saw first old.)
        began = time.monotonic(), time.time()
        listed_at = began[1]
        if self.stale(key):
            self._roots.pop(key[7:].partition("/")[0], None)  # (Its drive may have gone since.)
        found = self._list(key)
        self.beat(0)
        self.there[key] = frozenset()
        if found.state != "away":
            self._mark(key, found, listed_at)
        self.found[key] = found
        self._at[key] = self._began[key] = began
        return found

    def fresh(self, key: str) -> Found:
        """What the folder holds, looked at now unless it just was. Still ``stale`` afterwards only if every try was
        interrupted: then nothing may go by it."""
        for _ in range(3):
            if key in self.found and (not self.stale(key) or self._unchanged(key)):
                break
            self.look(key)
        return self.found[key]

    def stale(self, key: str) -> bool:
        """Whether a folder was looked at too long ago to remove anything by it."""
        return key in self._at and _older(self._at[key], FRESH)

    def until(self) -> tuple[float, float]:
        """When the first of the looks goes stale (steady, wall)."""
        steady, wall = (min(times) for times in zip(*self._at.values())) if self._at else (time.monotonic(), time.time())
        return steady + FRESH, wall + FRESH

    def _unchanged(self, key: str) -> bool:
        """Whether a folder listed not long ago has had nothing added, removed or renamed since, by its modification time:
        one stat, for a folder whose listing itself takes long."""
        modified = self.found[key].modified_ns
        if self.found[key].state != "there" or modified is None or _older(self._began[key], CONFIRMS):
            return False
        now = time.monotonic(), time.time()
        try:
            if _stat(self.store._source_path(key), "looking: folder").st_mtime_ns != modified:
                return False
        except OSError:
            return False
        self._at[key] = now
        return not self.stale(key)

    def token(self, held: Held) -> str:
        """``Held.token`` of what a folder holds, with each file its last look didn't find as it was read."""
        found = self.found.get(held.key) or Found("away")
        if found.state == "away":
            return held.token(dict.fromkeys((item.id for item in held.items), "not looked at"))
        lost = {}
        for item in held.items:
            missing, changed = files(item, found)
            if missing or changed or item.id not in self.there.get(held.key, ()):
                lost[item.id] = f"missing {sorted(missing)} changed {sorted(changed)}"
        return held.token(lost)

    def look_path(self, path: str) -> Found:
        """List a folder that has no data root (HeLab's converted TXY of it are found by its path): it is ``gone`` only
        if the folder above it is there."""
        self.beat(0)
        try:
            for _ in range(3):
                began = time.monotonic(), time.time()
                found = self._files(path)
                if not _older(began, FRESH) or found.modified_ns is not None and not _older(began, CONFIRMS) \
                        and _stat(path, "looking: folder").st_mtime_ns == found.modified_ns:
                    return found
            return Found("away", INTERRUPTED)
        except (FileNotFoundError, NotADirectoryError):
            above = os.path.dirname(path)
            try:
                there = above != path and _isdir(above, "looking: folder above")
            except OSError:
                there = False
            return Found("gone") if there else Found("away", NOT_CONNECTED)
        except (OSError, ValueError) as exc:
            return Found("away", _unreadable(exc))

    def _list(self, key: str) -> Found:
        store = self.store
        if not key.startswith("root://"):
            return Found("away", "It has no data root")
        identifier = key[7:].partition("/")[0]
        path, root = store._source_path(key), store._source_path(f"root://{identifier}")
        if path.startswith(("root://", "smb://", "vol://")) or not self._root_there(root, identifier):
            return Found("away", NOT_CONNECTED)
        try:
            if store._path_key(path) != key:
                return Found("away", OTHER_ROOT)  # (Another data root is marked below this one now.)
            found = self._files(path)
        except (FileNotFoundError, NotADirectoryError):
            # Moved or deleted, unless the drive went meanwhile.
            self._roots.pop(identifier, None)
            if not self._root_there(root, identifier):
                return Found("away", NOT_CONNECTED)
            found = Found("gone")
        except (OSError, ValueError) as exc:
            return Found("away", _unreadable(exc))
        for folder in helab_txy.folders(path, self._options, key):
            self._helab_folder(folder, found)
        return found

    def _files(self, path: str) -> Found:
        found = Found("there", modified_ns=fingerprints._quick_mtime(_stat(path, "looking: folder"), time.time()))
        with _scandir(path, "looking: listing") as directory:
            for entry in directory:
                self.beat()
                if not (matched := file_kinds.match(entry.name)):
                    continue
                kind, shot = matched
                try:
                    info = _entry_stat(entry, "looking: file")
                except FileNotFoundError:
                    continue  # (Deleted since the listing, or a link to nothing: that shot's file is gone.)
                print_ = (info.st_size, info.st_mtime_ns)
                if kind is file_kinds.RAW:
                    found.raw[shot] = print_
                    found.names["raw", shot] = entry.name
                elif kind is file_kinds.HELAB_TXY:
                    found.helab.setdefault(shot, set()).add(print_)
                elif kind.loaded:
                    found.matlab[shot] = print_
                    found.names["matlab", shot] = entry.name
        return found

    @staticmethod
    def _helab_folder(folder: str, found: Found) -> None:
        """HeLab's TXY of this source folder in one of HeLab's own folders (never a source folder: not traced)."""
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    matched = file_kinds.match(entry.name)
                    if matched and matched[0] is file_kinds.HELAB_TXY and entry.is_file(follow_symlinks=False):
                        info = entry.stat(follow_symlinks=False)
                        found.helab.setdefault(matched[1], set()).add((info.st_size, info.st_mtime_ns))
        except OSError:
            pass

    def _mark(self, key: str, found: Found, listed_at: float) -> None:
        from helab.utils.cache_store import PURGE_KINDS
        store, path = self.store, self.store._source_path(key)
        if (held := store.held(key, PURGE_KINDS)) is None:
            return
        there = {item.id for item in held.items if not any(files(item, found))}
        if any(item.kind == "waiting" and item.id not in there for item in held.items):
            # (Removing the folder's TXY data would end its waiting save too.)
            there.difference_update(item.id for item in held.items if item.kind != "raw")
        self.there[key] = frozenset(there)
        if store.layout < 4:
            return
        present: dict[str, Prints] = {"raw": found.raw}
        for item in held.items:
            if item.kind == "txy":
                present[item.name] = {source.shot: now for source in item.sources if source.kind != "raw"
                                      and (now := found.source(*source)) is not None}
        store.mark_raw_seen(path, found.raw, listed_at)
        store.mark_txy_seen(path, present, listed_at, exact=True)

    def _root_there(self, root: str, identifier: str) -> bool:
        """Whether the data root is at ``root`` now, by its marker (read once per root)."""
        if identifier not in self._roots:
            try:
                self._roots[identifier] = (os.path.isabs(root)
                                           and _read_marker(root, "looking: root").uuid == identifier)
            except (OSError, ValueError):
                self._roots[identifier] = False
        return self._roots[identifier]


def _older(at: tuple[float, float], seconds: float) -> bool:
    """Whether a moment (steady, wall) is longer ago than this, by either clock: one may stand still while the computer
    sleeps."""
    return time.monotonic() - at[0] > seconds or abs(time.time() - at[1]) > seconds


def _unreadable(exc: Exception) -> str:
    return f"HeLab couldn't read its folder ({getattr(exc, 'strerror', None) or exc})"


def files(item: HeldItem, found: Found) -> tuple[list[int], list[int]]:
    """The shots whose files one cached thing was read from aren't there, and those whose are but changed."""
    if item.dataset is not None:
        return dataset_files(item.dataset, found)
    now = [(source.shot, found.source(*source), (source.size, source.mtime_ns)) for source in item.sources]
    return ([shot for shot, print_, _ in now if print_ is None],
            [shot for shot, print_, before in now if print_ not in (None, before)])


def dataset_files(row: Mapping[str, Any], found: Found) -> tuple[list[int], list[int]]:
    """The shots whose files a cached dataset was read from (its fingerprint's) aren't there, and are but changed. A shot read
    from HeLab's TXY is there while that TXY is, or the raw file it was made from."""
    info = row.get("info")
    txy = info.get("txy") if isinstance(info, Mapping) else None
    origins = helab_txy.origins_from(txy.get("origins") if isinstance(txy, Mapping) else None)
    times = file_kinds.raw_times(row.get("raw_times"))
    missing: list[int] = []
    changed: list[int] = []
    for shot, size, mtime_ns, *_ in row["fingerprint"]:
        shot, print_ = int(shot), (int(size), int(mtime_ns))
        if shot in origins:
            raw = found.raw.get(shot)
            if print_ in found.helab.get(shot, ()) or raw is not None and times.get(shot) == raw[1]:
                continue
            (missing if raw is None else changed).append(shot)
        elif (now := found.matlab.get(shot)) != print_:
            (missing if now is None else changed).append(shot)
    return missing, changed


def run_of(store: CacheStore, looker: Looker, held: Held) -> UnfoundRun:
    """One run of the list the user is shown (``events.UnfoundRun``): where it was, why HeLab can't tell its cached data is
    still in its files, by its last look, and what the cache holds of it."""
    key = held.key
    found = looker.found.get(key) or Found("away", NOT_CONNECTED)
    counted: set[tuple[str, int]] = set()  # (A raw file read into several layers counts once.)
    shots: set[int] = set()
    missing = changed = 0
    for item in held.items:
        if item.dataset is not None:
            shots.update(int(entry[0]) for entry in item.dataset["fingerprint"])
            data = dataset_files(item.dataset, found)
            missing, changed = missing + len(data[0]), changed + len(data[1])
            continue
        for source in item.sources:
            if item.kind != "raw":
                shots.add(source.shot)
            if (file := ("" if source.kind == "raw" else source.layer, source.shot)) in counted:
                continue
            counted.add(file)
            now = found.source(*source)
            missing, changed = missing + (now is None), changed + (
                now is not None and now != (source.size, source.mtime_ns))
    why: Literal["gone", "missing", "changed", "away"] = (
        found.state if found.state != "there" else "missing" if missing else "changed")
    if why == "away":
        missing = changed = 0
    return {"token": looker.token(held), "key": key, "path": shown_path(store, key), "why": why, "detail": found.detail,
            "missing": missing, "changed": changed, "raw_shots": sum(item.kind == "raw" for item in held.items),
            "txy_shots": len(shots), "converted_shots": 0, "bytes": held.bytes, "seen_at": held.seen_at}


def shown_path(store: CacheStore, key: str) -> str:
    """A stored folder as the user knows it: its path here, else its place on the share or volume last seen with its
    data root, else its data root's name and the rest."""
    path = store._source_path(key)
    if not path.startswith("root://"):
        return path
    from urllib.parse import unquote
    identifier, _, rest = path[7:].partition("/")
    rest = unquote(rest)
    for location, uuid, _ in store.root_locations():
        if uuid == identifier:
            return f"{location.rstrip('/')}/{rest}" if rest else location
    return rest or path


def totals(whys: Iterable[str]) -> tuple[int, int]:
    """Of the runs kept, by ``why``: those whose files weren't found, and those that couldn't be told (away, or
    changed)."""
    reasons = list(whys)
    gone = sum(why in ("gone", "missing") for why in reasons)
    return gone, len(reasons) - gone


__all__ = ["FRESH", "INTERRUPTED", "Found", "Looker", "dataset_files", "files", "run_of", "shown_path", "totals"]

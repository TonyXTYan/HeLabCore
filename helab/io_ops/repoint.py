"""Pointing a run's cached data at the folder its files were moved to (``repoint``; the app's operation ``cache_repoint``).

The cache keeps a run by its folder: its data root's UUID and the path below it. A run folder moved elsewhere (renamed, or
archived on another drive) is another folder to it, so its cached data stays under the old one, unused, until its files are
read again. ``repoint`` moves it, but only for a match: **every** file the cached data was read from has to be in the new
folder with the same contents. A partial or failed match changes nothing and says which files differ.

- **What matches.** A file with the size and modification time HeLab read it with; of those, ``SAMPLE`` raw files and as many
  TXY files are read and compared all the same. A file whose time differs (drives store it more or less finely, and some
  copies lose it) is read whole: a raw file's SHA-256 is compared with the one kept with its pulses (or with HeLab's TXY made
  from it), a TXY file's rows with the cached ones. One that can't be told either way counts as different. More files in the
  new folder are fine.
- **What moves** (``CacheStore.repoint``, one transaction for each run): raw pulses, TXY data, saved results and the folder's
  flags, constants and choices; then HeLab's own converted TXY of the run. What the new folder has already stays, if its own
  files are there; else nothing moves.
- **When the run is still in its old folder**, that folder would lose its cache, so it is refused (``original_there``) unless
  the caller says so (``original=True``).

This module has no user interface: a tool that moves run folders calls ``repoint`` once its copy is verified. It reads source
folders, so it runs in a helper process, in the background lane, and never while working offline."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import os
import time
from typing import Any, Collection, Iterable, Literal, Mapping, NamedTuple, TYPE_CHECKING
from urllib.parse import unquote

from helab.io_ops import fingerprints, helab_txy, stores
from helab.io_ops.archives import SourceFile
from helab.io_ops.events import DifferentFile, RepointedEvent, RepointedRun
from helab.io_ops.infra import Emit, Heartbeat, Pause, _guard, _isdir, _trace, _traced_error, emit
from helab.io_ops.looking import Found, Looker, shown_path
from helab.io_ops.stores import (_raw_removed_event, _removed_event, _results_removed_event, _store_fields,
                                 _txy_removed_event, _usage)

if TYPE_CHECKING:
    from helab.convert.provenance import Provenance
    from helab.utils.cache_store import CacheStore, Held

SAMPLE = 3
# The files a run's outcome names; it counts them all.
MAX_FILES = 200
READ_BLOCK = 8 * 1024 * 1024
Why = Literal["missing", "size", "contents", "unknown"]


@dataclass
class _Match:
    """The comparison of one run's cached data with a folder: ``differ`` empty, it matches, and ``raw`` and ``matlab``
    say how each of its files is there now."""
    raw: dict[int, tuple[int, str]] = field(default_factory=dict)
    times: dict[tuple[int, int], int] = field(default_factory=dict)  # A raw file's shot and time then → its time now.
    matlab: dict[int, int] = field(default_factory=dict)
    helab: set[tuple[int, tuple[int, int]]] = field(default_factory=set)  # HeLab's TXY that are there: shot, size and time.
    unmade: set[str] = field(default_factory=set)
    differ: list[DifferentFile] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)  # Its files there that may still be being written: nothing compared.
    matched: int = 0


@dataclass(frozen=True)
class _RawSource:
    """A raw file as something cached was made from it: its size (None: not known), time, and SHA-256 ("": not known)."""
    size: int | None
    mtime_ns: int
    sha256: str


class Repointed(NamedTuple):
    """What ``repoint`` did: ``runs``, and ``settings``, the folders (old, new) with nothing cached themselves whose flags,
    constants and choices moved along."""
    runs: list[RepointedRun]
    settings: list[list[str]] = []
    settings_left: list[list[str]] = []  # The new folder and what of ``SETTINGS`` it keeps, as the old one's differs.


def repoint(store: CacheStore, old: str, new: str, send: Emit = emit, *, only: Collection[str] | None = None,
            original: bool = False, temps: str = "") -> Repointed:
    """Point what the cache holds of the folder ``old`` and the folders below it at ``new`` and the same folders below that,
    each run by itself: moved only if every file its cached data was read from is there (the module docstring). Returns what
    became of each run (one that didn't move is as it was), and the folders whose settings moved along.

    ``old``: the folder's path, or its key in the store (``root://<uuid>/…``, for one that isn't there any more; ``only``:
    just these runs below it, by key). ``new``: a path. ``store``: opened with both as source paths
    (``stores._cache_store``). ``original``: move it even if the run is still in ``old`` too. ``temps``: HeLab's temp folder,
    whose converted TXY are the run's too. ``send`` gets heartbeats, and a ``removed`` event for each folder that lost its
    cached data."""
    from helab.utils.cache_paths import UnresolvedRemotePath
    from helab.utils.cache_store import PURGE_KINDS, StoreError
    new = os.path.abspath(new)
    try:
        old_key = store._path_key(old).rstrip("/")
    except UnresolvedRemotePath:
        return Repointed([_refused(old, old, new, "no_root", "HeLab caches nothing of a folder outside a data root")])
    keys = [key for key in store.cached_folders(PURGE_KINDS) if _below(key, old_key) and (only is None or key in only)]
    if not keys:
        return Repointed([_refused(old_key, shown_path(store, old_key), new, "nothing", "Nothing of it is cached")])
    mover = _Mover(store, send, original, temps)
    runs: list[RepointedRun] = []
    for key in keys:
        Pause.checkpoint(send)
        path = _join(new, key[len(old_key):])
        try:
            runs.append(mover.move(key, path))
        except (StoreError, ValueError, OSError) as exc:  # (This run's; the others go on.)
            runs.append(_refused(key, shown_path(store, key), path, "failed", str(exc)))
    if only is None and any(run["outcome"] == "moved" for run in runs):
        mover.move_settings(old_key, new, keys)
    for run in runs:
        if run["outcome"] == "moved":
            run["constants_above"] = [shown_path(store, key) for key in store.constants_above(run["key"])
                                      if not _below(run["new_key"], key)]
    return Repointed(runs, mover.settings, mover.settings_left)


def cache_repoint(cache_options: dict[str, Any], old: str, new: str, send: Emit = emit, *,
                  only: Collection[str] | None = None, original: bool = False, temps: str = "") -> None:
    """``repoint`` as the app runs it: ends with ``repointed``, what became of each run."""
    from helab.utils.cache_paths import UnresolvedRemotePath
    from helab.utils.data_roots import NoDataRoot
    new = os.path.abspath(new)
    paths = [new, old]
    if old.startswith("root://"):
        with stores._cache_store(cache_options["directory"], local_lane=True) as probe:
            paths[1] = probe._source_path(old)  # (Its drive, to see whether the run is still there; if it is known.)
    try:
        try:
            store = stores._cache_store(cache_options["directory"], [path for path in paths if os.path.isabs(path)])
        except UnresolvedRemotePath:
            store = stores._cache_store(cache_options["directory"], [new])
    except UnresolvedRemotePath as exc:
        # (As ``repoint`` says it: the app knows no data root there.)
        event: RepointedEvent = {"kind": "repointed", "old": old, "new": new, "next_deadline": None, "settings": [], "settings_left": [],
                                 "runs": [
            _refused(old, old, new, "no_root", NO_ROOT if isinstance(exc, NoDataRoot) else str(exc))]}
        send(event)
        return
    with store:
        done = repoint(store, old, new, send, only=only, original=original, temps=temps)
        event = {"kind": "repointed", "old": old, "new": new, "runs": done.runs, "settings": done.settings,
                 "settings_left": done.settings_left,
                 "next_deadline": stores._deadline(store),
                 **_store_fields(store), **_usage(store)}
        send(event)


NO_CACHE = "The new folder is set to Don't cache"
SETTINGS = {"folder_prefs": "folder flags", "convert_prefs": "converter choice", "folder_constants": "folder constants",
            "cache_policy": "cache policy", "txy_source_prefs": "TXY choice"}
NO_ROOT = "It isn't in a data root, so HeLab caches nothing of it"


class _Mover:
    def __init__(self, store: CacheStore, send: Emit, original: bool, temps: str) -> None:
        self.store, self.send, self.original = store, send, original
        self.looker = Looker(store, send, temps=temps)
        self.beat = Heartbeat(send, "comparing the files")
        self.settings: list[list[str]] = []
        self.settings_left: list[list[str]] = []
        self._options = {"cache_base": os.path.dirname(os.path.abspath(store.root)), "temps": temps}

    def move(self, key: str, path: str) -> RepointedRun:
        """One run's cached data, from its folder (as stored) to ``path``."""
        from helab.utils.cache_paths import UnresolvedRemotePath
        from helab.utils.cache_store import PURGE_KINDS, SaveRejected
        store, shown = self.store, shown_path(self.store, key)
        held = store.held(key, PURGE_KINDS)
        if held is None:
            return _refused(key, shown, path, "nothing", "Nothing of it is cached")
        try:
            new_key = store._path_key(path)
        except UnresolvedRemotePath:
            return _refused(key, shown, path, "no_root", NO_ROOT, held)
        if new_key == key:
            return _refused(key, shown, path, "same", "It is the folder it was read from", held)
        flags = store.read_prefs([path])[path]
        if flags.failed:
            raise ValueError(flags.error)
        if (flags.value or {}).get("no_cache"):
            return _refused(key, shown, path, "no_cache", NO_CACHE, held)
        there = store.held(new_key, PURGE_KINDS)
        if store.results_waiting(key) or any(
                item.kind == "waiting" for one in (held, there) if one is not None for item in one.items):
            return _refused(key, shown, path, "waiting", "Data of it waits for your answer (Make room) first", held)
        looked_at = time.time()
        found = self.looker.look(new_key)
        if found.state != "there":
            return _refused(key, shown, path, "not_there", found.detail or "There is no such folder", held)
        if there is not None and there.split(self.looker.there[new_key])[1] is not None:
            return _refused(key, shown, path, "occupied", "HeLab has cached data of that folder whose files aren't there, "
                            "or changed", held)
        converted = self._converted(key)
        match = self._compare(held, found, path, converted, looked_at)
        if match.unsettled:
            return _refused(key, shown, path, "unsettled", f"{', '.join(match.unsettled[:3])}"
                            f"{' and others' if len(match.unsettled) > 3 else ''} there may still be being written (changed just "
                            "now, or dated in the future). Try again in a moment", held)
        if match.differ:
            return {**_refused(key, shown, path, "differs", "", held), "matched": match.matched,
                    "differ": len(match.differ), "files": match.differ[:MAX_FILES]}
        if not self.original:
            self.looker.look(key)
            if held.split(self.looker.there[key])[1] is None:
                return _refused(key, shown, path, "original_there", "Its files are still in the old folder too", held)
        # (Comparing may have taken long: they must still be the files compared.)
        self.looker.look(new_key)
        again = self.looker.fresh(new_key)
        if again.state != "there" or self.looker.stale(new_key) or any(again.raw.get(shot) != found.raw.get(shot) for shot in match.raw) or any(
                again.matlab.get(shot) != found.matlab.get(shot) for shot in match.matlab) or any(
                print_ not in again.helab.get(shot, ()) for shot, print_ in match.helab):
            return _refused(key, shown, path, "changed", "Its files there changed while HeLab compared them", held)
        try:
            left = store.repoint(key, new_key, token=held.token(), new_token="" if there is None else there.token(),
                          raw=match.raw, matlab=match.matlab, unmade=match.unmade)
        except SaveRejected as exc:
            if exc.reason == "no_cache":
                return _refused(key, shown, path, "no_cache", NO_CACHE, held)
            return _refused(key, shown, path, "changed", str(exc), held)
        self.settings_left += [[path, SETTINGS[table]] for table in left]
        self._move_converted(key, new_key, path, match, converted)
        self.forget(key)
        return {**_refused(key, shown, path, "", "", held), "outcome": "moved", "new_key": new_key,
                "matched": match.matched}

    def move_settings(self, old_key: str, new: str, runs: Collection[str]) -> None:
        """The flags, constants and choices of folders that hold no cached data themselves, at or below ``old_key`` (a day of
        runs, a run set to Don't cache): moved if the folder is gone, is there in its new place, and left no cached run
        behind. What the new folder has set stays."""
        from helab.utils.cache_paths import UnresolvedRemotePath
        from helab.utils.cache_store import PURGE_KINDS
        left = list(self.store.cached_folders(PURGE_KINDS))
        for key in self.store.settings_folders(old_key):
            path = _join(new, key[len(old_key):])
            if key in runs or any(_below(run, key) for run in left) or self.looker.look(key).state != "gone":
                continue
            try:
                if _isdir(path, "repoint: folder"):
                    stays = self.store.repoint_settings(key, self.store._path_key(path))
                    self.settings_left += [[path, SETTINGS[table]] for table in stays]
                    self.settings.append([self.store._source_path(key), path])
            except (OSError, UnresolvedRemotePath):
                continue

    def forget(self, key: str) -> None:
        """Tell the app that this folder has nothing cached or set any more."""
        from helab.utils.cache_store import KINDS, Removal, ResultRemoval
        path = self.store._source_path(key)
        self.send(_removed_event(Removal(KINDS, (path,))))
        self.send(_raw_removed_event([path], 0, 0))
        self.send(_txy_removed_event([path], [], 0))
        self.send(_results_removed_event(ResultRemoval((path,))))

    # Comparing

    def _compare(self, held: Held, found: Found, path: str, converted: list[_Converted], looked_at: float) -> _Match:
        match = _Match()
        raw, matlab = self._sources(held, found, converted, match)
        # Files still being written are never read, nor taken for what they will be (the settle time, as a load's).
        after = looked_at - fingerprints.SETTLE_SECONDS if fingerprints.SETTLE_SECONDS > 0 else math.inf
        match.unsettled = [found.names.get((kind, shot), f"shot {shot}") for kind, shots, files in (
            ("raw", raw, found.raw), ("matlab", matlab, found.matlab)) for shot in sorted(shots)
            if shot in files and files[shot][1] / 1e9 > after] + [
            f"HeLab's TXY of shot {shot}" for shot, print_ in sorted(match.helab) if print_[1] / 1e9 > after]
        if match.unsettled:
            return match
        sample = _sample([shot for shot, sources in raw.items() if any(source.sha256 for source in sources)])
        for shot, sources in sorted(raw.items()):
            Pause.checkpoint(self.send)
            now, name = found.raw.get(shot), found.names.get(("raw", shot), f"d{shot}.txt")
            why = self._raw_differs(os.path.join(path, name), now, sources, shot in sample)
            _note(match, name, why)
            if now is not None:
                match.raw[shot] = now[1], name
                match.times.update({(shot, source.mtime_ns): now[1] for source in sources})
        arrays = _Arrays(self.store, held)
        sample = _sample(list(matlab))
        for shot in arrays.ordered(matlab):
            Pause.checkpoint(self.send)
            prints = matlab[shot]
            now, name = found.matlab.get(shot), found.names.get(("matlab", shot), f"d_txy_forc{shot}.txt")
            why = self._txy_differs(os.path.join(path, name), now, prints, arrays, shot, shot in sample)
            _note(match, name, why)
            if now is not None:
                match.matlab[shot] = now[1]
        return match

    def _sources(self, held: Held, found: Found, converted: list[_Converted], match: _Match) -> tuple[
            dict[int, list[_RawSource]], dict[int, set[tuple[int, int]]]]:
        """The raw files and MATLAB's TXY files the cached data was read from, as it knows them. HeLab's TXY are its own: the
        raw file each was made from has to match, by the record of the conversion."""
        raw: dict[int, list[_RawSource]] = {}
        matlab: dict[int, set[tuple[int, int]]] = {}
        rows = self.store.raw_rows(held.key)
        if rows.failed:
            raise ValueError(rows.error)
        for row in (rows.value or {}).values():
            raw.setdefault(row.shot, []).append(_RawSource(row.size, row.mtime_ns, row.sha256))
        for item in held.items:
            for source in item.sources if item.kind == "txy" else ():
                if source.kind == "raw":
                    raw.setdefault(source.shot, []).append(_RawSource(source.size, source.mtime_ns, ""))
                elif source.layer == "matlab":
                    matlab.setdefault(source.shot, set()).add((source.size, source.mtime_ns))
                else:
                    self._helab(source.layer, source.shot, (source.size, source.mtime_ns), found, converted, raw, match)
            if item.dataset is None:
                continue
            info = item.dataset.get("info") or {}
            origins = helab_txy.origins_from((info.get("txy") or {}).get("origins"))
            for shot, size, mtime_ns in item.dataset["fingerprint"]:
                if (origin := origins.get(int(shot))) is None:
                    matlab.setdefault(int(shot), set()).add((int(size), int(mtime_ns)))
                else:
                    self._helab(origin, int(shot), (int(size), int(mtime_ns)), found, converted, raw, match)
        for record in (one for folder in converted for one in folder.records.values()):
            # (A file whose pulses aren't cached, so nothing above has its checksum: that of its conversion to a TXY.)
            same = [source for source in raw.get(record.shot, ())
                    if (source.size, source.mtime_ns) == (record.raw_size, record.raw_mtime_ns)]
            if record.raw_sha256 and same and not any(source.sha256 for source in same):
                raw[record.shot].append(_RawSource(record.raw_size, record.raw_mtime_ns, record.raw_sha256))
        return raw, matlab

    @staticmethod
    def _helab(layer: str, shot: int, print_: tuple[int, int], found: Found, converted: list[_Converted],
               raw: dict[int, list[_RawSource]], match: _Match) -> None:
        """A shot read from HeLab's TXY of it: in the new folder beside its raw file, or in HeLab's own folder, whose record
        says which raw file it was made from."""
        if print_ in found.helab.get(shot, ()):
            match.helab.add((shot, print_))
            match.matched += 1
            return
        record = next((one for folder in converted for one in folder.records.values()
                       if one.shot == shot and (one.txy_size, one.txy_mtime_ns) == print_), None)
        if record is None:
            match.unmade.add(layer)
            # (Only its raw file could say, and nothing here knows which it was, unless its pulses are cached too.)
            if not raw.get(shot):
                raw[shot] = [_RawSource(None, 0, "")]
        else:
            raw.setdefault(shot, []).append(_RawSource(record.raw_size, record.raw_mtime_ns, record.raw_sha256))

    def _raw_differs(self, path: str, now: tuple[int, int] | None, sources: list[_RawSource], sampled: bool) -> Why | None:
        if now is None:
            return "missing"
        if any(source.size not in (None, now[0]) for source in sources):
            return "size"
        same = all(source.size is not None and source.mtime_ns == now[1] for source in sources)
        known = {source for source in sources if source.sha256}
        if len({source.sha256 for source in known}) > 1:
            return "unknown"  # (Its pulses and its TXY come from different contents.)
        if same and not sampled:
            return None
        if not known or any(
                not source.sha256 and source.mtime_ns != now[1]
                and not any(source.mtime_ns == one.mtime_ns for one in known) for source in sources):
            return None if same else "unknown"
        read = self._read(path, now, hashlib.sha256())
        return "unknown" if read is None else None if read == next(iter(known)).sha256 else "contents"

    def _txy_differs(self, path: str, now: tuple[int, int] | None, prints: set[tuple[int, int]], arrays: _Arrays,
                     shot: int, sampled: bool) -> Why | None:
        import numpy as np
        from helab.io_ops.txy_cache import txy_array
        if now is None:
            return "missing"
        if any(size != now[0] for size, _ in prints):
            return "size"
        same = prints == {now}
        if same and not sampled:
            return None
        cached = arrays.of(shot)
        if not cached:
            return None if same else "unknown"  # (Its rows aren't cached: the file couldn't be read then.)
        text = self._read(path, now, None)
        if text is None:
            return "unknown"
        try:
            rows = txy_array(text)
        except (ValueError, UnicodeError):
            return "contents"
        return None if all(np.array_equal(rows, one, equal_nan=True) for one in cached) else "contents"

    def _read(self, path: str, now: tuple[int, int], digest: Any) -> Any:
        """A file's SHA-256 (with ``digest``) or its bytes; None if it can't be read, or changed since it was listed."""
        _guard(path)
        blocks: list[bytes] = []
        size = 0
        try:
            with SourceFile(path) as stream:  # (On a disk, or in a zip that the run was packed into.)
                before = stream.stat()
                while block := stream.read(READ_BLOCK):
                    size += len(block)
                    if digest is None:
                        blocks.append(block)
                    else:
                        digest.update(block)
                    self.beat(0)
                after = stream.stat()
        except OSError as exc:
            _traced_error("read", path, "repoint: comparing", exc)
            return None
        _trace("read", path, "repoint: comparing", bytes=size)
        if {(before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns)} != {now} or size != now[0]:
            return None
        return b"".join(blocks) if digest is None else digest.hexdigest()

    # HeLab's own converted TXY

    def _converted(self, key: str) -> list[_Converted]:
        found = []
        for folder in helab_txy.folders(self.store._source_path(key), self._options, key):
            if os.path.isdir(folder):
                root, name = os.path.split(folder)
                found.append(_Converted(folder, helab_txy.converted_source(root, name)[2]))
        return found

    def _move_converted(self, old_key: str, new_key: str, path: str, match: _Match, converted: list[_Converted]) -> None:
        """HeLab's converted TXY of the run, renamed to the new folder's; best effort (what stays is found by neither, and
        is made again). Not into a folder that is there already."""
        from helab.io_ops.convert import folder_for
        by_path = "path:" + os.path.abspath(self.store._source_path(old_key)), "path:" + path
        there = {folder.folder for folder in converted}
        for base, before, after in ((self._options["cache_base"], old_key, new_key),
                                    (self._options["temps"], old_key, new_key), (self._options["temps"], *by_path)):
            if base and folder_for(base, before) in there:
                helab_txy.move_converted(folder_for(base, before), folder_for(base, after), after, path, match.times)


@dataclass(frozen=True)
class _Converted:
    folder: str
    records: Mapping[tuple[str, int], Provenance]


class _Arrays:
    """A run's cached MATLAB TXY rows, read as they are asked for: a segment of the layer at a time, so ``ordered`` first."""

    def __init__(self, store: CacheStore, held: Held) -> None:
        self.store, self.key = store, held.key
        self.dataset = any(item.kind == "dataset" for item in held.items)
        self._data: dict[int, Any] | None = None
        layer = (store.txy_layers(held.key).value or {}).get("matlab") if any(
            item.kind == "txy" and item.name == "matlab" for item in held.items) else None
        self._segments = {shot: entry.seq for shot, entry in layer.entries.items()} if layer is not None else {}
        self._read: tuple[int, dict[int, Any]] = -1, {}

    def ordered(self, shots: Iterable[int]) -> list[int]:
        return sorted(shots, key=lambda shot: (self._segments.get(shot, -1), shot))

    def of(self, shot: int) -> list[Any]:
        from helab.utils.cache_store import unpack_dataset
        found = []
        if (segment := self._segments.get(shot)) is not None:
            if self._read[0] != segment:
                read = self.store.read_txy_shots(self.key, "matlab", [
                    other for other, seq in self._segments.items() if seq == segment])
                if read.failed:
                    raise ValueError(read.error)
                self._read = segment, read.value or {}
            found += [self._read[1][shot]] if shot in self._read[1] else []
        if self.dataset:
            if self._data is None:
                packed = self.store.read_dataset(self.key)
                if packed.value is None:
                    raise ValueError(packed.error or "The cached data could not be read")
                self._data = unpack_dataset(packed.value[1]) or {}
            found += [self._data[shot]] if shot in self._data else []
        return found


def _note(match: _Match, name: str, why: Why | None) -> None:
    if why is None:
        match.matched += 1
    else:
        match.differ.append({"name": name, "why": why})


def _sample(shots: Iterable[int]) -> set[int]:
    """At most ``SAMPLE`` of them, spread from the first to the last."""
    ordered = sorted(shots)
    if len(ordered) <= SAMPLE:
        return set(ordered)
    return {ordered[index * (len(ordered) - 1) // (SAMPLE - 1)] for index in range(SAMPLE)}


def _below(key: str, folder: str) -> bool:
    return key == folder or key.startswith(folder + "/")


def _join(path: str, suffix: str) -> str:
    return os.path.join(path, *(unquote(part) for part in suffix.split("/") if part))


def _refused(key: str, shown: str, new: str, reason: str, detail: str, held: Held | None = None) -> RepointedRun:
    shots = {int(entry[0]) for item in held.items if item.dataset for entry in item.dataset["fingerprint"]} | {
        source.shot for item in held.items if item.kind == "txy" for source in item.sources} if held is not None else set()
    return {"key": key, "path": shown, "new": new, "new_key": "", "outcome": "refused", "reason": reason, "detail": detail,
            "matched": 0, "differ": 0, "files": [],
            "raw_shots": sum(item.kind == "raw" for item in held.items) if held is not None else 0,
            "txy_shots": len(shots), "bytes": held.bytes if held is not None else 0, "constants_above": []}


__all__ = ["cache_repoint", "repoint"]

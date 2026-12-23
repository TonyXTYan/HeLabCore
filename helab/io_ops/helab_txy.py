"""Finding HeLab's own TXY for a load or Live check (Q6.6): where ``convert`` put them, current only.

``io_ops.convert`` writes a source folder's ``d_txy_helab_<tag>_<N>.txt`` (Q18.4: ``<tag>`` the profile's,
``profile.file_tag``) to ``folder_for(base, identity)`` and its provenance row to the base's
``converted-txy/index.sqlite`` (``provenance.TxyIndex``): base the cache folder (output ``cache``, with a
data root) or HeLab's temp folder (output ``temp``, no data root, or a Don't cache folder), identity the
folder's ``root://`` key or ``path:<absolute path>``; or the TXY beside the raw files (its row, if this
computer made it, in that index). A load asks for one profile, by its
tag and hash (``profile_tag``, ``profile_hash``; "" takes any in HeLab's folders), and takes a shot's
HeLab TXY only when it is **current**: in HeLab's folders by its provenance (``provenance.stale``: the
raw file and TXY as recorded, the profile's hash), beside the raw files by its name's tag and its date
(``provenance.beside_stale``: newer than the raw file), as any computer can tell. A shot the caller
already holds from the same TXY (same size and mtime, ``trusted``) isn't looked up again: TXY are
written once. A load that takes a TXY from a folder marks it used in the index (``LAST_USED_STEP``).
Untagged files of HeLab before Q18.4 (``d_txy_helab_<N>.txy``) are never taken.

The folders' mtimes (``folder_state``) let a quick check or a Live check see that nothing was
converted since, as the source folder's own mtime does for MATLAB's TXY (beside ones are in the
source folder's listing).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
import time
from typing import Any, Callable, Mapping, Sequence, TYPE_CHECKING

from helab.io_ops.events import ConvertedSummaryField, ConvertedUsageField
from helab.io_ops.fingerprints import _quick_mtime
from helab.io_ops import infra
from helab.io_ops.infra import _entry_stat

if TYPE_CHECKING:
    from helab.convert.provenance import Provenance

# A folder's ``last_used`` in the index is moved on by a load at most this often (seconds).
LAST_USED_STEP = 3600.0

# The app's options in a load's payload (``txy``): ``source`` (txy_sources.SOURCES), ``profile_hash``
# and ``profile_tag`` (the profile asked for; "": any, in HeLab's folders only), ``profile`` (its name,
# version and calibrated, for TXY beside the raw files that have no record here), ``cache_base`` (the
# cache folder's parent, as convert's base; "" when the cache is off), ``temps`` (HeLab's temp folder) and
# ``reading`` (a headless run's: the index is opened read only, and one that can't be read is an error).


@dataclass(frozen=True)
class HelabShot:
    shot: int
    file: str  # Absolute: in HeLab's folder, or beside the raw file.
    size: int
    mtime_ns: int
    profile_hash: str
    profile: dict[str, Any]  # name, version, calibrated
    converted_at: float

    @property
    def fingerprint(self) -> tuple[int, int, int]:
        return self.shot, self.size, self.mtime_ns


def beside_wanted(name: str, options: Mapping[str, Any]) -> bool:
    """A source listing's ``d_txy_helab_<tag>_<N>.txt`` is of the profile asked for (its tag): only those
    are kept as the listing's beside entries, one per shot."""
    from helab.convert.provenance import parse_txy_name
    parsed = parse_txy_name(name)
    return parsed is not None and parsed[0] == str(options.get("profile_tag") or "")


def beside_tag(name: str, options: Mapping[str, Any]) -> str | None:
    """The tag of a source listing's ``d_txy_helab_<tag>_<N>.txt`` when it is one of the profiles a load's
    entries ask for (Q53.2: a list asks for several), else None."""
    from helab.convert.provenance import parse_txy_name
    from helab.utils.txy_sources import payload_entries
    parsed = parse_txy_name(name)
    if parsed is None:
        return None
    entries = payload_entries(options)
    if len(entries) > 1:
        return parsed[0]  # (A list of several entries falls back to any HeLab TXY, Q~2: every tag is kept.)
    return parsed[0] if any(item.get("tag") == parsed[0] for item in entries) else None


Beside = dict[str, dict[int, "os.DirEntry[str]"]]  # tag → shot → a HeLab TXY beside the raw files.


def add_beside(beside: Beside, name: str, shot: int, entry: os.DirEntry[str], options: Mapping[str, Any]) -> None:
    """Keep a listing's HeLab TXY beside the raw files when its tag is one the load asks for."""
    tag = beside_tag(name, options)
    if tag is not None:
        beside.setdefault(tag, {})[shot] = entry


def is_beside(beside: Beside, shot: int, filename: str) -> bool:
    """``filename`` is one of the listing's HeLab TXY beside the raw files (named in the source folder)."""
    return any(shot in by_shot and by_shot[shot].path == filename for by_shot in beside.values())


def beside_any(beside: Beside, shot: int) -> os.DirEntry[str] | None:
    """A HeLab TXY of ``shot`` beside the raw files, any tag asked for (they are all in the source folder)."""
    return next((by_shot[shot] for by_shot in beside.values() if shot in by_shot), None)


def folders(path: str, options: Mapping[str, Any], key: str) -> list[str]:
    """HeLab's folders that may hold this source folder's conversions, in the order looked at."""
    from helab.io_ops.convert import folder_for
    found: list[str] = []
    cache_base, temps = str(options.get("cache_base") or ""), str(options.get("temps") or "")
    by_path = "path:" + os.path.abspath(path)
    for base, identity in ((cache_base, key), (temps, key), (temps, by_path)):
        if base and identity:
            folder = folder_for(base, identity)
            if folder not in found:
                found.append(folder)
    return found


def folder_state(candidates: list[str], listed_at: float) -> list[list[Any]]:
    """``[[folder, mtime_ns]]`` of the folders that exist; mtime None when too close to now to trust
    (``_quick_mtime``): a check that finds the same list knows nothing was converted since."""
    state: list[list[Any]] = []
    for folder in candidates:
        try:
            info = os.stat(folder)  # (HeLab's own folder, not a source folder: not traced as one.)
        except (FileNotFoundError, NotADirectoryError):
            continue
        state.append([folder, _quick_mtime(info, listed_at)])
    return state


def state_unchanged(saved: Any, now: list[list[Any]]) -> bool:
    """A saved ``folder_state`` still holds (and none of its mtimes was too recent to trust)."""
    return isinstance(saved, list) and saved == now and all(entry[1] is not None for entry in now)


def find(path: str, options: Mapping[str, Any], key: str, beside: Mapping[int, os.DirEntry[str]],
         raw: Mapping[int, os.DirEntry[str]], trusted: Mapping[int, tuple[int, int, str]] | None = None,
         only: set[int] | None = None, look_in_folders: bool = True) -> dict[int, HelabShot]:
    """This folder's current HeLab TXY by shot. ``beside``: the source listing's TXY of the profile asked
    for (``beside_wanted``); ``raw``: its ``d<N>.txt`` entries (a shot needs its raw file to be current);
    ``trusted``: shot → (size, mtime, origin) the caller holds: the same TXY of the profile asked for (its
    record isn't read again: a TXY and its record are written once, and raw files are never rewritten,
    Tony 2026-10-20); ``only``: the shots the source could take from HeLab (``could_take``; None: all),
    so a check reads no record of a shot MATLAB's TXY wins. ``look_in_folders`` False: beside the raw files
    only (Q~2's any-HeLab stage looks at HeLab's folders once, for every profile)."""
    from helab.convert import provenance
    from helab.convert.provenance import beside_stale, parse_txy_name, stale, txy_name
    from helab.utils.txy_sources import HELAB_ORIGIN
    wanted = str(options.get("profile_hash") or "")
    wanted_tag = str(options.get("profile_tag") or "")
    trusted = trusted or {}
    found: dict[int, HelabShot] = {}
    raw_stats: dict[int, tuple[int, int]] = {}

    def raw_stat(shot: int) -> tuple[int, int] | None:
        if shot not in raw_stats:
            entry = raw.get(shot)
            if entry is None:
                return None
            try:
                info = _entry_stat(entry, "helab txy: raw")
            except OSError:
                return None
            raw_stats[shot] = (info.st_size, info.st_mtime_ns)
        return raw_stats[shot]

    beside_stats: dict[int, tuple[str, int, int]] = {}
    for shot, entry in beside.items():
        if only is not None and shot not in only:
            continue
        try:
            info = _entry_stat(entry, "helab txy: beside")
        except OSError:
            continue
        beside_stats[shot] = (entry.path, info.st_size, info.st_mtime_ns)

    def held_here(shot: int, candidate: tuple[str, int, int] | None) -> bool:
        """Held from this very TXY (written once): taken without reading its row."""
        held = trusted.get(shot)
        if (candidate is None or held is None or held[:2] != candidate[1:] or not held[2].startswith(HELAB_ORIGIN)
                or wanted and held[2] != HELAB_ORIGIN + wanted):
            return False
        found[shot] = HelabShot(shot, candidate[0], candidate[1], candidate[2], held[2][len(HELAB_ORIGIN):], {}, 0.0)
        return True

    # Beside the raw files: the profile's tag in the name, current while newer than the raw file.
    if wanted_tag and wanted:
        for shot, there in beside_stats.items():
            if held_here(shot, there):
                continue
            stats = raw_stat(shot)
            if stats is None or beside_stale(stats[1], there[2]) is not None:
                continue
            profile = options.get("profile")
            found[shot] = HelabShot(shot, there[0], there[1], there[2], wanted,
                                    dict(profile) if isinstance(profile, Mapping) else {"name": wanted_tag},
                                    there[2] / 1e9)

    for folder in folders(path, options, key) if look_in_folders else ():
        here_stats: dict[tuple[str, int], tuple[str, int, int]] = {}
        try:
            # HeLab's own folder (under the cache or temp folder), not a source folder: plain calls.
            with os.scandir(folder) as directory:
                for entry in directory:
                    parsed = parse_txy_name(entry.name)
                    if parsed is None or wanted_tag and parsed[0] != wanted_tag or only is not None and parsed[1] not in only:
                        continue
                    try:
                        info = entry.stat()
                    except OSError:
                        continue
                    here_stats[parsed] = (entry.path, info.st_size, info.st_mtime_ns)
        except (FileNotFoundError, NotADirectoryError):
            continue
        # Held ones first: their rows aren't read (none at all when every TXY here is held).
        look = sorted(tagged for tagged, here in here_stats.items()
                      if not (tagged[1] not in found and held_here(tagged[1], here)))
        look = [tagged for tagged in look if not (tagged[1] in found and not found[tagged[1]].profile)]
        if not look:
            continue
        root, name = os.path.dirname(folder), os.path.basename(folder)
        records = (provenance.read_shots_only if options.get("reading") else provenance.read_shots)(
            root, name, tag=wanted_tag, shots={shot for _, shot in look})
        took = False
        for tag, shot in look:
            if shot in found and not found[shot].profile:
                continue
            record = records.get((tag, shot))
            # (Beside ones were judged by their date above; their rows only name them.)
            if record is None or record.output == "beside" or record.txy_name != txy_name(tag, shot):
                continue
            stats = raw_stat(shot)
            if stats is None:
                continue
            here = here_stats[(tag, shot)]
            if stale(record, raw_size=stats[0], raw_mtime_ns=stats[1],
                     profile_hash=wanted or record.profile_hash, txy=here[1:]) is not None:
                continue
            previous = found.get(shot)
            if previous is None or previous.converted_at < record.converted_at:
                found[shot] = HelabShot(shot, here[0], here[1], here[2], record.profile_hash,
                                        {"name": record.profile_name, "version": record.profile_version,
                                         "calibrated": record.profile_calibrated}, record.converted_at)
                took = True
        if took and not options.get("reading"):  # (A headless run changes nothing, not even the last use.)
            _mark_used(root, name)
    return found


def _mark_used(root: str, name: str) -> None:
    """Move the folder's ``last_used`` on (at most every ``LAST_USED_STEP``); a load never fails for it.
    A use not written (that step, or the index busy) is sent as ``txy_unmarked``: the app writes it in the
    background about every 10 minutes and as it quits (Q30.3, A30.4, ``mark_used``)."""
    import sqlite3
    import time
    from helab.convert.provenance import open_index
    index = open_index(root, write=False)
    if index is None:
        return
    now = time.time()
    try:
        index.conn.execute("PRAGMA busy_timeout = 200")  # (A load never waits on a conversion's write for it.)
        written = index.touch(name, now, LAST_USED_STEP)
    except sqlite3.Error:
        written = False
    finally:
        index.close()
    if not written:
        infra.emit({"kind": "txy_unmarked", "root": root, "folder": name, "at": now})


def mark_used(marks: list[list[Any]]) -> list[list[Any]]:
    """The last uses loads didn't write this session (``txy_unmarked``: [root, folder, at]), written in the
    background about every 10 minutes (A30.4) and as the app quits (Q30.3), each only if newer than the
    row's; the marks a busy or failing index left unwritten, to try again. Best effort: a missing, newer or
    unreadable index is left as it is (the shot rows never depend on it)."""
    import sqlite3
    from helab.convert.provenance import open_index
    unwritten: list[list[Any]] = []
    for root in dict.fromkeys(str(mark[0]) for mark in marks):
        index = open_index(root, write=False)
        if index is None:
            continue
        try:
            index.conn.execute("PRAGMA busy_timeout = 500")  # (Quitting waits at most a moment.)
            for mark in (mark for mark in marks if mark[0] == root):
                _, folder, at = mark
                try:
                    index.conn.execute("UPDATE folders SET last_used = ? WHERE folder = ? AND last_used < ?",
                                       (float(at), str(folder), float(at)))
                except sqlite3.Error:
                    unwritten.append(list(mark))
        finally:
            index.close()
    return unwritten


def on_read(raw: Mapping[int, os.DirEntry[str]], helab: Mapping[int, HelabShot], only: set[int] | None,
            options: Mapping[str, Any], matlab: Mapping[int, Any] | None = None,
            held: Mapping[int, str] | None = None, over_matlab: bool | None = None) -> dict[int, HelabShot]:
    """Caching v2 stage 3 (store-v4): the shots a load converts on read, by shot: each raw file without a
    current HeLab TXY of the profile asked for (``helab``), among those the source could take (``only``), named
    by its raw file with the raw file's size and mtime (so the settle time and the layer's key are the raw
    file's). A shot ``matlab`` (MATLAB's TXY) has too is left out unless the source converts over MATLAB's
    (``txy_sources.converts_over_matlab``: HeLab only; HeLab priority only with Q50.1's flag), but not one the
    caller holds from HeLab's TXY (``held``: Live's origins; SQ-1, as ``could_take`` keeps them): a shot Live
    converted on read stays HeLab's when MATLAB's TXY of it appears. A raw file that can't be stat'ed is left
    out. ``over_matlab``: whether ``matlab`` blocks nothing (None: as the source says; ``find_list`` says it per
    list, Q~1)."""
    from helab.utils import txy_sources
    if over_matlab is None:
        over_matlab = txy_sources.converts_over_matlab(str(options.get("source") or ""))
    wanted = str(options.get("profile_hash") or "")
    if not wanted:
        return {}
    profile = options.get("profile")
    info = dict(profile) if isinstance(profile, Mapping) else {}
    found: dict[int, HelabShot] = {}
    for shot, entry in raw.items():
        if (shot in helab or only is not None and shot not in only
                or not over_matlab and shot in (matlab or {}) and not (held or {}).get(shot, "")):
            continue
        try:
            stat = _entry_stat(entry, "helab txy: raw")
        except OSError:
            continue
        found[shot] = HelabShot(shot, entry.path, stat.st_size, stat.st_mtime_ns, wanted, info, 0.0)
    return found


def could_take(source: str, raw: Mapping[int, Any], matlab: Mapping[int, Any],
               held: Mapping[int, str] | None = None) -> set[int] | None:
    """The shots ``source`` could take from HeLab's TXY, for ``find``'s ``only``: with MATLAB priority those
    MATLAB's lack, and those held from HeLab's (kept while there); every shot for the other sources (None)."""
    from helab.utils.txy_sources import MATLAB_PRIORITY
    from helab.utils.txy_sources import normal_source
    if normal_source(source) != MATLAB_PRIORITY:
        return None
    return (set(raw) - set(matlab)) | set(held or {})


def compose(source: str, matlab: Mapping[int, str], helab: Mapping[int, HelabShot],
            held: Mapping[int, str] | None = None) -> dict[int, tuple[str, str]]:
    """Each shot's TXY for ``source``: shot → (file, origin). ``matlab``: MATLAB's TXY by shot;
    ``held``: the origin of shots the caller holds (kept while that TXY is there, ``choose``)."""
    from helab.utils.txy_sources import MATLAB, choose, helab_origin
    chosen: dict[int, tuple[str, str]] = {}
    for shot in sorted(set(matlab) | set(helab)):
        kind = choose(source, shot in matlab, shot in helab, (held or {}).get(shot))
        if kind == MATLAB:
            chosen[shot] = (matlab[shot], "")
        elif kind is not None:
            chosen[shot] = (helab[shot].file, helab_origin(helab[shot].profile_hash))
    return chosen


@dataclass
class Found:
    """What a load, Live check or save finds for its entries (``find_list``, Q53.2), in the list's order:
    each HeLab entry's current TXY by shot (External's: empty, ``matlab`` has them), the shots converted on
    read (``on_read``: also in their entry's), and the entry they convert with (-1: none)."""
    entries: list[dict[str, Any]]
    by_entry: list[dict[int, HelabShot]]
    on_read: dict[int, HelabShot] = field(default_factory=dict)
    converting: int = -1
    own: int = -1  # How many of ``entries`` are the list's own; the rest its fallback (Q~2). -1: all.

    def texts(self) -> dict[int, HelabShot]:
        """Every shot's current HeLab TXY (a file), of the first HeLab entry that has one."""
        found: dict[int, HelabShot] = {}
        for index, by_shot in enumerate(self.by_entry):
            for shot, item in by_shot.items():
                if index != self.converting or shot not in self.on_read:
                    found.setdefault(shot, item)
        return found

    def options(self, index: int, txy: Mapping[str, Any]) -> dict[str, Any]:
        return entry_options(txy, self.entries[index])


def entry_options(txy: Mapping[str, Any], item: Mapping[str, Any]) -> dict[str, Any]:
    """A load's options for one HeLab entry: its profile's hash, tag and description in place of the load's."""
    return {**txy, "profile_hash": str(item.get("profile_hash") or ""), "profile_tag": str(item.get("tag") or ""),
            "profile": dict(item.get("profile") or {})}


ANY = "any"  # Q~2's last stage: any current HeLab TXY of the folder, the newest first (an entry ``{"any": True}``).


def tag_lookup(txy: Mapping[str, Any]) -> Callable[[str], dict[str, Any] | None]:
    """A tag → profile options lookup (``profile_hash``, ``profile_tag``, ``profile``) for applying a folder's row
    in the helper (``txy_sources.with_choices``; TP-1): what FolderCache already resolved (the mode's profile, the
    list's and fallback's entries), the profiles it knows by tag (``known``: the user's and the conversion
    profile), then the built-ins. So a row naming a user profile resolves to it, as FolderCache did."""
    from helab.io_ops.txy_cache import builtin_for_tag
    given: dict[str, dict[str, Any]] = {}

    def keep(tag: Any, profile_hash: Any, profile: Any) -> None:
        if isinstance(tag, str) and tag and profile_hash:
            given.setdefault(tag, {"profile_hash": str(profile_hash), "profile_tag": tag,
                                   "profile": dict(profile) if isinstance(profile, Mapping) else {"name": tag}})
    keep(txy.get("profile_tag"), txy.get("profile_hash"), txy.get("profile"))
    for field in ("entries", "fallback"):
        items = txy.get(field)
        for item in items if isinstance(items, list) else ():
            if isinstance(item, Mapping):
                keep(item.get("tag"), item.get("profile_hash"), item.get("profile"))
    known = txy.get("known")
    for tag, item in (known.items() if isinstance(known, Mapping) else ()):
        if isinstance(item, Mapping):
            keep(tag, item.get("profile_hash"), item.get("profile"))
    conversion = txy.get("conversion")
    if isinstance(conversion, Mapping):
        keep(conversion.get("profile_tag"), conversion.get("profile_hash"), conversion.get("profile"))
    return lambda tag: given.get(tag) or builtin_for_tag(tag)


def chain_of(txy: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """A load's entries and how many are the list's own (Q~2): a list of one entry, only it; a list of several,
    then its ``fallback`` (FolderCache's: the folder's list for a plot, then Settings'), External, and any
    HeLab TXY (``ANY``), each once."""
    from helab.utils.txy_sources import payload_entries
    own = payload_entries(txy)
    if len(own) < 2:
        return own, len(own)

    def key(item: Mapping[str, Any]) -> str:
        return "\0external" if item.get("external") else "\0any" if item.get(ANY) else str(item.get("tag") or "")
    chain = list(own)
    seen = {key(item) for item in chain}
    given = txy.get("fallback")
    for item in [*(given if isinstance(given, list) else ()), {"external": True}, {ANY: True}]:
        if not isinstance(item, Mapping):
            continue
        if not item.get("external") and not item.get(ANY):
            tag = str(item.get("tag") or "")
            if not tag:
                continue
            profile = item.get("profile")
            item = {"tag": tag, "profile_hash": str(item.get("profile_hash") or ""),
                    "profile": dict(profile) if isinstance(profile, Mapping) else {"name": tag}}
        if key(item) not in seen:
            seen.add(key(item))
            chain.append(dict(item))
    return chain, len(own)


def _find_any(path: str, txy: Mapping[str, Any], key: str, beside: Beside, raw: Mapping[int, os.DirEntry[str]],
              trusted: Mapping[int, tuple[int, int, str]] | None, only: set[int] | None) -> dict[int, HelabShot]:
    """Q~2's last stage: each shot's newest current HeLab TXY of any profile: in HeLab's folders by provenance
    (``find`` of no profile keeps the newest conversion), and beside the raw files of a profile the load knows
    by its tag (``known``: tag → hash and description; else a built-in), by date."""
    from helab.io_ops.txy_cache import builtin_for_tag
    found = find(path, {**txy, "profile_hash": "", "profile_tag": "", "profile": {}}, key, {}, raw, trusted, only)
    known = txy.get("known")
    for tag, by_shot in beside.items():
        given = known.get(tag) if isinstance(known, Mapping) else None
        profile: Mapping[str, Any] | None = given if isinstance(given, Mapping) else builtin_for_tag(tag)
        if not profile or not profile.get("profile_hash"):
            continue
        options = {**txy, "profile_hash": str(profile["profile_hash"]), "profile_tag": tag,
                   "profile": dict(profile.get("profile") or {"name": tag})}
        for shot, item in find(path, options, key, by_shot, raw, trusted, only, look_in_folders=False).items():
            if shot not in found or found[shot].converted_at < item.converted_at:
                found[shot] = item
    return found


def find_list(path: str, txy: Mapping[str, Any], key: str, beside: Beside, raw: Mapping[int, os.DirEntry[str]],
              matlab: Mapping[int, Any], trusted: Mapping[int, tuple[int, int, str]] | None = None,
              held: Mapping[int, str] | None = None,
              can_convert: Callable[[str], bool] | None = None) -> Found:
    """Each stage's current TXY (``find``), in the chain's order (``chain_of``: the list's own entries, then
    its fallback, Q~2): a stage looks only at shots no earlier stage has a file of (and those held from
    HeLab's, ``held``), so a check reads no record of a shot an earlier stage wins (MATLAB priority's
    ``could_take``, generalised). Then, when ``can_convert`` (profile hash → whether this read may convert with
    it; None: no conversion on read), the raw files to convert on read (Q~1, Q~2.3): only shots no stage of the
    chain has a file of, with the first HeLab entry of the list's own that can convert; External blocks unless
    it is in no stage, or ``CONVERT_OVER_MATLAB`` and the own list puts it after that entry; a shot held from
    HeLab's stays a candidate (SQ-1)."""
    from helab.utils import txy_sources
    entries, own = chain_of(txy)
    by_entry: list[dict[int, HelabShot]] = []
    covered: set[int] = set()
    looked: list[set[int] | None] = []
    for item in entries:
        only = None if not by_entry else (set(raw) - covered) | set(held or {})
        looked.append(only)
        if item.get("external"):
            by_entry.append({})
            covered |= set(matlab)
            continue
        if item.get(ANY):
            found = _find_any(path, txy, key, beside, raw, trusted, only)
        else:
            found = find(path, entry_options(txy, item), key, beside.get(str(item.get("tag") or ""), {}), raw,
                         trusted, only)
        by_entry.append(found)
        covered |= set(found)
    result = Found(entries, by_entry, own=own)
    if can_convert is None:
        return result
    external = next((index for index, item in enumerate(entries) if item.get("external")), None)
    for index, item in enumerate(entries[:own]):
        if not item.get("external") and item.get("profile_hash") and can_convert(str(item["profile_hash"])):
            texts = result.texts()
            over_matlab = external is None or (txy_sources.CONVERT_OVER_MATLAB
                                               and (external >= own or external > index))
            converted = on_read(raw, texts, looked[index], entry_options(txy, item), matlab, held, over_matlab)
            result.on_read = converted
            result.converting = index
            by_entry[index] = {**converted, **by_entry[index]}
            break
    return result


def compose_list(found: Found, matlab: Mapping[int, str], held: Mapping[int, str] | None = None,
                 reclaim: bool = True) -> tuple[dict[int, tuple[str, str]], dict[int, HelabShot], set[int]]:
    """Each shot's TXY for a list (Q53.2): the first stage of its chain with a TXY for it, shot → (file,
    origin), the HeLab shot taken where it is HeLab's, and the shots taken from the fallback (beyond the list's
    own entries, Q~2). ``held``: the origin of shots the caller holds, kept while that stage is in the chain and
    its TXY is there (``""`` External's; ``helab:<hash>`` the first HeLab stage with that profile's, or the
    list's one HeLab entry): the four modes' ``choose(held=…)`` exactly. ``reclaim``: a shot held from a fallback
    stage goes to an entry of the list's own that has it now (loads, Live: read again); off (Live's save), every
    held shot keeps its stage while that TXY is there."""
    from helab.utils.txy_sources import helab_origin, is_helab
    entries, by_entry = found.entries, found.by_entry
    own = found.own if found.own >= 0 else len(entries)
    external = next((index for index, item in enumerate(entries) if item.get("external")), None)
    helab = [index for index, item in enumerate(entries) if not item.get("external")]
    own_helab = [index for index in helab if index < own]
    chosen: dict[int, tuple[str, str]] = {}
    shots: dict[int, HelabShot] = {}
    fallback: set[int] = set()
    every = set(matlab) if external is not None else set()
    for by_shot in by_entry:
        every |= set(by_shot)

    def has(index: int, shot: int) -> bool:
        return shot in matlab if index == external else shot in by_entry[index]
    for shot in sorted(every):
        pick: int | None = None
        origin = (held or {}).get(shot)
        if origin == "" and external is not None and shot in matlab:
            pick = external
        elif origin is not None and is_helab(origin):
            wanted = origin[len("helab:"):]
            pick = next((index for index in helab if shot in by_entry[index]
                         and by_entry[index][shot].profile_hash == wanted), None)
            if pick is None and len(own_helab) == 1 and has(own_helab[0], shot):
                pick = own_helab[0]
        if reclaim and pick is not None and pick >= own and any(has(index, shot) for index in range(own)):
            pick = None  # (Held from a fallback stage while an entry of the list's own has it now: the list's.)
        if pick is None:
            pick = next((index for index in range(len(entries)) if has(index, shot)), None)
        if pick is None:
            continue
        if pick >= own:
            fallback.add(shot)
        if pick == external:
            chosen[shot] = (matlab[shot], "")
        else:
            taken = by_entry[pick][shot]
            chosen[shot] = (taken.file, helab_origin(taken.profile_hash))
            shots[shot] = taken
    return chosen, shots, fallback


def wanted_key(txy: Mapping[str, Any]) -> list[Any]:
    """What HeLab TXY a load asks for, as a dataset's record and Live's state keep it: a mode's profile
    ``[hash, tag]``; a list's ``[[tag, hash], …]`` of its HeLab entries in order (Q53.2)."""
    from helab.utils import txy_sources
    if txy_sources.is_list(str(txy.get("source") or "")):
        wanted: list[Any] = [[str(item.get("tag") or ""), str(item.get("profile_hash") or "")]
                             for item in txy_sources.payload_entries(txy) if not item.get("external")]
    else:
        wanted = [str(txy.get("profile_hash") or ""), str(txy.get("profile_tag") or "")]
    return wanted + _fallback_key(txy)


def _fallback_key(txy: Mapping[str, Any]) -> list[Any]:
    """A load's fallback lists' HeLab entries (Q~2), when it sends any: ``[["fallback", [tag, hash], …]]``."""
    entries, own = chain_of(txy)
    given = [[str(item.get("tag") or ""), str(item.get("profile_hash") or "")] for item in entries[own:]
             if not item.get("external") and not item.get(ANY)]
    return [["fallback", *given]] if given else []


def saved_wanted(saved: Mapping[str, Any]) -> list[Any]:
    """``wanted_key`` of a dataset's record or Live's state (a list's ``entries``, else its profile)."""
    entries = saved.get("entries")
    if isinstance(entries, list):
        wanted: list[Any] = [[str(item[0]), str(item[1])] for item in entries
                             if isinstance(item, (list, tuple)) and len(item) == 2]
    else:
        wanted = [str(saved.get("profile_hash", "") or ""), str(saved.get("profile_tag", "") or "")]
    fallback = saved.get("fallback_entries")
    if isinstance(fallback, list) and fallback:
        wanted.append(["fallback", *([str(item[0]), str(item[1])] for item in fallback
                                     if isinstance(item, (list, tuple)) and len(item) == 2)])
    return wanted


def record(source: str, origins: Mapping[int, str], helab: Mapping[int, HelabShot],
           known: Mapping[str, Any] | None, options: Mapping[str, Any], state: list[list[Any]],
           on_read: Any = (), fallback: Any = (), shots: Any = None) -> dict[str, Any]:
    """A dataset's ``txy`` metadata: its source, its shots' origins (HeLab's only), the profiles
    they were made with (``known``: those the caller had), the profile asked for and the folders'
    state (for the next quick check); with stage 3, the HeLab shots made from their raw files when read
    (``on_read``, only when some were: S3~6 names them)."""
    profiles = {str(key): dict(value) for key, value in (known or {}).items() if isinstance(value, Mapping)}
    for shot in helab.values():
        if shot.profile:
            # Profiles of one output share a hash (matlab-2019 and the plates today): every name is kept.
            entry = profiles.setdefault(shot.profile_hash, dict(shot.profile))
            text = f"{shot.profile.get('name', '?')} v{shot.profile.get('version', '?')}"
            names = [str(name) for name in entry.get("names") or [f"{entry.get('name', '?')} v{entry.get('version', '?')}"]]
            entry["names"] = sorted({*names, text})
    used = {origin.split(":", 1)[1] for origin in origins.values()}
    from helab.utils.txy_sources import is_list
    listed = is_list(source)  # (A list, Q53.2: its entries say what it asked for; the one-profile fields are "".)
    return {"source": source, "origins": {str(shot): origin for shot, origin in sorted(origins.items())},
            "profiles": {key: value for key, value in profiles.items() if key in used},
            "profile_hash": "" if listed else str(options.get("profile_hash") or ""),
            "profile_tag": "" if listed else str(options.get("profile_tag") or ""), "folders": state,
            **({"entries": wanted_key({**options, "source": source, "fallback": []})} if listed else {}),
            # Q~2: the fallback lists asked for, and the shots taken from beyond the list's own entries.
            **({"fallback_entries": _fallback_key(options)[0][1:]} if _fallback_key(options) else {}),
            **({"fallback": sorted(int(shot) for shot in fallback if shots is None or int(shot) in shots)}
               if fallback else {}),
            # The root key HeLab's folders were found by (FolderCache sends it back when it knows no root).
            "key": str(options.get("key") or ""),
            **({"on_read": sorted(int(shot) for shot in on_read if int(shot) in origins)} if on_read else {})}


def matlab_signature(fingerprint: Any, origins: Mapping[int, str]) -> str:
    """The folder's signature as a scan of it computes it (its settled MATLAB TXY), from a dataset's
    fingerprint: the tab compares the two, so HeLab's TXY in it never make the folder look changed."""
    import hashlib
    import json
    entries = [list(entry) for entry in fingerprint if int(entry[0]) not in origins]
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def origins_from(value: Any) -> dict[int, str]:
    """Origins from a payload's or a dataset's ``{shot: origin}`` (keys may be text, as JSON keeps them)."""
    found: dict[int, str] = {}
    if isinstance(value, Mapping):
        for shot, origin in value.items():
            try:
                found[int(shot)] = str(origin)
            except (TypeError, ValueError):
                continue
    return found


def store_key(store: Any, path: str) -> str:
    """The folder's ``root://`` key as ``convert`` finds it ("" without a store or a data root)."""
    if store is None:
        return ""
    try:
        key = str(store._path_key(path))
    except Exception:  # No data root, an unresolved mount: convert falls back to the path too.
        return ""
    return key if key.startswith("root://") else ""


def default_record(source: str = "") -> dict[str, Any]:
    """The ``txy`` of data made before HeLab's TXY were looked for (MATLAB's alone): its source "" (none
    named), which every source but HeLab only reads alike (``loading._helab_unchanged``)."""
    return {"source": source, "origins": {}, "profiles": {}, "profile_hash": "", "folders": []}


# HeLab's TXY under the cache and temp folders (Settings → Cache, Q27.5): outside the disk budget, and
# removed only when the user asks (Q12.3): ``converted_usage`` measures them, ``clear_converted`` removes
# them, each base through its index.

# HeLab's own files in a folder there: the TXY of the tagged names, the untagged ones before Q18.4, and the
# per-shot records and ``folder.json`` of the builds before the index (none read any more, but HeLab's:
# measured and cleared with the rest), and their leftover temporaries (``io_ops.convert.own_partial``'s).
_OWN_FILE = re.compile(r"^(?:d_txy_helab_(?:[a-z][a-z0-9]{1,32}_)?(?:0|[1-9][0-9]*)\.(?:txt|txy|json)"
                       r"|\.d_txy_helab_(?:[a-z][a-z0-9]{1,32}_)?(?:0|[1-9][0-9]*)\.(?:txt|txy|json)\.[0-9a-f]{16}"
                       r"\.partial|folder\.json|\.folder\.json\.[0-9a-f]{16}\.partial)$", re.ASCII)
_TXY_SUFFIXES = (".txt", ".txy")
_FOLDER_RECORD = "folder.json"


def converted_root(cache_directory: str) -> str:
    """``<cache folder>/converted-txy`` for the store at ``cache_directory`` (convert's base)."""
    from helab.io_ops.convert import FOLDER_NAME
    return os.path.join(os.path.dirname(os.path.abspath(cache_directory)), FOLDER_NAME)


def converted_roots(cache_directory: str, temps: str) -> dict[str, str]:
    """Each base's ``converted-txy``: ``cache`` (the store's), and ``temp`` (HeLab's temp folder) if given."""
    from helab.io_ops.convert import FOLDER_NAME
    roots = {"cache": converted_root(cache_directory)}
    if temps and os.path.normcase(os.path.abspath(os.path.join(temps, FOLDER_NAME))) != os.path.normcase(roots["cache"]):
        roots["temp"] = os.path.abspath(os.path.join(temps, FOLDER_NAME))
    return roots


def _index_files(root: str) -> tuple[list[os.DirEntry[str]], list[os.DirEntry[str]]]:
    """The index with SQLite's own files beside it (``-wal``, ``-shm``, an old ``-journal``: measured as
    the index's bytes, never TXY, never removed by Clear), and indexes set aside
    (``provenance.SET_ASIDE_PATTERN``), regular files: (this HeLab's or damaged ones, a newer HeLab's).
    A newer HeLab's index, live or set aside, is never ours to clear (nor counted as ours)."""
    from helab.convert.provenance import INDEX_NAME, SCHEMA, SET_ASIDE_PATTERN, index_schema
    live_newer = (index_schema(root) or 0) > SCHEMA
    live = {INDEX_NAME + suffix for suffix in ("", "-wal", "-shm", "-journal")}
    ours: list[os.DirEntry[str]] = []
    newer: list[os.DirEntry[str]] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if entry.name in live:
                    (newer if live_newer else ours).append(entry)
                elif SET_ASIDE_PATTERN.fullmatch(entry.name):
                    (newer if entry.name.startswith("index-newer-") else ours).append(entry)
    except OSError:
        pass
    return ours, newer


def _young_partial(entry: os.DirEntry[str], now: float) -> bool:
    """A temporary file (``….partial``) modified within ``convert.PARTIAL_MAX_AGE`` (1 h): a conversion may
    be writing it now, so Clear leaves it, as housekeeping does (A~1; a Clear that removed it broke that
    write, which stopped Live's auto-convert)."""
    from helab.io_ops.convert import PARTIAL_MAX_AGE
    if not entry.name.endswith(".partial"):
        return False
    try:
        return now - entry.stat(follow_symlinks=False).st_mtime < PARTIAL_MAX_AGE
    except OSError:
        return True  # (Gone or unreadable now: not ours to remove.)


def _cleared(entries: list[os.DirEntry[str]], now: float) -> list[os.DirEntry[str]]:
    """Of a folder's own files (``_OWN_FILE``), those Clear removes: all but ``folder.json``, an old
    record whose TXY isn't here (a beside TXY's: its provenance) and a temporary file under an hour old
    (``_young_partial``). (``folder.json`` goes too when the folder is left with it alone.)"""
    here = {entry.name for entry in entries}
    return [entry for entry in entries if entry.name != _FOLDER_RECORD and not _young_partial(entry, now) and not (
        entry.name.endswith(".json") and not {entry.name[:-len(".json")] + suffix for suffix in _TXY_SUFFIXES} & here)]


def _size(entry: os.DirEntry[str]) -> int:
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return 0


def converted_usage(root: str) -> ConvertedUsageField:
    """HeLab's TXY under ``root`` (a base's ``converted-txy``): their count and bytes (the index and old
    builds' records included), the folders holding them, when one was last used (from the index; None:
    never, or unknown), ``newer``: the bytes of a newer HeLab's index there, which Clear leaves, and
    ``clearable``/``clearable_bytes``: the files Clear would remove (``clear_converted``'s rules: never
    the index itself, nor old records of beside TXY).
    Each file is measured by its ``stat`` (a row's size may name a file a killed write never renamed in)."""
    import sqlite3
    from helab.convert.provenance import open_index
    from helab.convert.provenance import SET_ASIDE_PATTERN
    usage: ConvertedUsageField = {"files": 0, "bytes": 0, "folders": 0, "last_used": None, "newer": 0,
                                  "clearable": 0, "clearable_bytes": 0}
    last_used: dict[str, float] = {}
    now = time.time()
    index = open_index(root, write=False)
    if index is not None:
        try:
            last_used = {row[0]: row[4] for row in index.folders()}
        except sqlite3.Error:
            last_used = {}
        finally:
            index.close()
    try:
        folders = [entry for entry in os.scandir(root) if entry.is_dir(follow_symlinks=False)]
    except (FileNotFoundError, NotADirectoryError):
        return usage
    ours, newer = _index_files(root)
    usage["bytes"] += sum(_size(entry) for entry in ours)
    usage["newer"] = sum(_size(entry) for entry in newer)
    newest: float | None = None
    for entry in ours:
        if SET_ASIDE_PATTERN.fullmatch(entry.name):  # (A damaged index set aside: Clear removes it.)
            usage["clearable"] += 1
            usage["clearable_bytes"] += _size(entry)
    for folder in folders:
        try:
            with os.scandir(folder.path) as listing:
                names = {entry.name: entry for entry in listing}
            own = [entry for entry in names.values()
                   if entry.is_file(follow_symlinks=False) and _OWN_FILE.fullmatch(entry.name)]
            sizes = {entry.name: entry.stat(follow_symlinks=False).st_size for entry in own}
        except OSError:
            continue
        cleared = _cleared(own, now)
        if set(names) - {entry.name for entry in cleared} == {_FOLDER_RECORD}:
            cleared.append(names[_FOLDER_RECORD])  # (Left alone in its folder, it goes with it.)
        usage["bytes"] += sum(sizes.values())
        usage["files"] += sum(entry.name.endswith(_TXY_SUFFIXES) for entry in own)
        usage["clearable"] += len(cleared)
        usage["clearable_bytes"] += sum(sizes.get(entry.name, 0) for entry in cleared)
        if own:
            usage["folders"] += 1
            used = last_used.get(folder.name)
            if used is not None and (newest is None or used > newest):
                newest = used
    usage["last_used"] = newest
    return usage


def converted_summary(roots: Mapping[str, str]) -> ConvertedSummaryField:
    """``converted_usage`` of each base (``bases``) and their totals: what Settings → Cache shows."""
    bases = {name: converted_usage(root) for name, root in roots.items()}
    used = [base["last_used"] for base in bases.values() if base["last_used"] is not None]
    return {"files": sum(base["files"] for base in bases.values()),
            "bytes": sum(base["bytes"] for base in bases.values()),
            "folders": sum(base["folders"] for base in bases.values()),
            "last_used": max(used) if used else None,
            "newer": sum(base["newer"] for base in bases.values()),
            "clearable": sum(base["clearable"] for base in bases.values()),
            "clearable_bytes": sum(base["clearable_bytes"] for base in bases.values()), "bases": bases}


def converted_files(folder: str) -> dict[str, tuple[int, int]]:
    """The files a Clear would remove from one of HeLab's folders (``_cleared``'s rules), by name: (size, mtime_ns)."""
    with os.scandir(folder) as entries:
        own = [entry for entry in entries if entry.is_file(follow_symlinks=False) and _OWN_FILE.fullmatch(entry.name)]
    infos = {entry.name: entry.stat(follow_symlinks=False) for entry in _cleared(own, time.time())}
    return {name: (info.st_size, info.st_mtime_ns) for name, info in infos.items()}


def converted_source(root: str, name: str) -> tuple[str, str, dict[tuple[str, int], Provenance]]:
    """Which source folder HeLab's folder ``name`` in the base ``root`` stands for, from the base's index: its key
    (``root://…`` or ``path:…``; "" when the index doesn't say), its path as last converted, and its shots' records."""
    import sqlite3
    from helab.convert.provenance import open_index
    index = open_index(root, write=False)
    if index is None:
        return "", "", {}
    try:
        for folder, key, source, _, _ in index.folders():
            if folder == name:
                return key, source, index.shots(name)
    except sqlite3.Error:
        pass
    finally:
        index.close()
    return "", "", {}


def move_converted(before: str, after: str, key: str, source: str,
                   raw_times: Mapping[tuple[int, int], int]) -> bool:
    """Make one of HeLab's folders of converted TXY the folder of another source folder (``after``; its ``key`` and
    ``source`` path), whose raw files are the same ones ((shot, time then) → time now): renamed with its records in the index, both or
    neither. False: left as it was (``after`` is there already, or the index or folder can't be written)."""
    import contextlib
    import sqlite3
    from helab.convert.provenance import IndexUnavailable, SCHEMA, index_schema, open_index
    from helab.io_ops.convert import journal_for
    root = os.path.dirname(before)
    if os.path.lexists(after) or os.path.dirname(after) != root or index_schema(root) != SCHEMA:
        return False
    try:
        index = open_index(root, write=True, journal=journal_for(os.path.dirname(root)))
    except IndexUnavailable:
        return False
    with contextlib.closing(index):
        try:
            return index.move_folder(os.path.basename(before), os.path.basename(after), key, source, raw_times,
                                     lambda: os.rename(before, after), lambda: os.rename(after, before))
        except (OSError, sqlite3.Error, IndexUnavailable):
            return False


def old_shot(name: str) -> int:
    """The shot of a TXY name of the builds before tags (``d_txy_helab_<N>.txt``), or -1."""
    found = re.search(r"_([0-9]+)\.(?:txt|txy)$", name)
    return int(found.group(1)) if found else -1


def clear_converted(root: str, only: Sequence[str] | None = None) -> dict[str, int]:
    """Remove HeLab's TXY under ``root`` (the user asked, Settings → Cache; ``only``: of these of its folders, those whose
    raw files were found or that the user named: ``io_ops.clearing``): each folder's TXY with their
    rows in the index (only rows naming the very file removed), old builds' records and their leftover
    temporaries once over an hour old (a younger one may be a conversion's write in progress), damaged
    indexes set aside, never a file of another name or a link. Rows of TXY written beside the raw files stay (the only account of how they were made), and so does the index; an old
    record whose TXY isn't here (beside) stays too, and a folder left with its ``folder.json`` alone
    goes. A newer HeLab's index (``user_version`` above ``SCHEMA``, or set aside as ``index-newer-…``) is
    left as it is, its rows too: not ours to clear.

    First of all it sets the index's Clear fence (``TxyIndex.set_fence``, A19.2), so a conversion
    already running writes no TXY after it: one it renamed before is found and removed here. Without
    an index of this schema to fence (none yet: a conversion making the base's first one may still
    write; damaged, busy, or a newer HeLab's) it removes as before, unfenced; no index is made for it."""
    removed = {"files": 0, "bytes": 0}
    if not os.path.isdir(root):
        return removed
    _clear_folders(root, only, removed)
    from helab.convert.provenance import SET_ASIDE_PATTERN
    for entry in _index_files(root)[0]:
        if SET_ASIDE_PATTERN.fullmatch(entry.name):  # (Damaged ones; never the live index.)
            size = _size(entry)
            try:
                os.unlink(entry.path)
            except OSError:
                continue
            removed["bytes"] += size
    return removed


def clear_converted_folder(folder: str) -> dict[str, int]:
    """Remove HeLab's TXY in one of its folders for a source folder (``folder``: ``<base>/converted-txy/<name>``, from
    ``folders``; the user asked, Folder info's Clear this folder's converted TXY…), by ``clear_converted``'s rules for
    one folder: fenced first, the rows of the very files removed forgotten, beside TXY's rows and the index kept, and
    nothing else in the base (other folders, damaged indexes set aside). The fence is the index's one token, so a
    conversion of another folder into the same base running now waits too, and converts at its next check."""
    removed = {"files": 0, "bytes": 0}
    if os.path.isdir(folder) and not os.path.islink(folder):
        _clear_folders(os.path.dirname(folder), [folder], removed)
    return removed


def _clear_folders(root: str, only: Sequence[str] | None, removed: dict[str, int]) -> None:
    """``clear_converted``'s removal of HeLab's folders in the base ``root`` (``only`` these, or every one, listed
    after the fence so a folder a conversion made before it is found), adding to ``removed``: the index fenced first
    when it is of this schema, each folder's own files by ``_cleared``'s rules, their rows forgotten, a folder left
    with its ``folder.json`` alone removed, the index vacuumed when rows went."""
    import contextlib
    import sqlite3
    from helab.convert.provenance import IndexUnavailable, SCHEMA, TXY_PATTERN, TxyIndex, index_schema, open_index
    now = time.time()
    index: TxyIndex | None = None
    forgot = False
    if index_schema(root) == SCHEMA:
        from helab.io_ops.convert import journal_for
        with contextlib.suppress(IndexUnavailable):
            index = open_index(root, write=True, journal=journal_for(os.path.dirname(root)))
            index.set_fence(now)
    if only is not None:
        folders = list(only)
    else:
        try:
            folders = [entry.path for entry in os.scandir(root) if entry.is_dir(follow_symlinks=False)]
        except (FileNotFoundError, NotADirectoryError):
            folders = []
    try:
        for folder in folders:
            try:
                entries = [entry for entry in os.scandir(folder) if entry.is_file(follow_symlinks=False)
                           and _OWN_FILE.fullmatch(entry.name)]
            except OSError:
                continue
            gone: list[tuple[str, int, int]] = []
            for entry in _cleared(entries, now):
                name = entry.name
                try:
                    info = entry.stat(follow_symlinks=False)
                    os.unlink(entry.path)
                except OSError:
                    continue
                removed["files"] += int(name.endswith(_TXY_SUFFIXES))
                removed["bytes"] += info.st_size
                if TXY_PATTERN.fullmatch(name):
                    gone.append((name, info.st_size, info.st_mtime_ns))
            if index is not None and gone:
                with contextlib.suppress(IndexUnavailable):
                    index.forget_removed(os.path.basename(folder), gone)
                    forgot = True
            try:
                left = os.listdir(folder)
                if left == [_FOLDER_RECORD]:
                    record = os.path.join(folder, _FOLDER_RECORD)
                    size = os.lstat(record).st_size
                    os.unlink(record)
                    removed["bytes"] += size
                if not os.listdir(folder):
                    os.rmdir(folder)
            except OSError:
                pass
        if index is not None and forgot:
            # Rows removed: give their space back (the file never shrinks by itself; Clear is rare).
            with contextlib.suppress(sqlite3.Error):
                index.vacuum()
    finally:
        if index is not None:
            index.close()


def folder_print(fingerprint: Any, origins: Mapping[int, str],
                 matlab_stats: Mapping[int, tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """The folder's MATLAB TXY as a dataset of it stands for them, for its summary and signature (Live,
    Live's saves): the data's own MATLAB shots as held or read, plus the settled MATLAB TXY of shots it
    holds from HeLab's (a scan counts those). MATLAB TXY of shots not in the data (waiting, young) are
    left out, as a load leaves out young files; a dataset of MATLAB's TXY alone keeps the signature of
    its fingerprint, as before HeLab's TXY were read."""
    from helab.io_ops.fingerprints import _settled
    own = [(int(entry[0]), int(entry[1]), int(entry[2])) for entry in fingerprint if int(entry[0]) not in origins]
    shadowed = _settled([matlab_stats[shot] for shot in sorted(origins) if shot in matlab_stats])
    return sorted(own + shadowed)

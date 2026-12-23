"""Every removal of cached data the user asks for (``cache_clear``): the Clears of Settings › Cache and Data roots, of one
folder, of HeLab's converted TXY and of an older HeLab's cache, and Make room and a lowered disk budget.

HeLab's cached raw pulses and TXY data may be the only copy left once their run folder has been moved, archived or
deleted. So each looks in the folders first (``looking.Looker``). If all of it is there, unchanged, it goes. If any isn't,
a Clear removes nothing and sends ``clear_question`` with those runs; the app shows the list and asks again with the answer
(``answered``; ``delete``: the tokens of the runs the user ticked; ``keep``: the runs they didn't). That second pass takes a
ticked run if its token still names exactly what the user was shown, leaves alone one that wasn't ticked, and looks again at
the rest: whatever has gone missing since is kept too, saying so. A run goes as a whole or not at all, in batches removed
within seconds of the look at them. Make room and a lowered budget go by an exact plan instead: they look in the folders of
the plan until it names no folder not looked at, and remove what the question named or nothing (then the new plan is asked
about, with its runs).

It reads source folders, so it runs in the background lane and is refused by Work Offline."""
from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import asdict
import hashlib
import json
import os
import time
from typing import Any, Literal, TYPE_CHECKING

from helab.io_ops import helab_txy, stores
from helab.io_ops.admin import cache_admin, refuse_unverified
from helab.io_ops.events import AdminResultFields, HelperEvent, UnfoundRun
from helab.io_ops.infra import Emit, Pause, emit
from helab.io_ops.looking import FRESH, INTERRUPTED, Looker, dataset_files, run_of, shown_path, totals
from helab.io_ops.stores import (_deadline, _raw_removed_event, _removed_event, _store_fields, _txy_removed_event,
                                 _usage)

if TYPE_CHECKING:
    from helab.utils.cache_store import CacheStore, Held, Look, Removal, RoomPlan, Scope

# The Clears of the store's cached data: ``clear`` (kinds), one kind's, a data root's, and one folder's.
DATA_CLEARS = ("clear", "clear_raw", "clear_txy", "clear_root", "clear_folder")
# (``look`` removes nothing: it only lists the runs whose files aren't found, "Find moved runs…".)
CLEARS = (*DATA_CLEARS, "look", "clear_converted_txy", "clear_legacy", "trim", "adopt")
# The runs one question lists; any more are kept, and counted.
MAX_RUNS = 1000
TRIES = 5  # How often what an exact plan or an older cache names is looked at again, when that took too long.
NO_RECORD = "HeLab has no record of the folder it came from"
NO_RAW_RECORD = "HeLab has no record of which raw files it was made from"


def cache_clear(cache_options: dict[str, Any], action: str, send: Emit = emit, **params: Any) -> None:
    """One removal (``CLEARS``; the module docstring): ``removed`` events and an ``admin_result`` as ``cache_admin``'s
    actions send, or ``clear_question`` when something may be the only copy and the user hasn't answered yet."""
    if action not in CLEARS:
        raise ValueError(f"Unknown Clear: {action}")
    if action in ("trim", "adopt"):
        _with_plan(cache_options, action, send, params)
        return
    paths = [str(path) for path in params.get("paths") or ([params["path"]] if params.get("path") else ())]
    with stores._cache_store(cache_options["directory"], paths if action == "clear_folder" else None, local_lane=True,
                             verified_volumes=params.get("verified_volumes")) as store:
        looker = Looker(store, send, temps=str(params.get("temps") or ""))
        result: AdminResultFields | None
        if action == "clear_converted_txy":
            result = _clear_converted(store, looker, params, send)
        elif action == "clear_legacy":
            result = _clear_legacy(store, looker, params, send)
        else:
            result = _clear_data(store, looker, action, paths, params, send)
        if result is not None:
            send({"kind": "admin_result", "action": action, **result, **_store_fields(store),
                  "next_deadline": _deadline(store), **_usage(store)})


def _asks(runs: list[UnfoundRun], params: dict[str, Any], send: Emit, *, folders: int, size: int,
          whole: bool = False) -> bool:
    """Whether the user has to be asked first: ``clear_question`` with the ``runs`` whose files weren't found, and how
    much else goes (``folders``, ``bytes``). ``whole``: all of it or none can be removed, so it is asked again while it
    holds a run the answer didn't name."""
    if not runs or params.get("answered") and not (
            whole and {run["token"] for run in runs}.difference(map(str, params.get("delete") or ()))):
        return False
    runs.sort(key=lambda run: (-int(run["bytes"]), str(run["path"])))
    listed = runs if whole else runs[:MAX_RUNS]
    send({"kind": "clear_question", "runs": listed, "more": {run["key"]: run["why"] for run in runs[len(listed):]},
          "folders": folders, "bytes": size, "whole": whole})
    return True


def _kept(whys: Iterable[str]) -> AdminResultFields:
    gone, away = totals(whys)
    return {"kept_gone": gone, "kept_away": away}


# The store's cached data

def _clear_data(store: CacheStore, looker: Looker, action: str, paths: list[str], params: dict[str, Any],
                send: Emit) -> AdminResultFields | None:
    from helab.utils.cache_store import KINDS, PURGE_KINDS, Scope
    kinds: tuple[str, ...] = {"clear_raw": ("raw",), "clear_txy": ("txy",), "clear_root": (*KINDS, "raw", "txy"),
                              "clear_folder": PURGE_KINDS}.get(action) or tuple(
                                  params.get("kinds") or (*KINDS, "raw", "txy"))
    if action == "clear_root":
        scope = Scope(root=str(params["uuid"]))
    elif params.get("following"):
        scope = Scope(following=True)
    elif params.get("paths") is not None or action == "clear_folder":
        refuse_unverified(store, paths)
        scope = Scope(keys=tuple(dict.fromkeys(store._path_key(path) for path in paths)))
    else:
        scope = Scope()
    # A folder's Don't cache asked for this: nothing goes once the user chose otherwise.
    chosen_at = float(params["chosen_at"]) if params.get("chosen_at") is not None else None
    if not store.still_chosen(scope.keys or (), chosen_at):
        return {"raw": 0, "txy": 0, "datasets": 0, "bytes": 0, **_kept(())}
    folders = store.cached_folders(kinds, scope)
    if not params.get("answered"):
        runs: list[UnfoundRun] = []
        for key in folders:
            Pause.checkpoint(send)
            looker.look(key)
            held = store.held(key, kinds)
            if held is not None and held.split(looker.there[key])[1] is not None:
                runs.append(run_of(store, looker, held))
        listed = {run["key"] for run in runs}
        if action == "look":
            runs.sort(key=lambda run: str(run["path"]))
            send({"kind": "clear_question", "runs": runs, "more": {}, "folders": 0, "bytes": 0, "whole": False,
                  "look": True})
            return None
        if _asks(runs, params, send, folders=len(folders) - len(listed),
                 size=sum(size for key, size in folders.items() if key not in listed)):
            return None
    keep = {str(key): str(why) for key, why in dict(params.get("keep") or {}).items()}
    ticked = {str(token) for token in params.get("delete") or ()}
    batches = Batches(store, looker, send, chosen_at=chosen_at, ticked=ticked)
    for key in folders:
        if key in keep:
            if keep[key] != "moved":  # (Pointed at this folder while the list was open.)
                batches.kept.append(keep[key])
            continue
        Pause.checkpoint(send)
        if (held := store.held(key, kinds)) is not None:
            batches.take(held)
    batches.flush()
    removal = store.end_clear(kinds, scope, chosen_at)
    if removal.kinds:
        send(_removed_event(removal))
    if scope.everything and removal.paths is None:
        # (Nothing of any folder is left, so what the app knows of any goes.)
        if "raw" in kinds:
            send(_raw_removed_event(None, batches.raw, 0))
        if "txy" in kinds:
            send(_txy_removed_event(None, [], 0))
    return {"raw": batches.raw, "txy": batches.txy, "datasets": batches.datasets, "bytes": batches.bytes,
            **_kept(batches.kept)}


class Batches:
    """What goes of a Clear or a purge, removed in batches so that no folder's look is old when it does. ``whole``: a
    folder with anything not found stays as it is, else what was found goes; ``ticked``: the tokens of the runs the user
    chose to delete all the same; ``unused_since``: a purge's cutoff.
    ``kept``: why each run stayed (``UnfoundRun.why``)."""

    def __init__(self, store: CacheStore, looker: Looker, send: Emit, *, whole: bool = True,
                 unused_since: float | None = None, chosen_at: float | None = None,
                 ticked: Collection[str] = ()) -> None:
        self.ticked = ticked
        self.chosen_at = chosen_at  # (``CacheStore.remove_held``'s.)
        self.store, self.looker, self.send, self.whole, self.unused_since = store, looker, send, whole, unused_since
        self.kept: list[str] = []
        self.raw = self.txy = self.datasets = self.bytes = 0
        self.removed: list[Removal] = []
        self._waiting: list[Held] = []
        self._since = time.monotonic()

    def take(self, held: Held) -> None:
        if not self._waiting:
            self._since = time.monotonic()
        self.looker.fresh(held.key)
        self._waiting.append(held)
        if time.monotonic() - self._since > FRESH / 4:
            self.flush()

    def flush(self) -> None:
        while waiting := self._waiting:
            for held in waiting:
                self.looker.fresh(held.key)  # (Looked at again after a pause.)
            # (Looking at the later ones may have taken long: an earlier one's look is old again, so it comes next.)
            self._waiting = [held for held in waiting if self.looker.stale(held.key)]
            if len(self._waiting) == len(waiting):
                self.kept += ["away"] * len(waiting)  # (Interrupted at every try.)
                self._waiting = []
                return
            self._remove([held for held in waiting if held not in self._waiting])

    def _remove(self, looked: list[Held]) -> None:
        going: list[tuple[Held, bool]] = []
        for held in looked:
            if self.looker.token(held) in self.ticked:  # (Exactly what the user was shown.)
                going.append((held, True))
                continue
            goes, stays = held.split(self.looker.there[held.key])
            if stays is not None:
                self.kept.append(run_of(self.store, self.looker, stays)["why"])
            if goes is not None and (stays is None or not self.whole):
                going.append((goes, False))
        if not going:
            return
        from helab.utils.cache_store import PURGE_KINDS
        removal = self.store.remove_held(going, self.unused_since, self.chosen_at, lambda key: not self.looker.stale(key))
        self.removed.append(removal)
        self.raw += removal.raw_rows
        self.txy += len(removal.txy_seen)
        self.datasets += removal.datasets
        self.bytes += removal.dataset_bytes + removal.raw_bytes + removal.txy_bytes
        for event in _cleared_events(removal):
            self.send(event)
        for held, _ in going:  # (A listing since the look didn't find its files, or it was just used.)
            left = self.store.held(held.key, PURGE_KINDS)
            if left is not None and {item.id for item in left.items}.intersection(item.id for item in held.items):
                self.kept.append("changed")


def _cleared_events(removal: Removal) -> list[HelperEvent]:
    """The ``removed`` events of one batch: its datasets', its raw layers' and its TXY layers'."""
    events: list[HelperEvent] = []
    if removal.kinds:
        events.append(_removed_event(removal))
    if removal.raw_rows:
        events.append(_raw_removed_event(removal.raw_paths, removal.raw_rows, removal.raw_bytes))
    if removal.txy_seen:
        events.append(_txy_removed_event(sorted({path for path, _ in removal.txy_seen}), removal.txy_seen,
                                         removal.txy_bytes))
    return events


# HeLab's converted TXY

def _clear_converted(store: CacheStore, looker: Looker, params: dict[str, Any],
                     send: Emit) -> AdminResultFields | None:
    """HeLab's TXY under the cache and temp folders, or one source folder's (``path``); never a TXY written beside the
    raw files. A folder of them is kept whole while any of its shots' raw files isn't there, as it was converted."""
    roots = helab_txy.converted_roots(store.root, str(params.get("temps") or ""))
    path = str(params.get("path") or "")
    only = converted_folders(store, path, store.root, str(params.get("temps") or "")) if path else None
    folders = [folder for root in roots.values() for folder in _converted_in(root, only)]
    if not params.get("answered"):
        runs: list[UnfoundRun] = []
        size = 0
        for folder in folders:
            Pause.checkpoint(send)
            held, run = _converted_run(store, looker, folder)
            size += held if run is None else 0
            runs += [run] if run is not None else []
        if _asks(runs, params, send, folders=len(folders) - len(runs), size=size):
            return None
    keep = {str(key): str(why) for key, why in dict(params.get("keep") or {}).items()}
    ticked = {str(token) for token in params.get("delete") or ()}
    kept: list[str] = []
    gone = 0
    for folder in folders:
        Pause.checkpoint(send)
        held, run = _converted_run(store, looker, folder)
        if run is not None and run["token"] not in ticked or _converted_key(folder) in keep and run is None:
            kept.append(run["why"] if run is not None else keep[_converted_key(folder)])
            continue
        gone += helab_txy.clear_converted_folder(folder)["bytes"]
    if only is None:
        for root in roots.values():
            gone += helab_txy.clear_converted(root, [])["bytes"]  # (What is left of an index, and older builds' records.)
    send({"kind": "removed", "kinds": ["converted_txy"], "paths": [path] if path else None, "datasets": 0,
          "bytes": gone})
    return {"bytes": gone, "converted_txy": helab_txy.converted_summary(roots), **_kept(kept)}


def _converted_key(folder: str) -> str:
    """A folder of converted TXY as a run's ``key``: its own (two may be one source folder's: the cache's and the
    temporary one)."""
    return f"converted:{folder}"


def _converted_in(root: str, only: list[str] | None) -> list[str]:
    try:
        with os.scandir(root) as entries:
            folders = sorted(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return []
    return folders if only is None else [folder for folder in folders if folder in only]


def _converted_run(store: CacheStore, looker: Looker, folder: str) -> tuple[int, UnfoundRun | None]:
    """The bytes of one of HeLab's folders of converted TXY, and it as a run of the question: None when every shot's raw
    file is there as it was converted (or it holds no TXY)."""
    from helab.convert.provenance import parse_txy_name
    root, name = os.path.split(folder)
    run: UnfoundRun = {
        "token": "", "key": _converted_key(folder), "path": name, "why": "away", "detail": NO_RECORD, "missing": 0,
        "changed": 0, "raw_shots": 0, "txy_shots": 0, "converted_shots": 0, "bytes": 0, "seen_at": None}
    key, source, records = helab_txy.converted_source(root, name)
    try:
        files = helab_txy.converted_files(folder)
    except OSError as exc:
        return 0, {**run, "path": source or name,
                   "detail": f"HeLab couldn't read its converted TXY ({exc.strerror or exc})"}
    texts = {file: parse_txy_name(file) for file in files if file.endswith((".txt", ".txy"))}
    size = sum(length for length, _ in files.values())
    if not texts:
        return size, None
    run.update({"token": hashlib.sha256(json.dumps([folder, sorted(files.items())]).encode()).hexdigest()[:32],
                "path": source or name, "converted_shots": len(texts), "bytes": size})
    if not key:
        return size, run
    if key.startswith("root://"):
        found = looker.fresh(key)
        run["path"] = shown_path(store, key)
    else:
        found = looker.look_path(source)
    run["detail"] = found.detail
    if found.state == "away":
        return size, run
    unknown = 0
    lost: list[str] = []
    for file, parsed in texts.items():
        shot = parsed[1] if parsed is not None else helab_txy.old_shot(file)
        record = records.get(parsed) if parsed is not None else None
        now = found.raw.get(shot)
        run["missing"] += now is None
        run["changed"] += now is not None and record is not None and now != (record.raw_size, record.raw_mtime_ns)
        unknown += now is not None and record is None
        if now is None or record is not None and now != (record.raw_size, record.raw_mtime_ns):
            lost.append(f"{file} {'missing' if now is None else 'changed'}")
    if not run["missing"] and not run["changed"]:
        return size, {**run, "detail": NO_RAW_RECORD} if unknown else None
    run["why"] = "gone" if found.state == "gone" else "missing" if run["missing"] else "changed"
    # (A tick isn't for more raw files gone than the list said.)
    run["token"] = _with_lost(run["token"], sorted(lost))
    return size, run


def _with_lost(token: str, lost: list[str]) -> str:
    return hashlib.sha256("\0".join((token, *lost)).encode()).hexdigest()[:32]


def converted_folders(store: Any, path: str, cache_directory: str, temps: str) -> list[str]:
    """HeLab's folders for ``path``'s converted TXY (``helab_txy.folders``: the cache folder by its key, the temp folder
    by key and by path); by path only without a data root. A drive not verified this session raises, as its read does."""
    from helab.io_ops.folder_info import folder_key
    from helab.utils.cache_paths import UnresolvedRemotePath
    from helab.utils.data_roots import VolumeUnverified
    try:
        key = folder_key(store, path)
    except VolumeUnverified:
        raise  # (A NoDataRoot too, but not RAM only: refused until the drive is verified.)
    except UnresolvedRemotePath:  # (NoDataRoot among them.)
        key = ""
    options = {"cache_base": os.path.dirname(os.path.abspath(cache_directory)), "temps": temps}
    return helab_txy.folders(path, options, key)


# An older HeLab's cache

def _clear_legacy(store: CacheStore, looker: Looker, params: dict[str, Any], send: Emit) -> AdminResultFields | None:
    """store-v3, whole (the app checked no other HeLab runs): its cached TXY data may be the only copy too."""
    for _ in range(TRIES):
        if _asks(_legacy_runs(store, looker, send), params, send, folders=0, size=0, whole=True):
            return None
        if not any(map(looker.stale, looker.there)):
            break  # (Else it took a while, or was paused: once more.)
    else:
        raise ValueError(f"{INTERRUPTED}; nothing was removed")
    gone = store.clear_legacy()
    send({"kind": "removed", "kinds": ["legacy"], "paths": None, "bytes": gone})
    return {"bytes": gone, "legacy": store.measure_legacy()}


def _legacy_runs(store: CacheStore, looker: Looker, send: Emit) -> list[UnfoundRun]:
    from helab.utils.legacy_store import LegacyStore, LegacyUnavailable, present
    if not present(store.legacy_root):
        return []  # (What a Clear cut short left: no longer a store.)
    unread: UnfoundRun = {
        "token": "store-v3", "key": "", "path": store.legacy_root, "why": "away", "detail": "", "missing": 0,
        "changed": 0, "raw_shots": 0, "txy_shots": 0, "converted_shots": 0, "bytes": 0, "seen_at": None}
    try:
        with LegacyStore(store.legacy_root) as legacy:
            columns = legacy.columns("datasets")
            if not {"path", "file", "bytes", "fingerprint", "info", "last_used"} <= set(columns):
                raise LegacyUnavailable("its records are damaged")
            times = "raw_times" if "raw_times" in columns else "path"  # (Older: no shot times.)
            rows = legacy.rows("datasets", ("path", "file", "bytes", "fingerprint", "info", times, "last_used"))
    except LegacyUnavailable as exc:
        unread["detail"] = f"HeLab can't read which runs it holds ({exc})"
        return [unread]
    runs: list[UnfoundRun] = []
    for key, file, size, fingerprint, info, raw_times, last_used in rows:
        Pause.checkpoint(send)
        found = looker.fresh(str(key))
        token = hashlib.sha256("\0".join((str(key), str(file), str(fingerprint))).encode()).hexdigest()[:32]
        try:
            row = {"fingerprint": json.loads(fingerprint), "info": json.loads(info),
                   "raw_times": json.loads(raw_times) if times == "raw_times" else []}
            missing, changed = dataset_files(row, found)
        except (TypeError, ValueError, KeyError):
            continue  # (A damaged record: HeLab can't read its data either.)
        if found.state != "away" and not missing and not changed:
            continue
        why: Literal["gone", "missing", "changed", "away"] = (
            found.state if found.state != "there" else "missing" if missing else "changed")
        token = _with_lost(token, ["away"] if why == "away" else [f"missing {missing}", f"changed {changed}"])
        runs.append({**unread, "token": token, "key": str(key), "path": shown_path(store, str(key)), "why": why,
                     "detail": found.detail, "missing": 0 if why == "away" else len(missing),
                     "changed": 0 if why == "away" else len(changed), "txy_shots": len(row["fingerprint"]),
                     "bytes": int(size), "seen_at": float(last_used)})
    return runs


# Make room and a lowered budget: an exact plan

def _with_plan(cache_options: dict[str, Any], action: str, send: Emit, params: dict[str, Any]) -> None:
    """``adopt`` with Make room, or ``trim``: look in the folders of what it would remove, plan again with what that
    found (what isn't there goes last, and is named), until every folder of the plan was looked at; then
    ``cache_admin``'s own action, which removes exactly what the question named or nothing."""
    from helab.utils.cache_store import SaveRejected
    budget = int(params.get("budget") or cache_options.get("budget") or 0)
    with stores._cache_store(cache_options["directory"], local_lane=True) as store:
        looker = Looker(store, send, temps=str(params.get("temps") or ""))

        def look(until: tuple[float, float] | None = None) -> Look:
            from helab.utils.cache_store import Look
            return Look(frozenset(looker.there), frozenset().union(*looker.there.values()), until)

        def plan() -> RoomPlan | None:
            if action == "trim":
                return store.trim_plan(budget, look())
            if not budget:
                return None  # (No budget: it is saved without removing anything.)
            try:
                return store.room_plan(str(params["pending_id"]), budget, look())
            except SaveRejected:
                return None  # (Answered or replaced meanwhile: ``adopt`` says so.)

        def covered() -> RoomPlan | None:
            while (current := plan()) is not None:
                if not (unseen := [key for key in _plan_folders(store, current) if key not in looker.there]):
                    break
                for key in unseen:
                    Pause.checkpoint(send)
                    looker.look(key)
            return current
        current = covered()
        for _ in range(TRIES):  # (It took a while, or was paused: what goes is looked at again first.)
            if not (old := [key for key in looker.there if looker.stale(key)]):
                break
            for key in old:
                looker.fresh(key)
            current = covered()
        else:
            raise ValueError(f"{INTERRUPTED}; nothing was removed")
        named_as = {"adopt": "room_paths", "trim": "plan"}[action]
        if current is not None and (action == "adopt" or params.get("plan") is not None):
            # (``trim`` without a plan never takes what wasn't found, nor anything of a folder not looked at.)
            runs = _plan_runs(store, asdict(current), looker)
            if {run["token"] for run in runs}.difference(map(str, params.get("shown") or ())):
                # (It names a run the user wasn't shown: nothing goes, asked again.)
                params = {**params, named_as: ["not shown"]}
            elif params.get("room_paths") is None and action == "adopt":
                params = {**params, "room_paths": list(current.items)}  # (No plan was shown: every file was found.)

        def with_runs(event: HelperEvent) -> None:
            if event["kind"] == "admin_result" and isinstance(room := event.get("room"), dict):
                room["runs"] = _plan_runs(store, room, looker)
            send(event)
        # (Its own connection: this one is open for the runs of what it answers.)
        cache_admin(cache_options, action, with_runs, look=look(looker.until()), **params)


def _plan_folders(store: CacheStore, plan: RoomPlan) -> list[str]:
    """The folders (as stored) a plan removes something of."""
    from helab.utils.cache_store import PURGE_KINDS
    named = {*plan.paths, *plan.raw_paths, *plan.only_copy_paths, *plan.data_only,
             *(path for pairs in (plan.txy_layers, plan.txy_seen, plan.txy_only) for path, _ in pairs)}
    return [key for key in store.cached_folders(PURGE_KINDS) if store._source_path(key) in named]


def _plan_runs(store: CacheStore, room: dict[str, Any], looker: Looker) -> list[UnfoundRun]:
    """The runs whose last copies a plan names, for its question."""
    from helab.utils.cache_store import PURGE_KINDS
    named = {*map(str, room.get("only_copy_paths") or ()), *map(str, room.get("data_only") or ()),
             *(str(pair[0]) for pair in room.get("txy_only") or ())}
    runs = []
    for key in store.cached_folders(PURGE_KINDS):
        if store._source_path(key) in named and (held := store.held(key, PURGE_KINDS)):
            rest = held.split(looker.there.get(key, ()))[1]
            if rest is not None:
                runs.append(run_of(store, looker, rest))
    return runs


__all__ = ["CLEARS", "DATA_CLEARS", "Batches", "cache_clear"]

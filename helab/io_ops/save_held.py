"""Saving a folder from RAM (Live's save, ``load`` with ``save_memory``): no TXY read."""
from __future__ import annotations

import os
import time
from typing import Any, TYPE_CHECKING

from helab.io_ops import fingerprints, helab_txy, infra, txy_cache
from helab.io_ops.events import RawMtimeField
from helab.io_ops.fingerprints import _clock_ahead, _fingerprint_signature, _raw_list, _settled
from helab.io_ops.identity import _folder_identity, _location_identity
from helab.io_ops.infra import Emit, Heartbeat, Pause, _entry_stat, _is_dir, _read_gate, _scandir, _stat
from helab.io_ops.loading import _dataset_info, _save_failed, _write_dataset
from helab.io_ops.stores import _data_root, _open_store
from helab.io_ops.summary import _summary
from helab.utils import file_kinds, txy_sources

if TYPE_CHECKING:
    from helab.utils.cache_store import SaveGuard


def save_held(path: str, send: Emit, cache_options: dict[str, Any] | None, held: list[list[int]],
              problematic: list[int], held_dir: str, *, identity: str = "", identity_root: str | None = None,
              no_cache: bool = False, recent: list[int] | None = None, output: str | None = None,
              raw_times: list[list[int]] | None = None, txy: dict[str, Any] | None = None,
              held_txy: dict[str, Any] | None = None) -> None:
    """Live's save: the folder's data the app holds in RAM written to the disk cache, without reading
    TXY files again. ``held`` is that data's fingerprint (unreadable shots included), its arrays
    are in ``held_dir`` (local files the app wrote), ``problematic`` its problematic shots,
    ``raw_times`` its shot times (``[shot, raw mtime_ns]``), saved as they are for the shots saved as
    held: their raw files aren't stat'ed (a shot read again gets its time anew).

    The folder is listed once. Every held file must still be there with the size and mtime it had
    when it was read (else ``shots_missing``: missing or changed; TXY files are written once), and
    the folder must be the session's (``identity``, checked as Live does: reason root), before
    ``loaded`` names the held shots and the dataset is saved under a load's guard, budget and
    pending-save rules. Files the folder has and the data doesn't (Live hasn't read them yet) count
    as unsettled, so the next quick check of the cache is a full one.

    Except, by Tony's decision, the shots Live itself read recently (``recent``, as for
    ``live_check``): one of those that changed is read again before the save, if settled by age and
    unchanged while read (its new data sent as a ``shot`` artifact in ``output``; ``live_reread``),
    else saved as held and counted as unsettled; it isn't a mismatch. Nor is a held shot with no data (one
    found unreadable, kept known): changed, it is read again the same way; gone, it is dropped.

    HeLab's TXY (Q6.6): a held shot read from one (``held_txy``: the held data's ``txy`` record) is
    checked against that TXY, found as a load finds it (``helab_txy``, the load's ``txy``), and the
    data is saved with its record, so its shots' origins stay with it."""
    import numpy as np
    import pandas as pd
    from helab.convert.provenance import txy_name
    from helab.utils.cache_store import StoreError
    store = _open_store(cache_options, send, path)
    try:
        guard: SaveGuard | None = None
        txy_guard: SaveGuard | None = None
        if store is not None:
            try:
                guard = store.start_dataset_job(path, ("summaries",))
                if txy_cache.layered(store):  # (store-v4: the layers' and views' guard, stage 2.)
                    txy_guard = store.start_txy_job(path)
            except StoreError as exc:
                send({"kind": "cache_warning", "message": f"Disk cache can't be updated: {exc}"})
            prefs = store.read_prefs([path])[path]
            if prefs.failed:
                send({"kind": "cache_warning", "message": f"Disk cache not used: the folder's settings couldn't be "
                                                         f"read ({prefs.error})"})
            no_cache = no_cache or prefs.failed or bool(prefs.value and prefs.value.get("no_cache"))
        fingerprint = sorted((int(shot), int(size), int(modified)) for shot, size, modified in held)
        known = {shot for shot, _, _ in fingerprint}
        txy = dict(txy or {})
        txy_source = txy["source"] = txy_sources.requested_source(txy.get("source"))
        held_record = held_txy if isinstance(held_txy, dict) else {}
        held_origins = {shot: origin for shot, origin in helab_txy.origins_from(held_record.get("origins")).items()
                        if shot in known}
        listed: dict[int, tuple[int, int]] = {}
        file_names: dict[int, str] = {}
        matlab: dict[int, str] = {}
        matlab_stats: dict[int, tuple[int, int]] = {}
        beside: helab_txy.Beside = {}
        raw_entries: dict[int, os.DirEntry[str]] = {}  # For the times of shots read again.
        found: dict[str, set[int]] = {}  # (For the save's summary.)
        has_dirs = False
        listed_at = time.time()
        beat = Heartbeat(send, "listing")
        with _scandir(path, "save: listing") as directory:
            for entry in directory:
                beat()
                if matched := file_kinds.match(entry.name):
                    found.setdefault(matched[0].name, set()).add(matched[1])
                    if matched[0].loaded:
                        info = _entry_stat(entry, "save: checking")
                        matlab_stats[matched[1]] = (info.st_size, info.st_mtime_ns)
                        matlab[matched[1]] = entry.path
                    elif matched[0] is file_kinds.RAW:
                        raw_entries[matched[1]] = entry
                    elif matched[0] is file_kinds.HELAB_TXY:
                        helab_txy.add_beside(beside, entry.name, matched[1], entry, txy)
                elif not has_dirs and _is_dir(entry):
                    has_dirs = True
        helab_key = helab_txy.store_key(store, path) or str(txy.get("key") or "")
        helab_state: list[list[Any]] = []
        helab_found: dict[int, helab_txy.HelabShot] = {}
        listed_found: helab_txy.Found | None = None
        if txy_sources.wants_helab(txy_source):
            helab_state = helab_txy.folder_state(helab_txy.folders(path, txy, helab_key), listed_at)
            by_shot = {shot: (size, modified) for shot, size, modified in fingerprint}
            trusted = {shot: (*by_shot[shot], origin) for shot, origin in held_origins.items()}
            listed_found = helab_txy.find_list(path, txy, helab_key, beside, raw_entries, matlab, trusted,
                                               held_origins)
            helab_found = listed_found.texts()
        # Each shot's TXY as the source asks; a held one is checked against the kind it was read from (MATLAB's
        # too: "" its origin).
        held_kinds = {shot: held_origins.get(shot, "") for shot in known}
        helab_chosen: dict[int, helab_txy.HelabShot] = {}
        fell_back: set[int] = set()  # (Shots taken from beyond the list's own entries, Q~2.)
        if listed_found is not None:
            # (A save keeps every held shot's TXY while it is there; Live reads a reclaimed one again, TP-3.)
            chosen, helab_chosen, fell_back = helab_txy.compose_list(listed_found, matlab, held_kinds,
                                                                     reclaim=False)
        else:
            chosen = helab_txy.compose(txy_source, matlab, {}, held_kinds)
        origins = {shot: origin for shot, (_, origin) in chosen.items() if origin}
        for shot, (filename, origin) in chosen.items():
            listed[shot] = (matlab_stats[shot] if not origin
                            else (helab_chosen[shot].size, helab_chosen[shot].mtime_ns))
            file_names[shot] = (filename if origin and not helab_txy.is_beside(beside, shot, filename)
                                else os.path.basename(filename))

        def mismatch(reason: str, shots: list[int]) -> None:
            send({"kind": "shots_missing", "reason": reason, "missing": shots[:20], "missing_count": len(shots),
                  "known_count": len(known), "listed_count": len(listed)})
        # Held shots read from HeLab's TXY (Q6.6) aren't written once like MATLAB's: one gone or changed
        # (cleared, converted again) is no mismatch; it is saved as held and counts as unsettled, so the
        # next check reads it anew (or finds it removed).
        held_helab = set(held_origins)
        helab_off = {shot for shot, size, modified in fingerprint
                     if shot in held_helab and listed.get(shot) != (size, modified)}
        # Held shots with no data (unreadable when Live or a load read them, kept known) are no mismatch
        # either, as for a Live check: one changed is read again like a new file, once settled (its writer
        # paused past the settle time, then finished it), and one gone is dropped (area review io-4).
        unread = {shot for shot in known - held_helab if not os.path.exists(os.path.join(held_dir, f"{shot}.npy"))}
        if gone := unread - set(listed):
            fingerprint = [entry for entry in fingerprint if entry[0] not in gone]
            known -= gone
            unread -= gone
        if missing := sorted(known - set(listed) - held_helab):
            mismatch("missing", missing)
            return
        if identity:
            current, _ = _folder_identity(path, identity_root, "save: identity")
            if current and current != identity:
                mismatch("root", sorted(known))
                return
        changed = [shot for shot, size, modified in fingerprint
                   if shot not in held_helab and listed[shot] != (size, modified)]
        rereadable = {int(shot) for shot in recent or ()} | unread if output else set()
        if stale := [shot for shot in changed if shot not in rereadable and shot not in unread]:
            mismatch("changed", stale)
            return
        data = {shot: np.load(os.path.join(held_dir, f"{shot}.npy"), allow_pickle=False)
                for shot in sorted(known) if os.path.exists(os.path.join(held_dir, f"{shot}.npy"))}
        unsettled = len(set(listed) - known) + len(helab_off)
        problematic = sorted(set(problematic) & known)
        # Recently read by Live and changed since: read again, once settled (else saved as held).
        was = {shot: (size, modified) for shot, size, modified in fingerprint}
        items = [(shot, *listed[shot]) for shot in changed]
        settled = {item[0] for item in _settled(items)}
        _clock_ahead(path, items, send)
        replaced: dict[int, tuple[int, int, int]] = {}
        reread: list[dict[str, Any]] = []
        times = file_kinds.raw_times(raw_times)

        def now(filename: str, reason: str) -> tuple[int, int]:
            info = _stat(filename, reason)
            return info.st_size, info.st_mtime_ns
        for item in items:
            shot = item[0]
            filename = os.path.join(path, file_names[shot])  # (HeLab's in their own folder: named in full.)
            if shot not in settled or shot not in rereadable:
                unsettled += 1  # (Saved as held: an unreadable one with nowhere to put its new data.)
                continue
            Pause.checkpoint(send)
            try:
                array, invalid = None, False
                if now(filename, "save: before read again") == item[1:]:
                    if shot in origins and item[1] == 0:
                        array = np.empty((0, 3), dtype=np.float64)  # HeLab's TXY of a shot with no hits (Q10.3).
                    else:
                        _read_gate(filename)
                        frame = infra._read_txy_file(filename, "save: read again")
                        invalid = bool(frame.isna().any().any())
                        array = np.asarray(frame.dropna(), dtype=np.float64)
                    if now(filename, "save: after read again") != item[1:]:
                        array = None
                if array is None:
                    unsettled += 1  # Changed while read: saved as held.
                    continue
                assert output is not None
                artifact = os.path.join(output, f"{shot}.npy")
                infra._save_artifact(artifact, array)
                data[shot] = array
                problematic = sorted((set(problematic) - {shot}) | ({shot} if invalid else set()))
                times.pop(shot, None)
                if (found_time := fingerprints._raw_mtime(raw_entries.get(shot), "save: shot time")) is not None:
                    times[shot] = found_time
                known_time: RawMtimeField = {"raw_mtime": times[shot]} if shot in times else {}
                send({"kind": "shot", "shot": shot, "artifact": artifact, "fingerprint": list(item),
                      "problematic": invalid, **known_time})
            except OSError:
                unsettled += 1  # Couldn't be opened: saved as held, so the next load reads it.
                continue
            except (ValueError, pd.errors.ParserError):
                data.pop(shot, None)  # Unreadable now: known by its new fingerprint, as a load keeps it.
                problematic = sorted(set(problematic) | {shot})
                times.pop(shot, None)  # (The held time was the old file's.)
            replaced[shot] = item
            reread.append({"shot": shot, "path": filename, "old": list(was[shot]), "new": list(item[1:]),
                           "read": shot in data})
        fingerprint = sorted(replaced.get(entry[0], entry) for entry in fingerprint)
        # A held HeLab shot whose TXY has gone (``helab_off``) has no name listed: it keeps the one its TXY would
        # have beside the raw file, which the quick check's sample finds gone or changed (and ``unsettled``
        # makes that check a full one anyway).
        tag = str(held_record.get("profile_tag") or txy.get("profile_tag") or "")
        names = [file_names.get(shot) or txy_name(tag, shot) for shot, _, _ in fingerprint]
        saving = store is not None and guard is not None and not no_cache and bool(data)
        had_dataset = False
        access = txy_cache.Access(store, txy_source, txy) if store is not None else None
        if saving:
            assert access is not None
            row = access.row(path)
            had_dataset = row.value is not None
        kept = sorted(set(data) - set(replaced))
        again = [entry for entry in reread if entry["read"]]
        counts = {"reused_memory": len(kept), "reused_disk": 0, "new": 0, "modified": len(replaced), "removed": 0,
                  "read": len(replaced), "new_loaded": 0, "modified_loaded": len(again)}
        # Held shots keep their origin; one read again is the TXY chosen now.
        data_origins = {**{shot: origin for shot, origin in held_origins.items() if shot not in replaced},
                        **{shot: origins[shot] for shot in replaced if shot in origins}}
        record = helab_txy.record(txy_source, data_origins, {**helab_found, **helab_chosen},
                                  held_record.get("profiles"), txy,
                                  helab_state, (), fell_back, {int(entry[0]) for entry in fingerprint})
        # The folder's MATLAB TXY as this data stands for them (``helab_txy.folder_print``, as Live's): its
        # summary's and its signature, so the tab finds it matches the folder.
        matlab_print = helab_txy.folder_print(fingerprint, data_origins,
                                              {shot: (shot, *matlab_stats[shot]) for shot in matlab_stats})
        signature = _fingerprint_signature([list(entry) for entry in matlab_print])
        # The folder's summary as of this listing, before ``loaded``, as a Live check sends it: the app adopts
        # it as Live's, so the folder's status matches the data, unless a newer listing ran (another tab's
        # check, Refresh), whose status it keeps (``behind_listing``). Sent even when no shot was read again:
        # the data's signature differs from such a listing's when the folder has shots Live hasn't read yet,
        # and the save would otherwise be taken for an old load (area review io-3, 2026-10-31).
        summary = _summary(path, found, {file_kinds.TXY.name: sum(entry[1] for entry in matlab_print)}, has_dirs,
                           False, matlab_print, listed_at)
        summary["unsettled"] = unsettled
        send({"kind": "scan_summary", "status": summary})
        send({"kind": "load_source", "source": "updated", "cache_reason": ""})
        send({"kind": "loaded", "rows": sum(len(data[entry["shot"]]) for entry in again),
              "bytes": sum(data[entry["shot"]].nbytes for entry in again), "files": len(data),
              "loaded_at": time.time(),
              "total_files": len(listed), "failed_files": len(known) - len(data), "unsettled_files": unsettled,
              "unread_files": 0, "unread_reason": "",
              "problematic": problematic, "source": "updated", "cached": False, **_data_root(store, path),
              "disk_cache_pending": saving, "cache_info": {}, "load_counts": counts,
              "cache_reason": f"Saved {len(kept)} shots from memory; " + (
                  f"read {len(replaced):,} that changed after Live read them again" if replaced else "no TXY file read"),
              "live_reread": reread, "raw_times": _raw_list(times, replaced),
              "fingerprint": [list(entry) for entry in fingerprint], "memory_shots": kept,
              "base_signature": signature, "signature": signature, "txy": record,
              "listed_at": listed_at, "names": names, "identity": _location_identity(path, "save: identity"),
              # A save is its one listing, with no folder stat: the next check lists the folder.
              "folder_mtime_ns": None})
        if not saving:
            return
        assert store is not None and guard is not None and access is not None
        try:
            if access.layered:
                # (Live's save in store-v4: a segment of the shots its layers lack, one per save, Q45.7.)
                if txy_guard is None:
                    return
                access.mark_seen(path, raw_entries, matlab,
                                 {shot: found.profile_hash for shot, found in helab_found.items()}, listed_at)
                access.write(path, txy_guard, data, fingerprint, problematic,
                             _dataset_info(data, fingerprint, names, listed_at, counts, unsettled, had_dataset, None,
                                           record, signature),
                             txy_cache.entry_keys(fingerprint, data_origins, raw_entries), data_origins,
                             _raw_list(times, (entry[0] for entry in fingerprint)), record, cache_options or {}, send,
                             seen_at=listed_at)
                return
            _write_dataset(store, path, guard, data, fingerprint, problematic, names, listed_at, counts, unsettled,
                           had_dataset, (cache_options or {}).get("budget"), (cache_options or {}).get("budget_set_at"),
                           send, times, txy_record=record, signature=signature)
        except Exception as exc:
            _save_failed(store, exc, send)
    finally:
        if store is not None:
            store.close()

"""Settings › Cache's Remove old TXY data, cached raw pulses or everything (``cache_purge``, store-v4).

The store marks a layer as an only copy when a listing of its folder doesn't find its files, so a folder moved or
deleted as a whole, never listed again, keeps no mark. So before a purge by age takes TXY data or raw pulses, this
looks at each folder they came from: layers whose files are all there go; those whose files aren't are marked and
stay, as only copies do; and those of a folder that can't be looked at now (its drive isn't connected, an error),
or whose files there aren't the ones they came from (another size or time), stay too, unmarked. It reads source folders, so it runs in the background lane, never in ``cache_admin``'s."""
from __future__ import annotations

import os
import time
from typing import Any

from helab.io_ops import infra, stores
from helab.io_ops.admin import purge_by_age
from helab.io_ops.events import AdminResultFields
from helab.io_ops.infra import Emit, Heartbeat, Pause, _entry_stat, _read_marker, _scandir, emit
from helab.io_ops.stores import _deadline, _store_fields, _usage
from helab.utils import file_kinds


def cache_purge(cache_options: dict[str, Any], what: str, cutoff: float, send: Emit = emit, *,
                include_failures: bool = False) -> None:
    """Purge by age, only what the folders still hold (the module docstring); ends with ``admin_result`` as
    ``cache_admin``'s ``purge`` does, with the folders whose TXY data or raw pulses stayed: ``kept_gone`` (files not
    found) and ``kept_away`` (couldn't be looked at)."""
    from helab.utils.cache_store import PURGE_KINDS
    result: AdminResultFields = {}
    # (The volumes last seen at each mount path will do: each folder's data root is checked by its marker below.)
    with stores._cache_store(cache_options["directory"], local_lane=True) as store:
        kinds = [kind for kind in PURGE_KINDS if what in (kind, "all")]
        started = time.time()
        folders = store.old_layer_folders(cutoff, kinds, started)
        beat = Heartbeat(send, "looking for the files")
        roots: dict[str, bool] = {}
        for key in folders:
            Pause.checkpoint(send)
            _look(store, key, roots, beat)
            beat(0)
        purge_by_age(store, what, cutoff, result, send, include_failures=include_failures, seen_since=started)
        left = set(store.old_layer_folders(cutoff, kinds, time.time() + 1)) & set(folders)
        gone = store.only_copy_folders(folders, kinds)
        result.update({"kept_away": len(left), "kept_gone": len(gone - left)})
        send({"kind": "admin_result", "action": "purge", **result, **_store_fields(store),
              "next_deadline": _deadline(store), **_usage(store)})


def _look(store: Any, key: str, roots: dict[str, bool], beat: Heartbeat) -> None:
    """List one folder (``root://<uuid>/…``) and mark its layers by what is there. Nothing is marked when that can't
    be told: no drive with its data root is connected, or the listing failed."""
    identifier = key[7:].partition("/")[0]
    top = f"root://{identifier}"
    path, root = store._source_path(key), store._source_path(top)
    if path.startswith(("root://", "smb://", "vol://")) or not _root_there(root, identifier, roots):
        return
    listed_at = time.time()
    raw: dict[int, tuple[int, int]] = {}
    matlab: dict[int, tuple[int, int]] = {}
    try:
        if store._path_key(path) != key:
            return  # (Another data root is marked below this one now: not that folder's key any more.)
        with _scandir(path, "purge: listing") as directory:
            for entry in directory:
                beat()
                if matched := file_kinds.match(entry.name):
                    kind, shot = matched
                    if kind is file_kinds.RAW or kind.loaded:
                        try:
                            info = _entry_stat(entry, "purge: file")
                        except FileNotFoundError:
                            continue  # (Deleted since the listing, or a link to nothing: that shot's file is gone.)
                        (matlab if kind.loaded else raw)[shot] = (info.st_size, info.st_mtime_ns)
    except (FileNotFoundError, NotADirectoryError):
        # Moved or deleted, unless the drive went meanwhile.
        roots.pop(identifier, None)
        if not _root_there(root, identifier, roots):
            return
        raw, matlab = {}, {}
    except (OSError, ValueError):
        return
    layers = store.txy_layers(path).value or {}
    store.mark_raw_seen(path, raw, listed_at)
    # (HeLab's TXY kept by their own text files, not their raw files, aren't looked for: those layers stay.)
    store.mark_txy_seen(path, {"raw": raw, "matlab": matlab}, listed_at, exact=True, layers=[
        name for name, layer in layers.items()
        if name == "matlab" or all(entry.kind == "raw" for entry in layer.entries.values())])


def _root_there(root: str, identifier: str, known: dict[str, bool]) -> bool:
    """Whether the data root is at ``root`` now, by its marker (read once per root)."""
    if identifier not in known:
        try:
            known[identifier] = (os.path.isabs(root)
                                 and _read_marker(root, "purge: root").uuid == identifier)
        except (OSError, ValueError):
            known[identifier] = False
    return known[identifier]


__all__ = ["cache_purge"]

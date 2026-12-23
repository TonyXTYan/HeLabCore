"""Settings › Cache's Remove old cached data, TXY data, cached raw pulses or everything (``cache_purge``).

A folder moved or deleted as a whole keeps cached data that may be the only copy, and nothing in the store says so. So
before a purge by age takes any, this looks in each folder it came from (``looking.Looker``): data whose files are all
there, as they were read, goes; only copies, and what a folder that can't be looked at now holds, stay. It reads source
folders, so it runs in the background lane, never in ``cache_admin``'s."""
from __future__ import annotations

from typing import Any

from helab.io_ops import stores
from helab.io_ops.admin import purge_by_age
from helab.io_ops.clearing import Batches, _kept
from helab.io_ops.events import AdminResultFields
from helab.io_ops.infra import Emit, Pause, emit
from helab.io_ops.looking import Looker
from helab.io_ops.stores import _deadline, _store_fields, _usage


def cache_purge(cache_options: dict[str, Any], what: str, cutoff: float, send: Emit = emit, *,
                include_failures: bool = False, temps: str = "") -> None:
    """Purge by age, only what the folders still hold (the module docstring); ends with ``admin_result`` as
    ``cache_admin``'s ``purge`` does, with the folders whose cached data stayed: ``kept_gone`` (files not found) and
    ``kept_away`` (couldn't be looked at, or changed)."""
    from helab.utils.cache_store import PURGE_KINDS
    result: AdminResultFields = {}
    # (The volumes last seen at each mount path will do: each folder's data root is checked by its marker.)
    with stores._cache_store(cache_options["directory"], local_lane=True) as store:
        kinds = [kind for kind in PURGE_KINDS if what in (kind, "all")]
        batches = Batches(store, Looker(store, send, temps=temps), send, whole=False, unused_since=cutoff)
        for key in store.old_folders(cutoff, kinds):
            Pause.checkpoint(send)
            if (held := store.held(key, kinds, cutoff)) is not None:
                batches.take(held, named=False)
        batches.flush()
        purge_by_age(store, what, cutoff, result, send, include_failures=include_failures, removed=batches.removed)
        result.update(_kept(batches.kept))
        send({"kind": "admin_result", "action": "purge", **result, **_store_fields(store),
              "next_deadline": _deadline(store), **_usage(store)})


__all__ = ["cache_purge"]

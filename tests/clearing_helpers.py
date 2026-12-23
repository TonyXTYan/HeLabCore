"""Clears as if the user had ticked every run their list names (``io_ops.clearing``), for tests of what a Clear removes,
fences and says; ``test_clears_look_first.py`` tests the looking and the asking."""
from __future__ import annotations

import dataclasses
from typing import Any, Callable, Sequence

from helab.io_ops.clearing import cache_clear
from helab.utils.cache_store import KINDS, PURGE_KINDS, CacheStore, Removal, Scope


def clear_ticked(store: CacheStore, *kinds: str, paths: Sequence[str] | None = None, root: str = "",
                 following: bool = False) -> Removal:
    """Remove the cached data of ``kinds`` (all of it by default) of every folder, or of those named, below ``root`` or
    following Settings' policy: nothing was looked for, so every run counts as not found, and every one is ticked."""
    asked = kinds or (*KINDS, "raw", "txy")
    scope = Scope(root=root, following=following,
                  keys=None if paths is None else tuple(store._path_key(path) for path in paths))
    held = [(found, True) for key in store.cached_folders(asked, scope) if (found := store.held(key, asked)) is not None]
    gone, rest = store.remove_held(held), store.end_clear(asked, scope)
    return dataclasses.replace(gone, kinds=rest.kinds, paths=None if rest.paths is None else tuple(sorted(
        {*(gone.paths or ()), *rest.paths})))


def purge_all(store: CacheStore, cutoff: float, kinds: Sequence[str] = PURGE_KINDS) -> Removal:
    """A purge by age at ``cutoff`` as if every folder had been looked at and its files found."""
    return store.remove_held([(held, False) for key in store.old_folders(cutoff, kinds)
                              if (held := store.held(key, kinds, cutoff)) is not None], cutoff)


def clear_answered(options: dict[str, Any], action: str, send: Callable[[Any], None], **params: Any) -> None:
    """``cache_clear`` as the app runs it, with every run of its question ticked."""
    events: list[Any] = []
    cache_clear(options, action, events.append, **params)
    for question in [event for event in events if event["kind"] == "clear_question"]:
        events = []
        cache_clear(options, action, events.append, **params, answered=1,
                    delete=[run["token"] for run in question["runs"]])
    for event in events:
        if event["kind"] != "heartbeat":
            send(event)

"""What one run folder adds to a run, read only: its data root, its own and inherited constants, and its TXY
list, by the rules the window follows (``FolderCache.inherited_constants``, ``with_txy``).

The window knows them from its session; here they come from the ``.helab-root`` markers at or above the folder
and from the disk cache, opened read only. The marker's own UUID must be the one the cache's record gives for
that place, so a drive swapped in at the same letter never gets another drive's constants.

No Qt. Runs in the reader.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import sqlite3
from typing import Any, Mapping

from helab.headless.errors import HeadlessError
from helab.headless.settings import RunSettings


@dataclass(frozen=True)
class FolderSettings:
    """A run folder's place and choices.

    Attributes:
        root: The nearest data root at or above it: (folder, UUID, label); None without one.
        key: Its ``root://`` key ("" without a root).
        constants: Each constant a folder sets for it, with the folder that does (the nearest).
        txy_list: Its own TXY list; None when it follows Settings'.
        notes: What a person should know about them, in sentences.
    """
    root: tuple[str, str, str] | None = None
    key: str = ""
    constants: Mapping[str, tuple[float, str]] = field(default_factory=dict)
    txy_list: tuple[str, ...] | None = None
    notes: tuple[str, ...] = ()

    def layer(self) -> dict[str, float]:
        """The folder layer of the constants a run uses (``constant_layers.folder_layer``)."""
        from helab.analysis.constant_layers import folder_layer
        return folder_layer(self.constants)


def find_root(path: str) -> tuple[str, str, str] | None:
    """The nearest data root at or above ``path``: (folder, UUID, label), from its marker. A marker that is there
    but can't be read is an error: which constants apply is then unknown."""
    from helab.io_ops.infra import _read_marker
    folder, previous = os.path.abspath(path), ""
    while folder != previous:
        try:
            marker = _read_marker(folder, "headless: data root")
            return folder, marker.uuid, marker.label
        except (FileNotFoundError, NotADirectoryError):
            folder, previous = os.path.dirname(folder), folder
        except (OSError, ValueError) as error:
            raise HeadlessError("cache", f"The data root's marker above this run can't be read ({type(error).__name__}), so "
                                         "its constants aren't known.") from error
    return None


def _above(path: str, stop: str) -> list[str]:
    """``path`` and the folders above it, up to and including ``stop``, nearest first."""
    folders, folder, previous = [], path, ""
    while folder != previous:
        folders.append(folder)
        if folder == stop:
            break
        folder, previous = os.path.dirname(folder), folder
    return folders


def read_folder(path: str, settings: RunSettings) -> FolderSettings:
    """``path``'s data root, constants and TXY list. ``HeadlessError`` when something is there and can't be
    read; nothing there is a ``FolderSettings`` that says so in ``notes``."""
    from helab.analysis.constant_layers import clean_layer, unusable
    from helab.analysis.dataset_view import root_key
    from helab.io_ops.stores import _cache_store
    from helab.utils import txy_sources
    from helab.utils.cache_paths import UnresolvedRemotePath
    from helab.utils.cache_store import StoreError
    root = find_root(path)
    if root is None:
        return FolderSettings(notes=("No data root (.helab-root) at or above this run: constants set for a folder can't be "
                                     "read here, only the lab's and the defaults are used.",))
    folder, identifier, _ = root
    key = root_key(folder, identifier, path)
    if not settings.store:
        return FolderSettings(root, key, notes=(f"{settings.store_note}: constants set for a folder in HeLab's window aren't "
                                                "known here, only the lab's and the defaults are used.",))
    folders = _above(path, folder)
    try:
        store = _cache_store(settings.store, [path], local_lane=True, reading=True)
        try:
            known = store._path_key(folder)
            if known != f"root://{identifier}":
                raise HeadlessError("cache", "The data root here isn't the one HeLab knows at this place. Open the folder in "
                                             "HeLab once.")
            constants = store.read_constants(folders)
            choices = store.read_folder_choices([path])[path]
        finally:
            store.close()
    except UnresolvedRemotePath as error:
        raise HeadlessError("cache", "HeLab hasn't seen this data root where it is now, or waits for an answer about it, so its "
                                     "constants aren't known. Open the folder in HeLab once.") from error
    except (StoreError, sqlite3.Error, OSError) as error:
        raise HeadlessError("cache", f"HeLab's disk cache can't be read, so this folder's constants aren't known: {_plain(error)}"
                            ) from error
    found: dict[str, tuple[float, str]] = {}
    for place in folders:
        read = constants[place]
        if read.failed:
            raise HeadlessError("cache", f"The constants set for this folder can't be read: {read.error}")
        saved = (read.value or {}).get("values")
        if wrong := sorted({*unusable(saved), *(read.value or {}).get("lost", ())}):
            raise HeadlessError("cache", f"The value set for {', '.join(wrong)} in this folder's constants can't be used. Set it "
                                         "again in HeLab (right-click the folder › Folder constants…).")
        for name, value in clean_layer(saved).items():
            found.setdefault(name, (value, place))
    if choices.failed:
        raise HeadlessError("cache", f"This folder's TXY choice can't be read: {choices.error}")
    row: Mapping[str, Any] = choices.value or {}
    return FolderSettings(root, key, found, txy_sources.parse_list(row.get("source"), str(row.get("tag") or "")))


def _plain(error: BaseException) -> str:
    """An error's words without a path: an ``OSError``'s own text, else the first line."""
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return str(error).splitlines()[0][:200] if str(error) else type(error).__name__

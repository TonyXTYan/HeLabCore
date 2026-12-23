"""The reader's look at an allowed folder: its runs, and what is missing or odd in one.

A request names a folder by the allowed folder (path and data root) and a name below it, ``"2026-12/run 7"``. ``resolve``
follows it one level at a time through names that are really there, never a path: ``..``, an absolute path, a link and a
mounted folder match nothing. Nor may one stand between the data root and the allowed folder: the root's UUID would then say
nothing of where the path leads. What a person allows is a place below that root. Read only, like all of the reader.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import os
import stat
import sys
from typing import Any

from helab.headless.access import clean_name
from helab.headless.errors import HeadlessError

GONE = "This allowed folder isn't there now, or another drive is in its place. Allow it again in HeLab if it has moved."
LINKED = "A link leads to this allowed folder now, which isn't followed. Allow the folder it leads to in HeLab."
MOUNTED = ("Another drive is mounted between this allowed folder and its data root. Place a .helab-root on that drive in HeLab, and "
           "allow the folder again.")
NAME_LENGTH = 120
PAGE = 50
DELETABLE = " (deletable)"  # (Put at the end of a folder's name once it has verified copies elsewhere.)
DEPTH = 32
MOST_LISTED = 200  # (Shot numbers named in a reply; the count says how many there are.)


def shown(name: str) -> str:
    """How a folder's name is told: as it is, or, where that could mislead (control characters, very long, one that
    looks like the other form), cleaned and shortened with ``#`` and 8 digits that name it for sure."""
    clean = clean_name(name)
    if clean == name and len(name) <= NAME_LENGTH and "#" not in name and "/" not in name:
        return name
    return f"{clean.replace('/', '_').replace('#', '_')[:NAME_LENGTH - 10]}#{_mark(name)}"


def _mark(name: str) -> str:
    return hashlib.sha256(os.fsencode(name)).hexdigest()[:8]


def _junction(info: os.stat_result) -> bool:
    """A Windows folder junction, which ``is_symlink`` doesn't count (``os.path.isjunction`` is from Python 3.12)."""
    return sys.platform == "win32" and getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def one_name(name: str, windows: bool = sys.platform == "win32") -> bool:
    """Whether ``name`` is a single name, so that a path made with it stays in its folder. What a disk gives always is; a name
    from inside an archive (``C:``) needn't be."""
    return name not in ("", ".", "..") and not any(character in name for character in ("/\0\\:" if windows else "/\0"))


def _folders(path: str) -> list[os.DirEntry[str]]:
    """The folders in ``path`` that may be followed: no link, no mounted folder, nothing hidden (a staging folder of a
    move is), in name order."""
    from helab.io_ops.infra import _is_dir, _scandir
    try:
        with _scandir(path, "headless: runs") as entries:
            found = [entry for entry in entries if not entry.name.startswith(".") and not entry.is_symlink()
                     and one_name(entry.name) and _is_dir(entry) and not _junction(entry.stat(follow_symlinks=False))
                     and not os.path.ismount(entry.path)]
    except OSError as error:
        raise HeadlessError("not_found", f"This folder can't be read: {error.strerror or type(error).__name__}") from error
    return sorted(found, key=lambda entry: entry.name)


def resolve(within: Mapping[str, str], name: str) -> str:
    """The folder ``name`` below the allowed folder ``within`` (``path``, ``root``). ``HeadlessError`` when the drive is
    another, a link leads there, or nothing there has that name. Asked again once the folder has been read (``reader.answer``):
    a folder on the way can be moved, and a link put in its place, meanwhile."""
    from helab.headless.folder import _above, find_root
    path = os.path.abspath(within["path"])
    root = find_root(path)
    if root is None or root[1] != within["root"]:
        raise HeadlessError("not_found", GONE)
    for place in _above(path, root[0]):
        if place == root[0] != path:
            break  # (Its marker says which drive it is, however it is reached.)
        try:
            info = os.lstat(place)
        except OSError as error:
            raise HeadlessError("not_found", GONE) from error
        if stat.S_ISLNK(info.st_mode) or _junction(info):
            raise HeadlessError("links", LINKED)
        if place != root[0] and os.path.ismount(place):
            raise HeadlessError("not_found", MOUNTED)
    parts = [part for part in name.split("/") if part]
    if len(parts) > DEPTH:
        raise HeadlessError("bad_request", "This name is too deep.")
    for part in parts:
        for entry in _folders(path):
            if part == shown(entry.name):
                path = entry.path
                break
        else:
            raise HeadlessError("not_found", f"There is no folder {clean_name(part)[:NAME_LENGTH]!r} there.")
    # (A data root of its own further down is another drive's or a copy's: its runs have other constants, but it is
    # still below the folder the person allowed.)
    return path


def runs(within: Mapping[str, str], under: str, page: int, suffix: str = DELETABLE) -> dict[str, Any]:
    """``under`` itself and one page of the folders right below it: each one's name, shots by kind of file, when its
    first and last shot were written, and how many folders it holds."""
    top = resolve(within, under)
    entries = _folders(top)
    prefix = "/".join(part for part in under.split("/") if part)
    found = [_described(entry.path, "/".join(filter(None, (prefix, shown(entry.name)))), suffix)
             for entry in entries[(page - 1) * PAGE:page * PAGE]]
    described = _described(top, prefix, suffix)
    if resolve(within, under) != top:
        raise HeadlessError("not_found", GONE)
    return {"this_folder": described, "runs": found, "page": page, "pages": max(1, -(-len(entries) // PAGE)),
            "folders": len(entries)}


def _described(path: str, name: str, suffix: str) -> dict[str, Any]:
    from helab.io_ops.infra import _is_dir, _scandir
    from helab.utils import file_kinds
    kinds: dict[str, dict[int, str]] = {}
    folders = 0
    item: dict[str, Any] = {"run": name}
    try:
        with _scandir(path, "headless: runs") as inside:
            for file in inside:
                if matched := file_kinds.match(file.name):
                    kinds.setdefault(matched[0].name, {})[matched[1]] = file.path
                elif not file.name.startswith(".") and one_name(file.name) and not file.is_symlink() and _is_dir(file):
                    folders += 1
    except OSError as error:
        item["problem"] = f"can't be read: {error.strerror or type(error).__name__}"
    item.update(shots={kind: len(shots) for kind, shots in sorted(kinds.items())}, folders=folders)
    numbers = {shot: place for shots in kinds.values() for shot, place in shots.items()}
    if numbers:
        item.update(first_shot=min(numbers), last_shot=max(numbers), first_written=_written(numbers[min(numbers)]),
                    last_written=_written(numbers[max(numbers)]))
    if deletable(path, suffix):
        item["deletable"] = True
    return item


def deletable(path: str, suffix: str = DELETABLE) -> bool:
    """Whether ``path`` or a folder above it is marked for deletion (with today's ``suffix`` or the one HeLab comes with)."""
    return any(part.endswith((DELETABLE, suffix if suffix.strip() else DELETABLE)) for part in os.path.normpath(path).split(os.sep))


def _written(path: str) -> str:
    from datetime import datetime

    from helab.io_ops.infra import _stat
    try:
        return datetime.fromtimestamp(_stat(path, "headless: runs", follow_symlinks=False).st_mtime).astimezone().isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return ""


def _listed(numbers: Any) -> dict[str, Any]:
    ordered = sorted(int(number) for number in numbers)
    return {"count": len(ordered), "shots": ordered[:MOST_LISTED], **({"more": True} if len(ordered) > MOST_LISTED else {})}


def checked(record: Mapping[str, Any], out: str) -> dict[str, Any]:
    """What is missing or odd in a loaded run (``load_run``'s record and copies). Facts, never a verdict."""
    import numpy as np
    shots = [int(shot) for shot in record["shots"]]
    metadata = record["metadata"]
    counts = {shot: int(np.load(os.path.join(out, f"{shot}.npy"), mmap_mode="r").shape[0]) for shot in shots}
    known = sorted({*shots, *(int(shot) for shot in record["raw_without_txy"])})
    count, missing = 0, list[int]()  # (Counted from the gaps: a stray file's number can be a date, 10⁹ further on.)
    for low, high in zip(known, known[1:]):
        count += high - low - 1
        missing += range(low + 1, min(high, low + 1 + MOST_LISTED - len(missing)))
    values = np.array([counts[shot] for shot in shots], dtype=float)
    middle = float(np.median(values)) if len(values) else 0.0
    # (The median and the median deviation, which a few odd shots don't move; 1.4826 makes it a standard deviation for
    # a normal spread. At least √N, or a run of nearly equal counts would mark ordinary shots.)
    spread = max(1.4826 * float(np.median(np.abs(values - middle))), middle ** 0.5) if len(values) else 0.0
    odd = [shot for shot in shots if spread and abs(counts[shot] - middle) > 5 * spread]
    return {
        "name": record["name"], "shots": len(shots), "first_shot": min(shots, default=None), "last_shot": max(shots, default=None),
        "missing_numbers": {"count": count, "shots": missing, **({"more": True} if count > len(missing) else {})}, "raw_without_txy": _listed(record["raw_without_txy"]),
        "no_events": _listed(shot for shot in shots if not counts[shot]),
        "with_unreadable_rows": _listed(metadata.get("problematic") or ()),
        "still_being_written": int(metadata.get("unsettled_files") or 0), "unreadable_files": int(metadata.get("failed_files") or 0),
        "events": {"total": int(values.sum()), "median": middle, "spread": spread,
                   "far_from_median": {**_listed(odd), "counts": [counts[shot] for shot in sorted(odd)[:MOST_LISTED]],
                                       "meaning": "over 5 robust standard deviations (at least √N) from the median"}},
        "notes": list(record["notes"])}

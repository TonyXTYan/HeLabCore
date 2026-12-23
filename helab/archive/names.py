"""Paths into archives, from their text alone: no file is looked at here, so the app may ask too.

``2026/run_042.zip`` reads as a folder and ``2026/run_042.zip/d1.txt`` as a file in it (``roadmaps/archives.md``
§6). A real folder may be named like an archive: only ``helab.io_ops.archives``, in a helper, can tell.
"""
from __future__ import annotations

import os
import re

SUFFIXES = (".zip",)
_PART = re.compile(r"[^/\\]" + r"(?:" + "|".join(re.escape(suffix) for suffix in SUFFIXES) + r")(?=[/\\]|$)",
                   re.IGNORECASE)


def is_archive_name(name: str) -> bool:
    """Whether a file of this name is read as a folder. (Not ``._run.zip``, macOS's companion file.)"""
    return name.lower().endswith(SUFFIXES) and not name.startswith("._") and name.lower() not in SUFFIXES


def splits(path: str) -> list[tuple[str, str]]:
    """Each way to read ``path`` as (archive, member), outermost first; a member's names are joined by ``/``,
    and "" is the archive itself. [] for nearly every path."""
    found: list[tuple[str, str]] = []
    for match in _PART.finditer(path):
        archive, rest = path[:match.end()], path[match.end():]
        if is_archive_name(os.path.basename(archive)):
            member = "/".join(part for part in re.split(r"[/\\]" if os.sep == "\\" else "/", rest) if part)
            found.append((archive, member))
    return found


def within(path: str) -> str:
    """The archive ``path`` is, or is in, going by its name ("" for none)."""
    found = splits(path)
    return found[0][0] if found else ""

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


# Names Windows gives to devices in every folder, with any ending ("NUL", "com1.txt").
_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|clock\$|(?:com|lpt)[0-9¹²³])\s*(?:\..*)?", re.IGNORECASE | re.DOTALL)


def usable_part(part: str, windows: bool | None = None) -> bool:
    """Whether one name of a path inside an archive stays inside it when it is joined to the archive's own path. An archive
    can hold any text as a name, and an operating system reads some of them as another place: ``..`` everywhere, and on
    Windows (``windows``: this computer, unless given) a drive (``C:`` takes the place of all before it), a device
    (``NUL``), and what it changes or can't have as a name (``x.``, which it takes for ``x``)."""
    if part in ("", ".", "..") or "\0" in part:
        return False
    if not (os.name == "nt" if windows is None else windows):
        return True
    return not (part[-1] in " ." or any(char in '<>:"|?*/\\' or ord(char) < 32 for char in part) or _DEVICE.fullmatch(part))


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

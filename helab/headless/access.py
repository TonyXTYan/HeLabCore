"""What programs that aren't the window may read: the folders a person allowed, one by one, and the script folders.

One small file in HeLab's app folder, ``agent-access.json``. Only the window writes it (Settings › Plugins and a folder's
menu); a program that serves an AI agent reads it again at every request, so taking a folder away works at once. A
file that is there but can't be read allows nothing.

An allowed folder is kept with its data root's UUID. Both must match when it is read, so another drive that appears at the
same place isn't allowed by accident. Standard library only.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from typing import Any, TypeVar

T = TypeVar("T")
FILE = "agent-access.json"
FORMAT = 1
LABEL_LENGTH = 60
AGENT_PLUGIN = "agent"  # (The plugin that reads the list, and the folders it keeps in its own.)
AGENT_FOLDERS = ("results", "scripts", "logs")


@dataclass(frozen=True)
class AllowedFolder:
    """A folder a person allowed, with everything below it.

    Attributes:
        id: What a request names it by.
        label: The person's own name for it: all that a request's sender is told of where it is.
        path: Where it is.
        root: The UUID of its data root.
    """
    id: str
    label: str
    path: str
    root: str


@dataclass(frozen=True)
class Access:
    """All that is allowed.

    Attributes:
        folders: The folders whose runs may be read.
        scripts: The person's script folders whose analyses may be run.
        write_scripts: Whether an agent may save scripts of its own (in a folder of their own; they run closed in).
    """
    folders: tuple[AllowedFolder, ...] = ()
    scripts: tuple[str, ...] = ()
    write_scripts: bool = True

    def folder(self, identifier: str) -> AllowedFolder | None:
        """The allowed folder ``identifier``, if it (still) is one."""
        return next((item for item in self.folders if item.id == identifier), None)


NOTHING = Access(write_scripts=False)


def access_file(app: str) -> str:
    """Where the list is."""
    return os.path.join(app, FILE)


def read_access(app: str) -> Access:
    """What is allowed now. No file: nothing yet. A damaged one: nothing."""
    try:
        data: Any = json.loads(_patiently(lambda: Path(access_file(app)).read_text(encoding="utf-8")))
        if data["format"] != FORMAT:
            return NOTHING
        folders = tuple(AllowedFolder(*(_text(item[name]) for name in ("id", "label", "path", "root")))
                        for item in data["folders"])
        return Access(folders, tuple(_text(path) for path in data["scripts"]), data["write_scripts"] is True)
    except FileNotFoundError:
        return Access()
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return NOTHING


def _patiently(work: Callable[[], T]) -> T:
    """``work``, tried for half a second while Windows says that another process has the file open just then."""
    for _ in range(10):
        try:
            return work()
        except PermissionError:
            if sys.platform != "win32":
                raise
            time.sleep(0.05)
    return work()


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("not a text")
    return value


def write_access(app: str, access: Access) -> None:
    """Save the list (a temporary file, then a rename, so a reader never meets half of it). ``OSError`` if it can't."""
    os.makedirs(app, exist_ok=True)
    data = {"format": FORMAT, "folders": [asdict(item) for item in access.folders], "scripts": list(access.scripts),
            "write_scripts": access.write_scripts}
    handle, temporary = tempfile.mkstemp(prefix=f".{FILE}.", dir=app)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=1)
        _patiently(lambda: os.replace(temporary, access_file(app)))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def allow(access: Access, path: str, root: str, label: str) -> Access:
    """``access`` with ``path`` allowed under ``label`` (made unique; the same path again changes its label)."""
    path = os.path.abspath(path)
    others = tuple(item for item in access.folders if os.path.normcase(item.path) != os.path.normcase(path))
    label = clean_name(label)[:LABEL_LENGTH].strip() or "Folder"
    taken, name, number = {item.label for item in others}, label, 2
    while name in taken:
        name, number = f"{label} ({number})", number + 1
    return replace(access, folders=(*others, AllowedFolder("f" + secrets.token_hex(3), name, path, root)))


def clean_name(text: str) -> str:
    """A name from a disk or a person as one line of ordinary characters: control, line and direction-changing ones
    are left out."""
    import unicodedata
    return "".join(character for character in text if unicodedata.category(character) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))

"""The scripts agents write: kept in the plugin's own folder, every version, never in a person's script folder.

``<data>/scripts/<name>/<number>/<name>.py`` with ``note.json`` beside it (a folder for each version, since HeLab loads
whole folders). A save always makes a new version, and nothing here removes or changes one, so any result can be traced
to the exact text that made it."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
DEVICES = re.compile(r"con|prn|aux|nul|com\d|lpt\d")  # (Windows opens a device by these names, whatever the folder.)
MOST_BYTES = 200_000
MOST_VERSIONS = 100
MOST_NAMES = 100
NOTE_LENGTH = 500
EXAMPLE = "example"  # (What ``read_script`` calls the one that comes with HeLab.)


class ScriptProblem(ValueError):
    """A script that can't be kept or found; says why."""


@dataclass(frozen=True)
class Version:
    """One saved version of a script.

    Attributes:
        name: The script's name.
        number: The version, from 1.
        folder: The folder that holds only it.
        sha256: Of its text.
        note: What the agent said of it.
        saved_at: When (ISO 8601, UTC).
    """
    name: str
    number: int
    folder: Path
    sha256: str
    note: str
    saved_at: str

    @property
    def analysis(self) -> str:
        """What ``run_analysis`` calls it."""
        return f"agent:{self.name}@{self.number}"

    def source(self) -> str:
        """Its text."""
        return (self.folder / f"{self.name}.py").read_text(encoding="utf-8")


class AgentScripts:
    """The scripts below ``folder``."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def names(self) -> list[str]:
        """The scripts' names."""
        try:
            return sorted(item.name for item in self.folder.iterdir() if NAME.fullmatch(item.name) and self.versions(item.name))
        except OSError:
            return []

    def versions(self, name: str) -> list[Version]:
        """A script's versions, oldest first. A folder a person changed by hand counts with the text it has now."""
        if not NAME.fullmatch(name):
            return []
        found = []
        try:
            numbers = sorted(int(item.name) for item in (self.folder / name).iterdir() if item.name.isascii() and item.name.isdigit())
        except OSError:
            return []
        for number in numbers:
            place = self.folder / name / str(number)
            try:
                text = (place / f"{name}.py").read_bytes()
                kept = json.loads((place / "note.json").read_text(encoding="utf-8"))
                found.append(Version(name, number, place, hashlib.sha256(text).hexdigest(), str(kept.get("note", "")),
                                     str(kept.get("saved_at", ""))))
            except (OSError, ValueError, AttributeError):
                continue  # (Half written or damaged: not offered, and its number isn't used again.)
        return found

    def find(self, name: str, number: int | None = None) -> Version:
        """A version, the newest one by default."""
        versions = self.versions(name)
        for version in reversed(versions):
            if number is None or version.number == number:
                return version
        raise ScriptProblem(f"There is no agent script {name!r}" + (f" version {number}" if number is not None and versions else "")
                            + ". list_scripts names them.")

    def save(self, name: str, source: str, note: str = "") -> Version:
        """Keep ``source`` as the next version of ``name``."""
        if not NAME.fullmatch(name):
            raise ScriptProblem("Give a name of lower-case letters, digits and _, starting with a letter, at most 40 long.")
        if name == EXAMPLE or DEVICES.fullmatch(name):
            raise ScriptProblem(f"{name} can't be used here: give another name.")
        data = source.encode("utf-8", "replace")
        if not source.strip() or len(data) > MOST_BYTES:
            raise ScriptProblem(f"A script has 1 to {MOST_BYTES:,} bytes; this one has {len(data):,}.")
        if name not in (names := self.names()) and len(names) >= MOST_NAMES:
            raise ScriptProblem(f"There are {MOST_NAMES} scripts already: save this as a new version of one.")
        try:
            return self._save(name, data, note[:NOTE_LENGTH])
        except OSError as error:
            raise ScriptProblem(f"The script couldn't be saved: {error.strerror or type(error).__name__}.") from error

    def _save(self, name: str, data: bytes, note: str) -> Version:
        place = self.folder / name
        place.mkdir(parents=True, exist_ok=True)
        numbers = [int(item.name) for item in place.iterdir() if item.name.isascii() and item.name.isdigit()]
        if len(numbers) >= MOST_VERSIONS:
            raise ScriptProblem(f"{name} has {MOST_VERSIONS} versions already: use another name.")
        folder = place / str(max(numbers, default=0) + 1)
        folder.mkdir()  # (Fails if another server made it meanwhile: never written over.)
        saved = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (folder / f"{name}.py").write_bytes(data)
        (folder / "note.json").write_text(json.dumps({"note": note, "saved_at": saved}), encoding="utf-8")
        return Version(name, int(folder.name), folder, hashlib.sha256(data).hexdigest(), note, saved)

"""Each copy or move's record: what HeLab was asked to do and how far it got.

One JSON file per task in ``<app folder>/archive/<id>.json``, written before anything is touched and after each
step, always whole (a temporary name, ``fsync``, then a rename), with the run's index beside it
(``<id>.manifest.json``) once every file is verified. The helper writes it while a task runs; the app reads the
folder and removes a record only when the user does. A crash, an unplugged drive or Cancel leaves the record at
its last step, so the task can be resumed or its unfinished copy discarded. Standard library only.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
import json
import logging
import os
import re
import time
from typing import Any, Literal
import uuid

from helab.archive.manifest import Manifest

FOLDER = "archive"
VERSION = 1
Kind = Literal["copy", "move", "pack"]
# started: files are being copied to the staging folder; copied: every file is there; verified: each was read
# back and matches; placed: the copy has its name; discarded: the user gave the unfinished copy up.
Step = Literal["started", "copied", "verified", "placed", "discarded"]
STEPS: tuple[str, ...] = ("started", "copied", "verified", "placed", "discarded")
_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Record:
    """One task. Paths are this computer's; times are seconds since the epoch."""
    id: str
    kind: Kind
    source: str
    target: str
    step: Step = "started"
    created_at: float = 0.0
    updated_at: float = 0.0
    files: int = 0
    bytes: int = 0
    content_id: str = ""
    verified_at: float = 0.0
    # Whether every file was read back past the OS's file cache (``diskio``), and every date kept exactly.
    from_disk: bool = False
    dates_exact: bool = True
    # What a later check found different besides the files' contents, which it read whole: dates changed and files added
    # (``shots_added``: raw or TXY files among them).
    drift: str = ""
    dates_changed: bool = False
    dates_coarse: bool = False  # Its drive rounded dates by more than ``transfer.DATE_CLOSE_NS``: not the shots' times any more.
    shots_added: bool = False
    skipped: int = 0  # System files (``manifest.SYSTEM_FILES``) left out.
    # A pack's: its choices (``compression`` as ``methods.Compression`` writes it, ``kinds`` as ``packing.KINDS``),
    # the zip's size, and how many files the kinds left out (then the zip isn't a copy of the whole folder).
    options: dict[str, Any] = field(default_factory=dict)
    packed_bytes: int = 0
    left_out: int = 0
    # Its cached data, for a copy or a move whose copy has its name: when HeLab pointed it at the copy (0: not done), and
    # what there is to say about it (why it stayed, which constants no longer apply).
    cache_at: float = 0.0
    cache_note: str = ""
    original: str = ""  # Where the original is since the user marked it deletable ("": still ``source``).
    error: str = ""  # Why it last stopped.
    version: int = VERSION
    extra: dict[str, Any] = field(default_factory=dict)  # Fields a newer HeLab wrote, kept as they are.

    @property
    def unfinished(self) -> bool:
        return self.step in ("started", "copied", "verified")

    @property
    def counts(self) -> bool:
        """Whether, when last checked, it was a finished copy of the whole run with the same shots at the same times: only
        such a copy counts before an original can be marked deletable (``transfer.mark`` checks again)."""
        return self.step == "placed" and not (self.left_out or self.error or self.dates_changed or self.dates_coarse
                                                or self.shots_added)


def new(kind: Kind, source: str, target: str, options: dict[str, Any] | None = None) -> Record:
    now = time.time()
    return Record(uuid.uuid4().hex, kind, source, target, created_at=now, updated_at=now, options=dict(options or {}))


def folder(app_dir: str) -> str:
    return os.path.join(app_dir, FOLDER)


def _path(app_dir: str, task: str, suffix: str = ".json") -> str:
    if not _ID.fullmatch(task):
        raise ValueError(f"Not a task's id: {task!r}")
    return os.path.join(folder(app_dir), task + suffix)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{uuid.uuid4().hex}.tmp"  # (Its own: the app and a helper may write one record at once.)
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        for left in range(20, -1, -1):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:  # (Windows, while somebody reads the record: a moment later it goes.)
                if os.name != "nt" or not left:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise
    if os.name != "nt":  # (Windows can't open a folder to sync it; the rename lasts there.)
        try:
            descriptor = os.open(os.path.dirname(path), os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        except OSError:
            pass
        finally:
            os.close(descriptor)


def save(app_dir: str, record: Record, **changes: Any) -> Record:
    """Write ``record`` with ``changes`` and its new ``updated_at``; what was written."""
    record = replace(record, updated_at=time.time(), **changes)
    value = asdict(record)
    extra = value.pop("extra")
    _write(_path(app_dir, record.id), json.dumps({"helab": "archive-task", **extra, **value}, indent=1) + "\n")
    return record


def parse_fields(value: dict[str, Any]) -> Record:
    """A record from its fields as a dict (``dataclasses.asdict``'s, as the helper's events carry them)."""
    extra = value.get("extra") or {}
    return parse(json.dumps({"helab": "archive-task", **extra, **{key: item for key, item in value.items()
                                                                  if key != "extra"}}))


def parse(text: str) -> Record:
    value = json.loads(text)
    if not isinstance(value, dict) or value.pop("helab", None) != "archive-task" or value.get("version") != VERSION:
        raise ValueError("not a task record this HeLab can read")
    names = {item.name for item in fields(Record)} - {"extra"}
    record = Record(**{key: found for key, found in value.items() if key in names},
                    extra={key: found for key, found in value.items() if key not in names})
    if (not _ID.fullmatch(record.id) or record.kind not in ("copy", "move", "pack") or record.step not in STEPS
            or not (isinstance(record.source, str) and isinstance(record.target, str))
            or not all(type(number) in (int, float) for number in (record.created_at, record.updated_at, record.files,
                                                                   record.bytes, record.verified_at,
                                                                       record.packed_bytes, record.left_out,
                                                                   record.cache_at))
                or not isinstance(record.options, dict)):
        raise ValueError("not a task record this HeLab can read")
    return record


def load(app_dir: str, task: str) -> Record:
    with open(_path(app_dir, task), encoding="utf-8") as stream:
        return parse(stream.read())


def load_all(app_dir: str) -> list[Record]:
    """Every readable record, newest first. One that can't be read stays where it is and is logged."""
    try:
        names = os.listdir(folder(app_dir))
    except OSError:
        return []
    found: list[Record] = []
    for name in names:
        task, suffix = os.path.splitext(name)
        if suffix != ".json" or not _ID.fullmatch(task):
            continue
        try:
            found.append(load(app_dir, task))
        except (OSError, ValueError, TypeError) as exc:
            logging.warning("Copy record %s can't be read: %s", name, exc)
    return sorted(found, key=lambda record: record.created_at, reverse=True)


def forget(app_dir: str, task: str) -> None:
    """Remove a task's record and index: HeLab's own files only, never the data."""
    for suffix in (".json", ".manifest.json"):
        try:
            os.remove(_path(app_dir, task, suffix))
        except FileNotFoundError:
            pass
    try:
        for name in os.listdir(folder(app_dir)):  # (What a helper killed as it wrote one left.)
            if name.startswith(f"{task}.") and name.endswith(".tmp"):
                os.remove(os.path.join(folder(app_dir), name))
    except OSError:
        pass


def save_manifest(app_dir: str, task: str, manifest: Manifest) -> None:
    _write(_path(app_dir, task, ".manifest.json"), manifest.to_json())


def load_manifest(app_dir: str, task: str) -> Manifest:
    with open(_path(app_dir, task, ".manifest.json"), encoding="utf-8") as stream:
        return Manifest.from_json(stream.read())

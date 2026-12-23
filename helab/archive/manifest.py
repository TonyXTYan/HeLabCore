"""A run folder's index: every file with its size, date and SHA-256 (``roadmaps/archives.md`` §1).

``content_id`` is the hash of the sorted (relative path, size, SHA-256) list, so two copies of a run have the
same one whatever holds them and whatever their dates; a file's date (``mtime_ns``) is kept beside it, since a
raw file's date is its shot's time. Standard library only.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any, Iterable
import unicodedata

from helab.utils import file_kinds

VERSION = 1
MANIFEST_NAME = "helab-manifest.json"
# Files a computer's own file manager keeps in a folder: never part of a run, and Finder rewrites its own while
# someone looks at the folder. Not copied, not counted, said when there were any.
SYSTEM_FILES = frozenset({".ds_store", "._.ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini"})


class ManifestError(ValueError):
    """An index that can't be read, or isn't one."""


def system_file(name: str) -> bool:
    return name.lower() in SYSTEM_FILES


def same_name(name: str) -> str:
    """``name`` as compared between drives: macOS and Windows may spell an accent in two ways."""
    return unicodedata.normalize("NFC", name)


@dataclass(frozen=True)
class FileEntry:
    """One file: its path inside the folder with ``/`` between names, whatever the OS."""
    name: str
    size: int
    mtime_ns: int
    sha256: str

    @property
    def kind(self) -> str:
        """``raw``, ``txy``, ``helab_txy`` (``file_kinds``; only the folder's own files) or ``other``."""
        matched = file_kinds.match(self.name)
        return matched[0].name if matched else "other"

    @property
    def shot(self) -> int | None:
        matched = file_kinds.match(self.name)
        return matched[1] if matched else None


def content_id(files: Iterable[FileEntry]) -> str:
    digest = hashlib.sha256()
    for name, size, sha256 in sorted((same_name(file.name), file.size, file.sha256) for file in files):
        digest.update(f"{name}\0{size}\0{sha256}\n".encode("utf-8", "surrogatepass"))
    return f"sha256:{digest.hexdigest()}"


@dataclass(frozen=True)
class Manifest:
    """A folder's files (sorted by name) and its subfolders, as one task read them."""
    run_id: str
    created_at: str
    helab_version: str
    origin: str  # The folder's name (never its path: a manifest may travel).
    files: tuple[FileEntry, ...]
    folders: tuple[str, ...] = ()
    left_out: int = 0  # Files of the folder the user chose not to pack: not 0, and it isn't the whole run.

    @property
    def content_id(self) -> str:
        return content_id(self.files)

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files)

    def summary(self) -> dict[str, dict[str, int]]:
        """How many files of each kind, and their bytes."""
        found: dict[str, dict[str, int]] = {}
        for file in self.files:
            entry = found.setdefault(file.kind, {"count": 0, "bytes": 0})
            entry["count"] += 1
            entry["bytes"] += file.size
        return found

    def to_json(self) -> str:
        files = [asdict(file) | {"kind": file.kind} | ({} if file.shot is None else {"shot": file.shot})
                 for file in self.files]
        return json.dumps({"helab": "manifest", "version": VERSION, "run_id": self.run_id,
                           "content_id": self.content_id, "created_at": self.created_at,
                           "made_by": {"helab_version": self.helab_version}, "origin": {"name": self.origin},
                           "summary": {"files": self.summary()}, "folders": list(self.folders), "left_out": self.left_out,
                           "files": files},
                          ensure_ascii=True, indent=1) + "\n"

    @classmethod
    def from_json(cls, text: str | bytes) -> Manifest:
        """The index in ``text``; unknown fields are ignored, another version or a wrong ``content_id`` refused."""
        try:
            value: Any = json.loads(text)
            if not isinstance(value, dict) or value.get("helab") != "manifest":
                raise ManifestError("not a HeLab index")
            if value.get("version") != VERSION:
                raise ManifestError(f"an index of version {value.get('version')}, which this HeLab can't read")
            files = tuple(FileEntry(str(entry["name"]), int(entry["size"]), int(entry["mtime_ns"]),
                                    str(entry["sha256"])) for entry in value["files"])
            manifest = cls(str(value["run_id"]), str(value["created_at"]), str(value["made_by"]["helab_version"]),
                           str(value["origin"]["name"]), files, tuple(str(name) for name in value["folders"]),
                           int(value.get("left_out", 0)))
        except ManifestError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"a damaged index ({type(exc).__name__}: {exc})") from exc
        if manifest.content_id != value.get("content_id"):
            raise ManifestError("a damaged index (its files don't give its content ID)")
        return manifest

"""Archives as folders, for the source calls in ``infra`` (``roadmaps/archives.md`` §6).

``find`` says whether a path is in an archive: ``run_042.zip`` lists as a folder and ``run_042.zip/d1.txt``
reads as a file. A path with no archive's name in it costs nothing; one with costs a stat of the archive, once
per helper (a real folder may be called ``x.zip``). An archive stays open for the helper's life, one request,
and is opened again if it changed when it is listed or stat'ed.

What an archive's folders answer: a folder's (size, date) is the archive's own, so one stat tells whether
anything in it can have changed; a file's is the entry's (``zip_read``). Nothing is written to an archive.
"""
from __future__ import annotations

import errno
import os
import stat
import time
from typing import Any, Iterator, TYPE_CHECKING

from helab.archive.names import is_archive_name, splits

if TYPE_CHECKING:
    from helab.archive.zip_read import MemberFile, ZipArchive

# Files inside an archive that say something about the folder it was made from, not about the archive.
HIDDEN = frozenset({".helab-root"})


class _Open:
    """An archive this helper read, and the file's (size, date) then."""

    def __init__(self, path: str, info: os.stat_result) -> None:
        self.path, self.info = path, info
        self._archive: ZipArchive | None = None

    @property
    def archive(self) -> ZipArchive:
        """Its list of files, read when first needed: a stat of the archive itself doesn't."""
        if self._archive is None:
            from helab.archive.zip_read import ArchiveError, ZipArchive
            try:
                self._archive = ZipArchive(self.path)
            except ArchiveError as exc:
                if not self.settled:
                    raise ArchiveError(f"It may still be being written: try again in a moment. ({exc.strerror})",
                                       self.path) from exc
                raise
        return self._archive

    @property
    def settled(self) -> bool:
        """Whether the archive's file is old enough to be whole, as for any source file. A newer one may be read, since each
        file in it has a checksum, but nothing looks into it unasked."""
        from helab.io_ops import fingerprints
        return abs(time.time() - self.info.st_mtime) >= fingerprints.SETTLE_SECONDS

    def close(self) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None


# By the archive's path; None for a real folder of such a name.
_known: dict[str, _Open | None] = {}


def _look(path: str, fresh: bool) -> _Open | None:
    """The archive at ``path``, or None for a folder. ``fresh``: stat it again, and forget what was read if it
    changed. Its errors (not there, no permission) are the caller's to report, as for any path."""
    held = _known.get(path)
    if path in _known and not fresh:
        return held
    info = os.stat(path)
    if stat.S_ISDIR(info.st_mode):
        found: _Open | None = None
    elif held is not None and (held.info.st_size, held.info.st_mtime_ns) == (info.st_size, info.st_mtime_ns):
        return held
    else:
        found = _Open(path, info)
    if held is not None:
        held.close()
    _known[path] = found
    return found


def find(path: str, fresh: bool = False) -> tuple[_Open, str] | None:
    """The archive ``path`` is in, and its path inside ("" for the archive itself); None for an ordinary path."""
    if ".zip" not in path.lower():  # (Nearly every path: no more than this.)
        return None
    for archive, member in splits(path):
        if (found := _look(archive, fresh)) is not None:
            return found, member
    return None


def close_all() -> None:
    """Close every archive (tests, whose folders go; a helper's end closes them anyway)."""
    for found in _known.values():
        if found is not None:
            found.close()
    _known.clear()


def _hidden(member: str) -> bool:
    return member.rpartition("/")[2] in HIDDEN


def still_written(path: str) -> bool:
    """Whether ``path`` is, or is in, an archive that may still be being copied or packed."""
    found = find(path, fresh=True)
    return found is not None and not found[0].settled


def _result(mode: int, size: int, mtime_ns: int) -> os.stat_result:
    seconds = mtime_ns // 1_000_000_000
    exact = {"st_atime": mtime_ns / 1e9, "st_mtime": mtime_ns / 1e9, "st_ctime": mtime_ns / 1e9,
             "st_atime_ns": mtime_ns, "st_mtime_ns": mtime_ns, "st_ctime_ns": mtime_ns}
    return os.stat_result((mode, 0, 0, 1, 0, 0, size, seconds, seconds, seconds), exact)


def _member_stat(found: _Open, member: str) -> os.stat_result:
    if member:
        archive = found.archive
        file = archive.files.get(member)
        if file is not None and not _hidden(member):
            return _result(stat.S_IFREG | 0o444, file.size, file.mtime_ns)
        if member not in archive.folders:
            code = errno.ENOTDIR if member.rpartition("/")[0] in archive.files else errno.ENOENT
            raise OSError(code, os.strerror(code), f"{found.path}/{member}")
    return _result(stat.S_IFDIR | 0o555, found.info.st_size, found.info.st_mtime_ns)


def stat_path(path: str, follow_symlinks: bool = True) -> os.stat_result:
    """``os.stat``; the archive itself as the folder it reads as."""
    if (found := find(path, fresh=True)) is not None:
        return _member_stat(*found)
    return os.stat(path) if follow_symlinks else os.stat(path, follow_symlinks=False)


def lstat_path(path: str) -> os.stat_result:
    """``os.lstat``: an archive itself is the file it is on the disk, unlike in ``stat_path``."""
    found = find(path)
    return _member_stat(*found) if found is not None and found[1] else os.lstat(path)


def is_dir(path: str) -> bool:
    """``os.path.isdir``, true for an archive and a folder in one."""
    try:
        return stat.S_ISDIR(stat_path(path).st_mode)
    except (OSError, ValueError):
        return False


class ArchiveEntry:
    """An entry of a folder in an archive, as ``os.DirEntry`` has it."""

    def __init__(self, found: _Open, folder: str, name: str, path: str) -> None:
        self.name, self.path = name, path
        self._found, self._member = found, f"{folder}/{name}" if folder else name

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return self._member in self._found.archive.folders

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return self._member in self._found.archive.files

    def is_symlink(self) -> bool:
        return False

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        return _member_stat(self._found, self._member)

    def __fspath__(self) -> str:
        return self.path


class ArchiveListing:
    """``os.scandir`` of a folder in an archive (or of the archive)."""

    def __init__(self, path: str, found: _Open, member: str) -> None:
        names = found.archive.folders.get(member)
        if names is None:
            _member_stat(found, member)  # (Not there: said as for any path.)
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), path)
        self._entries = iter([ArchiveEntry(found, member, name, os.path.join(path, name)) for name in names
                              if name not in HIDDEN])

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        return next(self._entries)

    def __enter__(self) -> ArchiveListing:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        pass


def scandir(path: str) -> Any:
    """``os.scandir(path)``, or an archive's entries (typed as its iterator of ``os.DirEntry``)."""
    found = find(path, fresh=True)
    return os.scandir(path) if found is None else ArchiveListing(path, *found)


def entry_is_dir(entry: os.DirEntry[str]) -> bool:
    """Whether a listed entry opens as a folder: a folder, or an archive's file (by its name alone, no call)."""
    if entry.is_dir(follow_symlinks=False):
        return True
    return (is_archive_name(entry.name) and not isinstance(entry, ArchiveEntry)
            and entry.is_file(follow_symlinks=False))


class SourceFile:
    """A source file open for reading, on a disk or in an archive, with its (size, date) as ``stat`` has them."""

    def __init__(self, path: str) -> None:
        found = find(path)
        self._member: MemberFile | None = None
        if found is not None and found[1]:
            _member_stat(*found)  # (What isn't shown isn't read either.)
            self._member = found[0].archive.open(found[1])
        self._stream: Any = open(path, "rb") if self._member is None else self._member

    def read(self, size: int = -1) -> bytes:
        data: bytes = self._stream.read(size)
        return data

    def stat(self) -> os.stat_result:
        """The open file's now (in an archive, the entry's, which can't change while it is open)."""
        if self._member is not None:
            return _result(stat.S_IFREG | 0o444, self._member.member.size, self._member.member.mtime_ns)
        return os.fstat(self._stream.fileno())

    def __enter__(self) -> SourceFile:
        return self

    def __exit__(self, *_: object) -> None:
        self._stream.close()


def refuse_writing(path: str, what: str) -> None:
    """Nothing is ever written into an archive: raise for a ``path`` in one."""
    if find(path) is not None:
        raise PermissionError(errno.EROFS, f"{what}: HeLab only reads archives", path)



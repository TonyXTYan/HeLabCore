"""A zip read as a folder (``roadmaps/archives.md`` §6): its files' names, sizes and dates, and their bytes.

**Dates.** A raw file's date is its shot's time and part of every fingerprint, and a zip's own dates are 2 s
apart in the packing computer's local time. So a file's date is, first found first: the zip's HeLab index's
(``helab-manifest.json``, exact; also a run's inside it), the NTFS field Windows tools and 7-Zip add (100 ns), the Unix field macOS and
Linux tools add (1 s), and only then the zip's own, read in this computer's time zone.

**Bytes.** Store, Deflate, bzip2 and LZMA by ``zipfile``; Zstandard by it from Python 3.14, else by the
``zstandard`` package. Each read ends with zip's CRC-32: a damaged file fails to read, it never reads wrong.
Nothing is ever written to an archive. No Qt.
"""
from __future__ import annotations

from dataclasses import dataclass
import errno
import io
import lzma
import os
import stat
import struct
import sys
import threading
import time
from typing import Any, BinaryIO
import zipfile
import zlib

from helab.archive.manifest import MANIFEST_NAME, Manifest, ManifestError
from helab.archive.names import usable_part
from helab.utils import file_kinds

ZSTANDARD = 93  # zip's number for it.
BUFFER = 256 * 1024  # Read ahead, so small files next to each other take one read of a share, not one each.
MANIFEST_MAX = 256 * 1024 * 1024
# What decompressing damaged bytes raises (bzip2 raises a plain OSError).
_DAMAGE: tuple[type[Exception], ...] = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, ValueError)
if sys.version_info >= (3, 14):
    try:
        from compression.zstd import ZstdError
    except ImportError:  # (A Python built without it.)
        pass
    else:
        _DAMAGE += (ZstdError,)
_NTFS, _UNIX_TIME = 0x000A, 0x5455
_FILETIME_1970 = 116_444_736_000_000_000  # 1970-01-01 in Windows' 100 ns since 1601.


class ArchiveError(OSError):
    """An archive, or a file in it, that can't be read; ``filename`` says which."""

    def __init__(self, message: str, path: str) -> None:
        super().__init__(errno.EIO, message, path)


@dataclass(frozen=True)
class Member:
    """One file in an archive."""
    info: zipfile.ZipInfo
    size: int
    mtime_ns: int


def _extra_mtime_ns(extra: bytes) -> int | None:
    """The date in a zip entry's extra fields: NTFS's before Unix's; None for neither."""
    unix: int | None = None
    at = 0
    while at + 4 <= len(extra):
        tag, size = struct.unpack_from("<HH", extra, at)
        field = extra[at + 4:at + 4 + size]
        at += 4 + size
        if len(field) < size:
            break
        if tag == _NTFS:
            inner = 4
            while inner + 4 <= len(field):
                attribute, length = struct.unpack_from("<HH", field, inner)
                if attribute == 1 and length >= 8 and inner + 12 <= len(field):
                    filetime = struct.unpack_from("<Q", field, inner + 4)[0]
                    if filetime:
                        return int(filetime - _FILETIME_1970) * 100
                inner += 4 + length
        elif tag == _UNIX_TIME and len(field) >= 5 and field[0] & 1:
            unix = int(struct.unpack_from("<i", field, 1)[0]) * 1_000_000_000
    return unix


def _own_mtime_ns(info: zipfile.ZipInfo) -> int:
    """The zip's own date: 2 s apart, local time (taken as this computer's), no zone."""
    year, month, day, hour, minute, second = info.date_time
    try:
        return int(time.mktime((year, max(1, month), max(1, day), hour, minute, second, 0, 0, -1))) * 1_000_000_000
    except (OverflowError, ValueError):
        return 0


def _name(info: zipfile.ZipInfo) -> tuple[str, bool]:
    """The entry's path with ``/`` between names ("" for the archive itself), and whether every name in it stays inside the
    archive on this computer (``names.usable_part``)."""
    whole = info.orig_filename if "\0" in info.orig_filename else info.filename  # (zipfile cuts a name at a zero byte.)
    parts = [part for part in whole.replace("\\", "/").split("/") if part not in ("", ".")]
    return "/".join(parts), all(map(usable_part, parts))


class _Packed:
    """A part of an open file, read in blocks as it is asked for: a packed file may be larger than memory. Others read the
    same open file meanwhile, so each read is under their lock and seeks first."""

    def __init__(self, file: BinaryIO, lock: Any, start: int, size: int) -> None:
        self._file, self._lock, self._at, self._left = file, lock, start, size

    def read(self, size: int = -1) -> bytes:
        wanted = self._left if size < 0 else min(size, self._left)
        with self._lock:
            self._file.seek(self._at)
            data = self._file.read(wanted)
        if len(data) != wanted:
            raise zipfile.BadZipFile("cut short")
        self._at += wanted
        self._left -= wanted
        return data


class _ZstdFile(io.RawIOBase):
    """A Zstandard entry's bytes, for the Pythons whose ``zipfile`` can't read one (before 3.14)."""

    def __init__(self, archive: ZipArchive, info: zipfile.ZipInfo) -> None:
        super().__init__()
        try:
            import zstandard
        except ImportError:
            raise ArchiveError("It is compressed with Zstandard, which this HeLab can't read (the zstandard "
                               "package isn't installed)", archive.path) from None
        self._info, self._crc, self._left = info, 0, info.file_size
        self._errors: tuple[type[BaseException], ...] = (zstandard.ZstdError,)
        packed: Any = archive.packed(info)
        self._stream: Any = zstandard.ZstdDecompressor().stream_reader(packed, read_across_frames=True)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        try:
            data: bytes = self._stream.read(min(len(view), self._left)) if self._left else b""
            if not data and len(view) and (self._left or self._stream.read(1)):
                raise zipfile.BadZipFile("its size isn't the one recorded")
        except self._errors as exc:
            raise zipfile.BadZipFile(str(exc)) from exc
        self._crc = zlib.crc32(data, self._crc)
        self._left -= len(data)
        if not self._left and data and self._crc != self._info.CRC:
            raise zipfile.BadZipFile("Bad CRC-32")
        view[:len(data)] = data
        return len(data)


class MemberFile(io.RawIOBase):
    """A file in an archive, open for reading from its start; every failure is an ``ArchiveError``."""

    def __init__(self, archive: ZipArchive, name: str, member: Member) -> None:
        super().__init__()
        self.path, self.member = f"{archive.path}/{name}", member
        info = member.info
        self._stream: Any = None
        if info.flag_bits & 0x1:
            raise ArchiveError("It is encrypted, which HeLab can't read", self.path)
        try:
            self._stream = (_ZstdFile(archive, info) if info.compress_type == ZSTANDARD and sys.version_info < (3, 14)
                            else archive.zip.open(info))
        except NotImplementedError:
            raise ArchiveError(f"It is compressed by a method HeLab can't read (zip method {info.compress_type})",
                               self.path) from None
        except (zipfile.BadZipFile, EOFError, RuntimeError, ValueError) as exc:  # (ValueError: a name not in its encoding.)
            raise ArchiveError(f"Damaged in the archive: {exc}", self.path) from exc

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)

    def read(self, size: int | None = -1) -> bytes:
        try:
            data: bytes = self._stream.read(-1 if size is None else size)
            return data
        except _DAMAGE as exc:
            raise ArchiveError(f"Damaged in the archive: {exc or type(exc).__name__}", self.path) from exc
        except OSError as exc:
            if isinstance(exc, ArchiveError) or exc.errno is not None:
                raise
            raise ArchiveError(f"Damaged in the archive: {exc}", self.path) from exc  # (bzip2's plain OSError.)

    def readall(self) -> bytes:
        return self.read(-1)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
        super().close()


class ZipArchive:
    """An open zip. ``files`` and ``folders`` by path inside it (``/`` between names; "" is its top)."""

    def __init__(self, path: str, stream: BinaryIO | None = None) -> None:
        self.path = path
        self._file: BinaryIO = open(path, "rb", buffering=BUFFER) if stream is None else stream
        try:
            try:
                self.zip = zipfile.ZipFile(self._file)
            except (zipfile.BadZipFile, EOFError, struct.error, UnicodeDecodeError, NotImplementedError,
                    ValueError) as exc:
                raise ArchiveError(f"Not a zip HeLab can read, or cut short: {exc}", path) from exc
            # (zipfile's own, since both move the same open file.)
            self._lock: Any = getattr(self.zip, "_lock", None) or threading.RLock()
            self.files: dict[str, Member] = {}
            self.folders: dict[str, list[str]] = {"": []}  # Each folder's own entries' names, as stored.
            self.manifest: Manifest | None = None
            self.manifest_problem = ""
            self._index()
        except BaseException:
            self.close()
            raise

    def _index(self) -> None:
        infos: dict[str, zipfile.ZipInfo] = {}
        # macOS's own zips hold its companion files beside the real ones, under this name. HeLab's hold only the run's.
        companions = "" if MANIFEST_NAME in self.zip.NameToInfo else "__MACOSX"
        for info in self.zip.infolist():
            name, usable = _name(info)
            if not usable:
                # Never joined to a path. A shot isn't left out unsaid, whatever its folder is called.
                if not info.is_dir() and file_kinds.match(name.rpartition("/")[2].partition("\0")[0]):
                    raise ArchiveError(f"It holds {name!r}, a path this computer can't use as one inside the zip, so that shot "
                                       "would be missing. Pack the run again without that name", self.path)
                continue
            if not name or name.partition("/")[0] == companions:
                continue
            if info.is_dir() or info.filename.endswith("\\"):
                self._folder(name)
                continue
            if stat.S_ISLNK(info.external_attr >> 16):
                # (Where it leads isn't in the zip. A linked folder is passed over, as in any folder; a linked shot was one there.)
                if file_kinds.match(name.rpartition("/")[2]):
                    raise ArchiveError(f"It holds {name} as a link to a file elsewhere, not the file, so that shot would be missing. "
                                       "Pack the run again with the files themselves", self.path)
                continue
            if name in infos or name in self.folders:
                raise ArchiveError(f"It holds two entries named {name}: which is the run's isn't known", self.path)
            infos[name] = info
            self._folder(name.rpartition("/")[0]).append(name.rpartition("/")[2])
        if clash := next((name for name in infos if name in self.folders), ""):
            raise ArchiveError(f"It holds a file and a folder both named {clash}", self.path)
        dates = self._dates(infos)
        for name, info in infos.items():
            date = dates.get(name)
            if date is None:
                date = _extra_mtime_ns(info.extra)
            self.files[name] = Member(info, info.file_size, _own_mtime_ns(info) if date is None else date)

    def _folder(self, name: str) -> list[str]:
        """``name``'s entries, made with the folders above it when new (a zip needn't list its folders)."""
        if name not in self.folders:
            above, _, own = name.rpartition("/")
            self._folder(above).append(own)
            self.folders[name] = []
        return self.folders[name]

    def _dates(self, infos: dict[str, zipfile.ZipInfo]) -> dict[str, int]:
        """The indexes' dates, for the files whose size they give too: the zip's own, and those of runs inside it (a zip of the
        run's folder, ``run_042/helab-manifest.json``, or of a day of them). An outer index goes before an inner one."""
        dates: dict[str, int] = {}
        for index in sorted((name for name in infos if name.rpartition("/")[2] == MANIFEST_NAME),
                            key=lambda name: (name.count("/"), name)):
            folder = index[:-len(MANIFEST_NAME)]
            manifest = self._read_index(index, infos[index])
            if not folder:
                self.manifest = manifest
            for file in manifest.files if manifest is not None else ():
                info = infos.get(folder + file.name)
                if info is not None and info.file_size == file.size:
                    dates.setdefault(folder + file.name, file.mtime_ns)
        return dates

    def _read_index(self, name: str, info: zipfile.ZipInfo) -> Manifest | None:
        if info.file_size > MANIFEST_MAX:
            return None
        try:
            with MemberFile(self, name, Member(info, info.file_size, 0)) as stream:
                return Manifest.from_json(stream.read())
        except (ArchiveError, ManifestError) as exc:
            if name == MANIFEST_NAME:
                self.manifest_problem = str(exc)
            return None

    def packed(self, info: zipfile.ZipInfo) -> _Packed:
        """An entry's bytes as stored, still compressed."""
        with self._lock:
            self._file.seek(info.header_offset)
            header = self._file.read(30)
            if len(header) < 30 or header[:4] != b"PK\3\4":
                raise zipfile.BadZipFile("no file where the zip's list says one starts")
            name_size, extra_size = struct.unpack_from("<HH", header, 26)
        return _Packed(self._file, self._lock, info.header_offset + 30 + name_size + extra_size, info.compress_size)

    def open(self, name: str) -> MemberFile:
        member = self.files.get(name)
        if member is None:
            code = errno.EISDIR if name in self.folders else errno.ENOENT
            raise OSError(code, os.strerror(code), f"{self.path}/{name}")
        return MemberFile(self, name, member)

    def close(self) -> None:
        opened = getattr(self, "zip", None)
        if opened is not None:
            opened.close()
        self._file.close()


__all__ = ["ArchiveError", "Member", "MemberFile", "ZipArchive"]

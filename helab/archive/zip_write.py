"""Writing a zip that can be gone on with after a stop (``roadmaps/archives.md`` §2).

``zipfile`` writes one file at a time on one core and can't resume, so HeLab writes the format itself: each
file's header and packed bytes one after another, then the list of them (the central directory). ``Entry`` is all the
list needs about a file; the packer notes each in its journal as it is written, and a resumed pack cuts the zip
after the last one noted and goes on. What is written is an ordinary zip: Zip64 above 4 GB or 65,535
files, UTF-8 names, and each file's date in the NTFS (100 ns) and Unix (1 s) fields beside zip's own (2 s, local
time). Tests read it with ``zipfile``, Info-ZIP, 7-Zip and each system's own tools. Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct
import time
from typing import Any, BinaryIO, Iterable

from helab.archive.methods import BY_CODE

LIMIT = 0xFFFFFFFF
MANY = 0xFFFF
_MADE_BY = 3 << 8 | 63  # Unix (so the mode bits below count), format version 6.3.
_FILE, _FOLDER = 0o100644 << 16, 0o040755 << 16 | 0x10
_UTF8, _LZMA_END = 1 << 11, 1 << 1


@dataclass(frozen=True)
class Entry:
    """A file (or, with a name ending in ``/``, a folder) as the zip holds it. ``wide``: its header has room for
    sizes above 4 GB, since they weren't known when it was written."""
    name: str
    mtime_ns: int
    method: int
    crc: int
    packed: int
    size: int
    offset: int
    wide: bool = False

    @property
    def end(self) -> int:
        """Where the next entry starts."""
        return self.offset + len(header(self)) + self.packed

    def values(self) -> list[Any]:
        return [self.name, self.mtime_ns, self.method, self.crc, self.packed, self.size, self.offset, self.wide]


def _dates(mtime_ns: int) -> tuple[int, int, bytes]:
    """zip's own date and time, and the exact ones' extra fields."""
    seconds = mtime_ns // 1_000_000_000
    try:
        local = time.localtime(seconds)
    except (OverflowError, OSError, ValueError):
        local = time.struct_time((1980, 1, 1, 0, 0, 0, 0, 1, -1))
    if not 1980 <= local.tm_year <= 2107:
        local = time.struct_time((1980, 1, 1, 0, 0, 0, 0, 1, -1))
    day = (local.tm_year - 1980) << 9 | local.tm_mon << 5 | local.tm_mday
    clock = local.tm_hour << 11 | local.tm_min << 5 | min(local.tm_sec, 59) // 2
    extra = b""
    filetime = mtime_ns // 100 + 116_444_736_000_000_000
    if 0 < filetime < 1 << 63:
        extra += struct.pack("<HHIHHQQQ", 0x000A, 32, 0, 1, 24, filetime, filetime, filetime)
    if -1 << 31 <= seconds < 1 << 31:
        extra += struct.pack("<HHBi", 0x5455, 5, 1, seconds)
    return day, clock, extra


def _flags(entry: Entry, name: bytes) -> int:
    return (_UTF8 if len(name) != len(entry.name) else 0) | (_LZMA_END if entry.method == 14 else 0)


def _needs(entry: Entry, zip64: bool) -> int:
    return max(BY_CODE[entry.method].needs, 45 if zip64 else 20)


def header(entry: Entry) -> bytes:
    """What stands before a file's packed bytes."""
    name = entry.name.encode("utf-8")
    day, clock, extra = _dates(entry.mtime_ns)
    sizes = (entry.packed, entry.size)
    if entry.wide:
        extra = struct.pack("<HHQQ", 1, 16, entry.size, entry.packed) + extra
        sizes = (LIMIT, LIMIT)
    return (b"PK\3\4" + struct.pack("<HHHHHIIIHH", _needs(entry, entry.wide), _flags(entry, name), entry.method,
                                    clock, day, entry.crc, *sizes, len(name), len(extra)) + name + extra)


def _listed(entry: Entry) -> bytes:
    name = entry.name.encode("utf-8")
    day, clock, extra = _dates(entry.mtime_ns)
    large = [value for value in (entry.size, entry.packed, entry.offset) if value >= LIMIT]
    if large:
        extra = struct.pack(f"<HH{len(large)}Q", 1, 8 * len(large), *large) + extra
    return (b"PK\1\2" + struct.pack("<HHHHHHIIIHHHHHII", _MADE_BY, _needs(entry, entry.wide or bool(large)),
                                    _flags(entry, name), entry.method, clock, day, entry.crc,
                                    min(entry.packed, LIMIT), min(entry.size, LIMIT), len(name), len(extra), 0, 0, 0,
                                    _FOLDER if entry.name.endswith("/") else _FILE, min(entry.offset, LIMIT))
            + name + extra)


def finish(stream: BinaryIO, entries: Iterable[Entry]) -> None:
    """Write the list of ``entries`` after them, where ``stream`` stands: the zip is then whole."""
    start = stream.tell()
    count = 0
    for entry in entries:
        stream.write(_listed(entry))
        count += 1
    end = stream.tell()
    if count >= MANY or start >= LIMIT or end - start >= LIMIT:
        stream.write(b"PK\6\6" + struct.pack("<QHHIIQQQQ", 44, _MADE_BY, 45, 0, 0, count, count, end - start, start))
        stream.write(b"PK\6\7" + struct.pack("<IQI", 0, end, 1))
    stream.write(b"PK\5\6" + struct.pack("<HHHHIIH", 0, 0, min(count, MANY), min(count, MANY),
                                         min(end - start, LIMIT), min(start, LIMIT), 0))


__all__ = ["Entry", "finish", "header"]

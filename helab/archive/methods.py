"""How a file is compressed inside a zip: the methods HeLab packs with, their levels, and what opens them.

``Compression("deflate", 6)`` is one choice, written ``deflate:6`` in settings and records. ``compress`` packs one
file's bytes; ``Stream`` one read in blocks. Every method is a standard zip one, so the zip isn't HeLab's own
format. ``opens`` is what the app says about each: only what the tests check on each system
(``tests/test_zip_tools.py``) is stated as working. No Qt.
"""
from __future__ import annotations

import bz2
from dataclasses import dataclass
import functools
import lzma
import struct
import sys
from typing import Any
import zlib

STORE, DEFLATE, BZIP2, LZMA, ZSTD = 0, 8, 12, 14, 93


@dataclass(frozen=True)
class Method:
    key: str
    code: int  # The zip format's number.
    label: str
    levels: tuple[int, int] | None  # Fastest to smallest; None: no levels.
    default: int
    needs: int  # The zip version a reader must know, times ten.
    everywhere: bool  # Opens in Windows Explorer and macOS without another program.
    opens: str


_EVERYWHERE = "Opens in Windows Explorer, macOS and 7-Zip."
_NOT_EVERYWHERE = "Needs 7-Zip or HeLab: Windows Explorer and macOS may not open it."
METHODS: dict[str, Method] = {method.key: method for method in (
    Method("store", STORE, "Store (no compression)", None, 0, 20, True, _EVERYWHERE),
    Method("deflate", DEFLATE, "Deflate", (1, 9), 6, 20, True, _EVERYWHERE),
    Method("zstd", ZSTD, "Zstandard", (1, 19), 3, 63, False, _NOT_EVERYWHERE),
    Method("bzip2", BZIP2, "bzip2", (1, 9), 9, 46, False, _NOT_EVERYWHERE),
    Method("lzma", LZMA, "LZMA", (0, 9), 6, 63, False, _NOT_EVERYWHERE),
)}
BY_CODE = {method.code: method for method in METHODS.values()}
# LZMA's dictionary for each level, as xz's presets set it.
_LZMA_DICTIONARY = tuple(size * 1024 for size in (256, 1024, 2048, 4096, 4096, 8192, 8192, 16384, 32768, 65536))


@dataclass(frozen=True)
class Compression:
    """A method and its level (0 for one without levels)."""
    method: str
    level: int = 0

    def __post_init__(self) -> None:
        if self.method not in METHODS:
            raise ValueError(f"Unknown compression method {self.method!r}")
        levels = METHODS[self.method].levels
        if not (levels[0] <= self.level <= levels[1] if levels else self.level == 0):
            raise ValueError(f"{self.method} has no level {self.level}")

    @classmethod
    def parse(cls, text: str) -> Compression:
        """``deflate:6``, ``store``, or a method alone for its usual level."""
        method, _, level = text.partition(":")
        if method not in METHODS:
            raise ValueError(f"Unknown compression method {method!r}")
        return cls(method, int(level) if level else METHODS[method].default)

    @classmethod
    def known(cls, text: str) -> Compression | None:
        """``parse``, or None for one this HeLab doesn't know (a record a newer one wrote)."""
        try:
            return cls.parse(text)
        except ValueError:
            return None

    def __str__(self) -> str:
        return f"{self.method}:{self.level}" if METHODS[self.method].levels else self.method

    @property
    def kind(self) -> Method:
        return METHODS[self.method]

    @property
    def label(self) -> str:
        return f"{self.kind.label} {self.level}" if self.kind.levels else self.kind.label


DEFAULT = Compression("deflate", 6)


@functools.cache
def _zstd() -> Any:
    """Whatever compresses Zstandard here: the ``zstandard`` package, or Python 3.14's own; None for neither."""
    try:
        import zstandard
        return zstandard
    except ImportError:
        pass
    if sys.version_info >= (3, 14):
        import importlib
        try:
            return importlib.import_module("compression.zstd")
        except ImportError:
            pass
    return None


def available(method: str) -> bool:
    return method != "zstd" or _zstd() is not None


class Stream:
    """Compresses one file given in blocks: ``compress`` each, then ``flush``. ``size`` is the file's."""

    def __init__(self, choice: Compression, size: int) -> None:
        self._head = b""
        self._made: Any
        if choice.method == "store":
            self._made = None
        elif choice.method == "deflate":
            self._made = zlib.compressobj(choice.level, zlib.DEFLATED, -15)
        elif choice.method == "bzip2":
            self._made = bz2.BZ2Compressor(choice.level)
        elif choice.method == "lzma":
            # No larger than the file: a dictionary costs a packer ten times its size in memory, a reader once.
            dictionary = max(64 * 1024, min(_LZMA_DICTIONARY[choice.level], size))
            self._head = struct.pack("<BBHBI", 9, 4, 5, (2 * 5 + 0) * 9 + 3, dictionary)
            self._made = lzma.LZMACompressor(lzma.FORMAT_RAW, filters=[
                {"id": lzma.FILTER_LZMA1, "preset": choice.level, "dict_size": dictionary, "lc": 3, "lp": 0, "pb": 2}])
        else:
            module = _zstd()
            if module is None:
                raise ValueError("Zstandard isn't available here (the zstandard package isn't installed)")
            self._made = (module.ZstdCompressor(level=choice.level).compressobj()
                          if module.__name__ == "zstandard" else module.ZstdCompressor(level=choice.level))

    def compress(self, data: bytes) -> bytes:
        head, self._head = self._head, b""
        return head + (data if self._made is None else self._made.compress(data))

    def flush(self) -> bytes:
        head, self._head = self._head, b""
        return head + (b"" if self._made is None else self._made.flush())


def compress(data: bytes, choice: Compression) -> tuple[int, bytes]:
    """``data`` packed, and the method's number: stored as it is when packing wouldn't make it smaller."""
    if choice.method != "store":
        stream = Stream(choice, len(data))
        packed = stream.compress(data) + stream.flush()
        if len(packed) < len(data):
            return choice.kind.code, packed
    return STORE, data


__all__ = ["BY_CODE", "Compression", "DEFAULT", "METHODS", "Method", "Stream", "available", "compress"]

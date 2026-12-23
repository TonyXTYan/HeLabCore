"""Reading a file from its disk rather than from this computer's memory of it.

A read straight after a write is normally answered from the OS's file cache, so it proves nothing about the
disk. ``DiskFile`` asks the OS not to: ``F_NOCACHE`` on macOS, ``FILE_FLAG_NO_BUFFERING`` on Windows, and on
Linux the file's cached pages are dropped first (its writer has called ``fsync``). It is a request: a
network share's server and a drive's own memory may still answer (``roadmaps/archives.md`` §3). ``uncached`` says
whether the OS took it. Standard library only.
"""
from __future__ import annotations

import errno
import io
import mmap
import os
import sys
from typing import Any, BinaryIO

BLOCK = 4 * 1024 * 1024  # A multiple of every disk's sector, as Windows' unbuffered reads need.


def written(stream: BinaryIO) -> None:
    """Send what was written to the disk (``fsync``), so that a later ``DiskFile`` reads the disk."""
    stream.flush()
    os.fsync(stream.fileno())


def rename_new(old: str, new: str) -> None:
    """Rename a file or folder to a name nothing has: ``FileExistsError`` if something does, and it is left alone.

    One step of the OS (macOS ``renamex_np``, Linux ``renameat2``; Windows' rename refuses by itself), since a plain rename
    on macOS and Linux replaces a file, or an empty folder, made there a moment ago. A disk that can't do it (some
    shares) gets a look and then a plain rename: of a folder, that can only ever replace an empty one."""
    if sys.platform == "win32":
        os.rename(old, new)
        return
    import ctypes
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = getattr(library, "renamex_np", None)
        arguments: tuple[Any, ...] = (os.fsencode(old), os.fsencode(new), ctypes.c_uint(4))  # RENAME_EXCL
    else:
        rename = getattr(library, "renameat2", None)
        here = ctypes.c_int(-100)  # AT_FDCWD
        arguments = (here, os.fsencode(old), here, os.fsencode(new), ctypes.c_uint(1))  # RENAME_NOREPLACE
    if rename is not None:
        if rename(*arguments) == 0:
            return
        code = ctypes.get_errno()
        if code not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise OSError(code, os.strerror(code), old, None, new)
    if os.path.lexists(new):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), new)
    if not os.path.isdir(old):
        raise OSError(errno.ENOTSUP, "This disk can't rename a file without the risk of replacing one", old)
    os.rename(old, new)


def no_cache(descriptor: int) -> bool:
    """Ask the OS to read (and write) an open file without its cache, where a flag does that (macOS)."""
    if sys.platform == "darwin":
        import fcntl
        try:
            fcntl.fcntl(descriptor, fcntl.F_NOCACHE, 1)
            return True
        except OSError:
            return False
    return False


class DiskFile(io.RawIOBase):
    """A file open for reading from its disk (the module docstring); seekable, so ``zipfile`` can use it."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.uncached = False
        self._descriptor = -1
        self._handle: Any = None
        self._at = 0
        self._block: mmap.mmap | None = None  # Windows: an aligned block, and which part of the file it holds.
        self._block_at, self._block_size = -1, 0
        if sys.platform == "win32" and self._open_unbuffered(path):
            self.uncached = True
        else:
            self._descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            if sys.platform == "linux":
                try:
                    os.posix_fadvise(self._descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
                    self.uncached = True
                except OSError:
                    pass
            else:
                self.uncached = no_cache(self._descriptor)
        self.size = self._size()

    def _open_unbuffered(self, path: str) -> bool:
        if sys.platform != "win32":
            return False
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        # GENERIC_READ, shared for reading, OPEN_EXISTING, NO_BUFFERING | SEQUENTIAL_SCAN.
        handle = kernel32.CreateFileW(path, 0x80000000, 1, None, 3, 0x20000000 | 0x08000000, None)
        if handle is None or handle == wintypes.HANDLE(-1).value:
            return False  # (Refused by this file system, or not there: the ordinary open says which.)
        self._handle = handle
        self._block = mmap.mmap(-1, BLOCK)  # Page aligned, as an unbuffered read's memory must be.
        return True

    def _size(self) -> int:
        if self._descriptor >= 0:
            return os.fstat(self._descriptor).st_size
        return os.stat(self.path).st_size

    def _fill(self, at: int) -> None:
        """Windows: read the aligned block that holds position ``at``."""
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes
        assert self._block is not None
        start = at - at % BLOCK
        if start == self._block_at:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._block_at = -1
        got = wintypes.DWORD(0)
        moved = kernel32.SetFilePointerEx(wintypes.HANDLE(self._handle), ctypes.c_longlong(start), None, 0)
        memory = (ctypes.c_char * BLOCK).from_buffer(self._block)
        try:
            if not moved or not kernel32.ReadFile(wintypes.HANDLE(self._handle), memory, BLOCK,
                                                  ctypes.byref(got), None):
                error = ctypes.get_last_error()
                if error != 38:  # ERROR_HANDLE_EOF: nothing there.
                    raise OSError(None, ctypes.FormatError(error).strip(), self.path, error)
        finally:
            del memory  # (Its hold on the block, or the block couldn't be closed.)
        self._block_at, self._block_size = start, got.value

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._at = max(0, offset + {os.SEEK_SET: 0, os.SEEK_CUR: self._at, os.SEEK_END: self.size}[whence])
        return self._at

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        if not len(view) or self._at >= self.size:
            return 0
        if self._descriptor >= 0:
            os.lseek(self._descriptor, self._at, os.SEEK_SET)
            data = os.read(self._descriptor, len(view))
        else:
            self._fill(self._at)
            assert self._block is not None
            offset = self._at - self._block_at
            data = self._block[offset:min(self._block_size, offset + len(view))]
        view[:len(data)] = data
        self._at += len(data)
        return len(data)

    def close(self) -> None:
        if not self.closed:
            if self._descriptor >= 0:
                os.close(self._descriptor)
                self._descriptor = -1
            if sys.platform == "win32" and self._handle is not None:
                import ctypes
                from ctypes import wintypes
                ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(self._handle))
                self._handle = None
            if self._block is not None:
                self._block.close()
                self._block = None
        super().close()

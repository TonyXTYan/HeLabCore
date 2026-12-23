"""Locks between HeLab's processes: for a cache move (roadmap S9), a lost cache, one running app and updates.

All live in the per-user app folder, outside every cache folder:

- ``cache.lock``: held exclusively by a move from its check until its old folder is deleted,
  and by every HeLab during startup while it resolves a move record and registers itself.
- ``move.lock``: held by the helper process doing a move step (move, cleanup, abort or
  recovery), which can outlive the HeLab that started it; startup waits for it too.
- ``store.lock``: shared by every opening of the disk cache until its first read, and held by the
  process setting aside a store whose records are lost (``store_aside``).
- ``instances/<pid>.lock``: held by each running HeLab for its whole life.
- ``running.lock``: held by the one HeLab app running on this computer (Q39.1), for its life; a
  second start finds it held and stops. (``helab convert`` doesn't take it.)
- ``update.lock``: held by HeLab's updater (``helab/updates/updater.py``, which has its own copy of
  this lock's code) while it changes the checkout's code and venv, with its token in it. The app
  and ``helab convert`` look at it once they hold their own lock, and stop
  (:func:`update_in_progress`).

They are OS file locks (``flock``; ``msvcrt.locking`` on Windows): exclusive, and released by
the OS when their process ends, so a crashed HeLab never leaves one stuck and no takeover is
needed. Looking whether one is held (:func:`locked_elsewhere`) shares it for an instant. The
files themselves stay. Nothing here starts Qt.
"""
from __future__ import annotations

import contextlib
import os
import sys
import time
from typing import Callable, Iterator

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    import msvcrt
else:
    import fcntl


# Windows locks a byte range, which others then can't read: lock one far past the token.
_LOCK_OFFSET = 1 << 30


if sys.platform == "win32":
    class _Overlapped(ctypes.Structure):
        """Win32's ``OVERLAPPED``: where in the file ``LockFileEx`` locks."""
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t), ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]


def _share(fd: int) -> bool:
    """Take the lock of the file ``fd`` shared, unless someone holds it: false then. Looks share it, so two at once
    don't take each other for a holder; a holder's own lock is exclusive and waits for them (an instant)."""
    if sys.platform == "win32":
        # (``msvcrt.locking`` has no shared lock. The same byte as it locks; fail at once: flag 1.)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LockFileEx.argtypes = [wintypes.HANDLE, *[wintypes.DWORD] * 4, ctypes.c_void_p]
        where = _Overlapped(Offset=_LOCK_OFFSET)
        return bool(kernel.LockFileEx(msvcrt.get_osfhandle(fd), 1, 0, 1, 0, ctypes.byref(where)))
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return False
        return True


def _unshare(fd: int) -> None:
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, *[wintypes.DWORD] * 3, ctypes.c_void_p]
        where = _Overlapped(Offset=_LOCK_OFFSET)
        kernel.UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(where))
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    def __init__(self, path: str) -> None:
        self.path = path
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def try_lock(self, token: str = "") -> bool:
        """Take it if no process (this one included, through another ``FileLock``) holds it, and
        write ``token`` in it: who holds it, for others to check (:func:`read_token`)."""
        if self._fd is not None:
            return True
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if sys.platform == "win32":
                os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, token.encode())
            os.fsync(fd)
        except OSError:
            self.unlock()
            return False
        return True

    def unlock(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if sys.platform == "win32":
                os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextlib.contextmanager
def shared(path: str, seconds: float) -> Iterator[bool]:
    """Hold the lock at ``path`` shared: with others that share it, never beside a ``FileLock``'s holder. Whether it
    was got within ``seconds``."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + seconds
        while not (held := _share(fd)) and time.monotonic() < deadline:
            time.sleep(0.02)
        try:
            yield held
        finally:
            if held:
                _unshare(fd)
    finally:
        os.close(fd)


def locked_elsewhere(path: str) -> bool:
    """Whether another process (or another lock in this one) holds the lock at ``path``. Another look at the same
    instant doesn't count, and the file is neither made nor changed (its token stays)."""
    try:
        fd = os.open(path, os.O_RDONLY)  # (Read only: one left by a HeLab run as root can't be written.)
    except FileNotFoundError:
        return False
    try:
        if not _share(fd):
            return True
        _unshare(fd)
        return False
    finally:
        os.close(fd)


def read_token(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except OSError:
        return ""


def held_with(path: str, token: str) -> bool:
    """Whether a live process holds the lock at ``path`` with ``token`` written in it: a move
    helper checks this, so it acts only while the HeLab that asked for it still holds the cache."""
    return bool(token) and locked_elsewhere(path) and read_token(path) == token


UPDATE_LOCK = "update.lock"
# The updater starts the new HeLab with its token here; the lock holds the same one.
UPDATE_TOKEN_ENV = "HELAB_UPDATE_TOKEN"


def update_in_progress(app_dir: str) -> bool:
    """Whether HeLab's updater is changing this HeLab's code or venv now (it holds ``update.lock``),
    and this process isn't the start that update makes itself (``HELAB_UPDATE_TOKEN`` is the token
    written in the lock).

    The order makes it certain: a starting HeLab takes its own lock first (``running.lock``; a
    ``helab convert`` its ``instances/<pid>.lock``) and looks here second, while the updater takes
    ``update.lock`` first and waits for those locks to be free second. Whichever comes later sees
    the other, so no HeLab starts inside an update. Looking at a free lock shares it for an instant
    (the updater tries for a few seconds; other looks aren't stopped)."""
    path = os.path.join(app_dir, UPDATE_LOCK)
    if not locked_elsewhere(path):
        return False
    token = os.environ.get(UPDATE_TOKEN_ENV, "")
    return not (token and read_token(path) == token)


def cache_lock(app_dir: str) -> FileLock:
    return FileLock(os.path.join(app_dir, "cache.lock"))


def move_lock(app_dir: str) -> FileLock:
    return FileLock(os.path.join(app_dir, "move.lock"))


def instances_dir(app_dir: str) -> str:
    return os.path.join(app_dir, "instances")


def instance_lock(app_dir: str) -> FileLock:
    return FileLock(os.path.join(instances_dir(app_dir), f"{os.getpid()}.lock"))


def take_running(app_dir: str) -> tuple[FileLock | None, str]:
    """This app's claim to be the one HeLab running on this computer (Q39.1), to hold for its life;
    or None and the running one's pid as it wrote it ("" if unknown). One that ended, crashed
    included, holds nothing, whatever pid its file still names."""
    lock = FileLock(os.path.join(app_dir, "running.lock"))
    if lock.try_lock(str(os.getpid())):
        return lock, ""
    return None, read_token(lock.path)


def other_instances(app_dir: str) -> list[int]:
    """Pids of other running HeLabs; the files of ones that ended are removed on the way."""
    pids: list[int] = []
    try:
        names = os.listdir(instances_dir(app_dir))
    except FileNotFoundError:
        return []
    for name in names:
        if not name.endswith(".lock") or name == f"{os.getpid()}.lock":
            continue
        path = os.path.join(instances_dir(app_dir), name)
        probe = FileLock(path)
        try:
            free = probe.try_lock()
        except OSError:
            # Another account's (a HeLab run with sudo): not writable here, so only looked at. One that ended is
            # removed all the same: that takes the folder's permission, which is this account's.
            try:
                free = not locked_elsewhere(path)
            except OSError:
                free = False
        if not free:
            pids.append(int(name[:-5]) if name[:-5].isdigit() else -1)
            continue
        try:
            os.remove(path)  # Its HeLab has ended.
        except OSError:
            pass
        finally:
            probe.unlock()
    return pids


def startup(app_dir: str, run_recovery: Callable[[str], str], wait: Callable[[], None]) -> tuple[str, FileLock]:
    """Before any cache is opened: wait out a move in another HeLab (or its still-running
    helper), resolve a leftover move record (``run_recovery``, given this startup's lock token
    for its helper), and register this instance. Returns what recovery repaired ("" if
    nothing) and this instance's lock, held for the app's life."""
    lock = cache_lock(app_dir)
    token = f"startup-{os.getpid()}-{os.urandom(8).hex()}"
    while True:
        if lock.try_lock(token):
            if not locked_elsewhere(move_lock(app_dir).path):
                break
            lock.unlock()
        wait()  # "Another HeLab is moving the cache…"
    try:
        message = run_recovery(token)
        instance = instance_lock(app_dir)
        instance.try_lock()
    finally:
        lock.unlock()
    return message, instance


def lock_for_move(app_dir: str, token: str) -> tuple[FileLock | None, str]:
    """``cache.lock`` for a move (holding ``token``, its move id), or why not: a HeLab converter
    (``helab convert``) is running, or another HeLab is starting or moving the cache."""
    lock = cache_lock(app_dir)
    if not lock.try_lock(token):
        return None, "Another HeLab is starting or moving the cache. Try again in a moment."
    if locked_elsewhere(move_lock(app_dir).path):
        lock.unlock()
        return None, "The previous cache move is still finishing. Try again in a moment."
    others = other_instances(app_dir)
    if others:
        lock.unlock()
        count = len(others)
        # Only ``helab convert`` and a headless session (``helab.headless``; until 5 min after its last run) can hold
        # an instance lock beside this app now: one app per computer (Q39.1, Q43.4).
        return None, (f"A HeLab converter (helab convert) or an analysis without a window is running ({count}). Stop it "
                      "before moving the cache.")
    return lock, ""

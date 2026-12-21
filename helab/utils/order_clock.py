"""``stamp()``: ``time.monotonic()``, but strictly increasing within the process.

The folder cache orders its own events by when they happened: a job created before a clear is stale
(``job.created < cleared_at``), a pending save added after an inventory was asked for is kept. On
Windows before Python 3.13, ``time.monotonic()`` is ``GetTickCount64``, which moves in 15.6 ms
ticks, so two events a few milliseconds apart got the same time and their order was lost: a late
result restored a badge that a clear had just removed (17 tests failed on Windows with Python 3.12
only). Python 3.13 reads ``QueryPerformanceCounter`` instead; Linux and macOS were always fine.

``stamp()`` is ``time.monotonic()`` unless that would not move forward, when it is the next float
after the last stamp: still that clock to well under a microsecond, so durations measured against
``time.monotonic()`` are unchanged, and two stamps taken one after the other are never equal.

``wall_stamp()`` is the same for ``time.time()``, which moved in the same 15.6 ms steps on Windows before
Python 3.13 (``GetSystemTimeAsFileTime``; 3.13 reads ``GetSystemTimePreciseAsFileTime``). It dates what
the disk cache store compares across processes and sessions, such as when the app set the disk budget:
a budget set again to replace one is then always the later (``FolderCache.restore_budget``).
"""
from __future__ import annotations

import math
import threading
import time

_lock = threading.Lock()
_last = -math.inf
_last_wall = -math.inf


def stamp() -> float:
    """``time.monotonic()``, but later than every earlier stamp of this process."""
    global _last
    with _lock:
        now = time.monotonic()
        if now <= _last:
            now = math.nextafter(_last, math.inf)
        _last = now
        return now


def wall_stamp() -> float:
    """``time.time()``, but later than every earlier wall stamp of this process."""
    global _last_wall
    with _lock:
        now = time.time()
        if now <= _last_wall:
            now = math.nextafter(_last_wall, math.inf)
        _last_wall = now
        return now

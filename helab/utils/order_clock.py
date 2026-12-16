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
"""
from __future__ import annotations

import math
import threading
import time

_lock = threading.Lock()
_last = -math.inf


def stamp() -> float:
    """``time.monotonic()``, but later than every earlier stamp of this process."""
    global _last
    with _lock:
        now = time.monotonic()
        if now <= _last:
            now = math.nextafter(_last, math.inf)
        _last = now
        return now

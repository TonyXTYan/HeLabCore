"""How the calling process and the two child processes talk: one JSON object a line, over the child's own
standard streams.

The child's real standard output carries nothing else: ``child_streams`` keeps it for the protocol and points
everything that would print there (Python's ``print``, a C library's) at standard error, which the caller keeps
the end of for a crash's report. Standard library only.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import sys
import threading
from typing import Any, BinaryIO, Iterator, Mapping


def child_streams() -> tuple[BinaryIO, BinaryIO]:
    """In a child, before anything prints: (requests, answers). Standard output becomes standard error for
    everything else from now on."""
    # (By number: a windowed packaged app has no ``sys.stdin``, but the pipes it was given are there.)
    requests = os.fdopen(os.dup(0), "rb")
    answers = os.fdopen(os.dup(1), "wb")
    # (Nothing else may look at the stream the requests come on: on Windows a library that asks what standard input is as
    # it loads, as Fortran's does, would wait for the thread that reads it.)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        ctypes.windll.kernel32.SetStdHandle(-10, ctypes.c_void_p(msvcrt.get_osfhandle(0)))
    sys.stdout.flush() if sys.stdout is not None else None
    os.dup2(2, 1)
    if sys.stdout is None:
        sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="backslashreplace", closefd=False)
    if sys.stderr is None:
        sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="backslashreplace", closefd=False)
    return requests, answers


def send(stream: BinaryIO, message: Mapping[str, Any]) -> None:
    """One message."""
    stream.write(json.dumps(message, ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n")
    stream.flush()


def messages(stream: BinaryIO) -> Iterator[dict[str, Any]]:
    """The messages that arrive, in a child process. When the other side closes the stream, or ends in any way, the
    process ends at once, whatever it is doing, and what it started with it: a script that never returns must not outlive
    the program that would stop it. Listening starts with this call, so make it before anything loads a script."""
    arrived: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def listen() -> None:
        try:
            for line in iter(stream.readline, b""):
                if line.strip():
                    arrived.put(json.loads(line))
        finally:
            end_now()
    threading.Thread(target=listen, name="HeadlessCaller", daemon=True).start()
    return iter(arrived.get, None)


def end_now() -> None:
    """End this process, and on Linux and macOS its group where it leads one (Windows' job lets it start none)."""
    if sys.platform != "win32" and os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGKILL)
    os._exit(0)

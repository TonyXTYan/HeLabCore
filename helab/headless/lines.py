"""How the calling process and the two child processes talk: one JSON object a line, over the child's own
standard streams.

The child's real standard output carries nothing else: ``child_streams`` keeps it for the protocol and points
everything that would print there (Python's ``print``, a C library's) at standard error, which the caller keeps
the end of for a crash's report. Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, BinaryIO, Iterator, Mapping


def child_streams() -> tuple[BinaryIO, BinaryIO]:
    """In a child, before anything prints: (requests, answers). Standard output becomes standard error for
    everything else from now on."""
    # (By number: a windowed packaged app has no ``sys.stdin``, but the pipes it was given are there.)
    requests = os.fdopen(os.dup(0), "rb")
    answers = os.fdopen(os.dup(1), "wb")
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
    """The messages that arrive, until the other side closes the stream."""
    for line in iter(stream.readline, b""):
        if line.strip():
            yield json.loads(line)

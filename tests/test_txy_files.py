"""TXY files as the converter writes them, and as interrupted or foreign writes leave them.

A TXY file is rows of three comma-separated numbers (t, x, y). A load reads every settled file
(``helab/io_ops/loading.py``): rows with fewer numbers are dropped and their shot is marked
problematic; a file with longer rows or text can't be read and is counted as failed; either way
the folder's other shots load. A file must never load with its columns shifted.
"""
from __future__ import annotations

import os
from pathlib import Path
import time
import uuid
from typing import Any

import numpy as np
import pandas as pd
import pytest

from helab.io_ops import infra
from helab.io_ops.loading import load

GOOD = b"0.1,0.002,0.003\n0.2,0.004,0.005\n"
GOOD_ROWS = [[0.1, 0.002, 0.003], [0.2, 0.004, 0.005]]


def txy(folder: Path, shot: int, content: bytes) -> str:
    file = folder / f"d_txy_forc{shot}.txt"
    file.write_bytes(content)
    when = time.time() - 60  # Settled.
    os.utime(file, (when, when))
    return str(file)


def rows(filename: str) -> list[list[float]]:
    frame = infra._read_txy_file(filename, "test")
    return [[float(value) for value in row] for row in frame.to_numpy()]


@pytest.mark.parametrize("content", [
    GOOD,
    b"0.1,0.002,0.003\n0.2,0.004,0.005",  # No newline at the end.
    b"0.1,0.002,0.003\r\n0.2,0.004,0.005\r\n",  # Windows line ends.
    b"0.1,0.002,0.003\n\n0.2,0.004,0.005\n",  # A blank line.
    b"\n0.1,0.002,0.003\n0.2,0.004,0.005\n",  # A blank first line.
    b"\xef\xbb\xbf0.1,0.002,0.003\n0.2,0.004,0.005\n",  # A byte-order mark.
    b"0.1, 0.002, 0.003\n0.2, 0.004, 0.005\n",  # Spaces after the commas.
    b"1.0E-01,2.0e-03,3e-3\n2e-1,4.0E-03,5.0e-03\n",  # Exponents.
    b"0.1,0.002,0.003\r0.2,0.004,0.005\r",  # Old Mac line ends.
], ids=["plain", "no final newline", "crlf", "blank line", "blank first line", "bom", "spaces", "exponents",
        "cr"])
def test_the_converters_files_read_the_same(tmp_path: Path, content: bytes) -> None:
    assert rows(txy(tmp_path, 1, content)) == GOOD_ROWS


def test_an_empty_file_is_a_shot_with_no_events(tmp_path: Path) -> None:
    assert rows(txy(tmp_path, 1, b"")) == []


def test_negative_numbers_read_as_they_are(tmp_path: Path) -> None:
    assert rows(txy(tmp_path, 1, b"0.1,-0.002,-0.003\n")) == [[0.1, -0.002, -0.003]]


@pytest.mark.parametrize("content", [
    b"0.1,0.002,0.003,1\n0.2,0.004,0.005,2\n",  # Four numbers a row: pandas would shift them.
    b"0.1,0.002,0.003\n0.2,0.004,0.005,9\n",  # A later row with four.
    b"t,x,y\n0.1,0.002,0.003\n",  # A header.
], ids=["four columns", "a longer row", "header"])
def test_a_file_with_longer_rows_or_text_is_unreadable(tmp_path: Path, content: bytes) -> None:
    with pytest.raises((ValueError, pd.errors.ParserError)):
        infra._read_txy_file(txy(tmp_path, 1, content), "test")


def loaded(folder: Path, tmp_path: Path) -> tuple[dict[int, np.ndarray[Any, Any]], dict[str, Any]]:
    """Load ``folder`` with no disk cache: each shot's events, and the ``loaded`` event."""
    output = tmp_path / f"out-{uuid.uuid4().hex}"
    output.mkdir()
    events: list[Any] = []
    load(str(folder), str(output), events.append, {})
    shots = {event["shot"]: np.load(event["artifact"]) for event in events if event["kind"] == "shot"}
    return shots, next(event for event in events if event["kind"] == "loaded")


@pytest.mark.parametrize("content", [
    b"0.1,0.002,0.003,1\n0.2,0.004,0.005,2\n",
    b"0.1,0.002,0.003\n0.2,0.004,0.005,9\n",
    b"t,x,y\n0.1,0.002,0.003\n",
], ids=["four columns", "a longer row", "header"])
def test_an_unreadable_file_fails_alone(tmp_path: Path, content: bytes) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    txy(folder, 1, GOOD)
    txy(folder, 2, content)
    txy(folder, 3, GOOD)
    shots, done = loaded(folder, tmp_path)
    assert sorted(shots) == [1, 3] and shots[1].tolist() == GOOD_ROWS
    assert done["failed_files"] == 1 and done["problematic"] == [2] and done["total_files"] == 3


@pytest.mark.parametrize("content", [
    GOOD + b"0.3,0.006",  # A last row cut short.
    GOOD + b"\x00\x00\x00\x00",  # Zeros after an interrupted write.
    GOOD + b"0.3,nan,0.007\n",
    b"0.3,0.006\n" + GOOD,  # A short first row.
], ids=["cut short", "zeros", "nan", "short first row"])
def test_rows_that_are_not_three_numbers_are_dropped_and_the_shot_flagged(tmp_path: Path, content: bytes) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    txy(folder, 1, content)
    txy(folder, 2, GOOD)
    shots, done = loaded(folder, tmp_path)
    assert shots[1].tolist() == GOOD_ROWS and shots[2].tolist() == GOOD_ROWS
    assert done["problematic"] == [1] and done["failed_files"] == 0


@pytest.mark.parametrize("content", [b"0.1,0.002\n0.2,0.004\n", b"\x00\x00\x00\x00"], ids=["two columns", "zeros"])
def test_a_file_with_no_whole_row_is_an_empty_flagged_shot(tmp_path: Path, content: bytes) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    txy(folder, 1, content)
    txy(folder, 2, GOOD)
    shots, done = loaded(folder, tmp_path)
    assert shots[1].tolist() == [] and done["problematic"] == [1] and done["failed_files"] == 0


NAN = [None, None, None]


def shown(filename: str) -> list[list[float | None]]:
    """``rows``, with NaN as None so that lists compare."""
    return [[None if np.isnan(value) else value for value in row] for row in rows(filename)]


@pytest.mark.parametrize(("content", "expected"), [
    (GOOD + b"\x00\x00\x00\x00", [*GOOD_ROWS, NAN]),  # Zeros where the next line would be.
    (GOOD + b"\x00\x00\x00\x00\n", [*GOOD_ROWS, NAN]),
    (GOOD + b"\x00" * 4096, [*GOOD_ROWS, NAN]),  # A whole block of zeros.
    (b"\x00\x00\x00\x00", [NAN]),
    (GOOD.replace(b"\n", b"\r\n") + b"\x00\x00", [*GOOD_ROWS, NAN]),
    (GOOD.replace(b"\n", b"\r") + b"\x00\x00", [*GOOD_ROWS, NAN]),
    (GOOD + b"0.3,\x00\x00", [*GOOD_ROWS, NAN]),  # A row cut short, then zeros.
    (b"0.1,0.002,0.003\n\x00\x00\x00\x00\n0.2,0.004,0.005\n", [GOOD_ROWS[0], NAN, GOOD_ROWS[1]]),
    # A number cut by zeros with whole numbers around it: pandas 3.0 read "0.0\0\0" as 0.0 and kept the row.
    (b"0.1,0.002,0.003\n0.2,0.0\x00\x00,0.005\n", [GOOD_ROWS[0], NAN]),
    # Zeros over the first line's end: that line reads as one NaN row, not as a file of four columns.
    (b"0.1,0.002,\x00,0.003\n0.2,0.004,0.005\n", [NAN, GOOD_ROWS[1]]),
], ids=["zeros", "zeros, newline", "block of zeros", "only zeros", "CRLF", "CR", "cut, then zeros", "zeros between",
        "number cut by zeros", "first line's end lost"])
def test_a_line_with_nul_bytes_reads_as_one_nan_row(tmp_path: Path, content: bytes,
                                                    expected: list[list[float | None]]) -> None:
    """An interrupted write leaves NUL bytes where text would have been. Each line holding one is a row of NaN,
    which a load drops and flags; the other rows read as they are. pandas 3.1 refuses such a file outright,
    pandas 3.0 cut a number at its first NUL; both read it this way (``infra.txy_frame``)."""
    assert shown(txy(tmp_path, 1, content)) == expected


def test_a_long_line_in_a_file_with_nul_bytes_reads_in_linear_time(tmp_path: Path) -> None:
    """The NUL-line pattern is anchored to line starts: unanchored it took 0.86 s for a 16 000-byte
    line and 3.3 s for 32 000 (quadratic); this 200 000-byte line took minutes."""
    import time
    content = b"0.1,0.002," + b" " * 200_000 + b"0.003\n\x00\x00"
    started = time.perf_counter()
    assert shown(txy(tmp_path, 1, content)) == [GOOD_ROWS[0], NAN]
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("content", [
    GOOD,
    GOOD + b"\x00\x00",
    b"0.1,0.002,0.003\n0.2,0.0\x00\x00,0.005\n",
    b"0.1,0.002,\x00,0.003\n0.2,0.004,0.005\n",
], ids=["whole", "zeros", "number cut by zeros", "first line's end lost"])
def test_a_shot_converted_in_memory_parses_as_its_file_does(tmp_path: Path, content: bytes) -> None:
    """``txy_array`` (a shot converted without writing its file) parses through the same function: the
    file's rows, less the NaN ones a load drops."""
    from helab.io_ops.txy_cache import txy_array
    assert txy_array(content).tolist() == [row for row in shown(txy(tmp_path, 1, content)) if row != NAN]


def test_a_file_of_four_columns_is_refused_in_memory_as_on_disk(tmp_path: Path) -> None:
    from helab.io_ops.txy_cache import txy_array
    content = b"0.1,0.002,0.003,1\n0.2,0.004,0.005,2\n"
    with pytest.raises(ValueError, match="first row has 4"):
        infra._read_txy_file(txy(tmp_path, 1, content), "test")
    with pytest.raises(ValueError, match="first row has 4"):
        txy_array(content)


def test_a_folder_with_no_readable_file_fails_its_load(tmp_path: Path) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    txy(folder, 1, b"t,x,y\n")
    with pytest.raises(ValueError, match="No readable TXY files"):
        loaded(folder, tmp_path)

"""Synthetic runs for the headless tests: a condensate with scattered orders and a halo, as TXY text and, for some
shots, as raw files HeLab converts. Not a test file."""
from __future__ import annotations

import os
from pathlib import Path
import time

import numpy as np

from test_convert_helab import raw_bytes, write_raw

HITS = {1: raw_bytes(10_000, 20_000), 2: raw_bytes(10_000, 20_000, 30_000)}


def cloud_run(folder: Path, shots: int = 12, raw: int = 0, seed: int = 3) -> Path:
    """A run folder of ``shots`` TXY shots (three momentum orders, 15 ms apart, and a thin halo; not alike along X and
    Y), then ``raw`` shots with only a raw file. Every file is a day old."""
    folder.mkdir(parents=True, exist_ok=True)
    random = np.random.default_rng(seed)
    old = time.time() - 86_400
    for shot in range(1, shots + 1):
        parts = []
        for order, share in ((0, .6), (1, .3), (-1, .1)):
            count = random.poisson(2000 * share)
            parts.append(np.c_[random.normal(.4178 + .015 * order, .0006, count), random.normal(.001, .004, count),
                               random.normal(-.002, .005, count)])
        way = random.normal(size=(150, 3))
        way *= .02 / np.linalg.norm(way, axis=1)[:, None]
        for sign in (1, -1):
            parts.append(sign * way * [.25, 1, 1] + [.4178, 0, 0])
        events = np.concatenate(parts)
        name = folder / f"d_txy_forc{shot}.txt"
        np.savetxt(name, events[np.argsort(events[:, 0])], fmt="%.8f", delimiter=",")
        os.utime(name, (old + 30 * shot, old + 30 * shot))
    for shot in range(shots + 1, shots + raw + 1):
        write_raw(folder, shot, HITS[1 + (shot % 2)], mtime=old + 30 * shot)
    return folder


def snapshot(folder: Path) -> dict[str, tuple[int, int, bytes, int]]:
    """Every file below ``folder`` with its size, date, bytes and mode, and every folder with its date and mode."""
    found = {}
    for path in sorted(folder.rglob("*")):
        info = path.stat()
        found[str(path.relative_to(folder))] = (info.st_size if path.is_file() else -1, info.st_mtime_ns,
                                                path.read_bytes() if path.is_file() else b"", info.st_mode)
    return found

"""The large-folder check: how much RAM a load would take, and whether it may start.

The estimate is the loaded kinds' size on disk, unscaled (TXY takes about 0.69x of it in
RAM, so it errs on the safe side). Above the RAM budget or the load question's share of RAM
(10% by default) a load needs the user's yes; above the refusal's share (30% by default) it is
refused. Both shares are settings (``helab.utils.ram_limits``, Settings → Cache › RAM limits); the
app sends the thresholds in bytes with every load (``limits``). Imported by isolated helpers:
nothing here may start Qt. See roadmaps/cache-storage-and-settings.md.
"""
from __future__ import annotations

from typing import Any, Iterable, Literal

from helab.utils.ram_limits import DEFAULT_LIMITS, RamLimits, total_ram as total_ram

Verdict = Literal["", "large", "refused"]


def limits(ram_budget: int, total: int, shares: RamLimits = DEFAULT_LIMITS) -> dict[str, int]:
    """Sent with every load and cached read: warn above ``warn``, refuse above ``refuse``."""
    return {"warn": int(min(ram_budget, shares.share("load_ask") * total)),
            "refuse": int(shares.share("load_refuse") * total)}


def verdict(estimate: int | None, bounds: dict[str, Any] | None, allow_large: bool = False) -> Verdict:
    """"refused" above ``refuse`` (no override), "large" above ``warn`` unless the user allowed
    it, else "". Without ``bounds`` (an older caller) only the default refusal applies."""
    if estimate is None:
        return ""
    refuse = (bounds or {}).get("refuse")
    if refuse is None:
        refuse = int(DEFAULT_LIMITS.share("load_refuse") * total_ram())
    if estimate > int(refuse):
        return "refused"
    warn = (bounds or {}).get("warn")
    if warn is not None and estimate > int(warn) and not allow_large:
        return "large"
    return ""


def estimate(fingerprint: Iterable[Iterable[Any]], held: Iterable[int] = ()) -> int:
    """Bytes in RAM for the shots of a ``[shot, size, mtime]`` fingerprint not already ``held``."""
    skip = set(held)
    total = 0
    for entry in fingerprint:
        shot, size = list(entry)[:2]
        if int(shot) not in skip:
            total += int(size)
    return total

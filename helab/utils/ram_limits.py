"""Every RAM limit HeLab keeps to, in one place (Settings → Cache › RAM limits; Tony 2026-12-21).

Two kinds of limit:

- **Shares of the RAM budget** (Settings → Cache › RAM budget): the status bar's RAM button
  (``status``), the window listing the biggest plots and folders (``window``, shown again only
  once use drops ``REARM_GAP`` points below it), the release of plots and of folders no tab shows
  (``release``), and a plot's memory warning on its settings page (``estimate_warn``).
- **Shares of the computer's RAM**: a folder load that asks first (``load_ask``, or above the RAM
  budget, whichever is lower), one that is refused with no override (``load_refuse``), and an
  analysis that doesn't run (``analysis_stop``: its plot's estimate, ``DatasetAnalysis.estimated_bytes``,
  above it disables the run).

Each is a whole percent within its ``Bound``; none of the second kind can be set above
``CEILING_PERCENT`` of RAM, so no setting allows a load or an analysis past the computer's RAM.
The RAM budget itself is at most half of RAM (``constants.MAX_RAM_STEPS``), so a share of it is
at most half of RAM too. The defaults are the limits HeLab had before they were settings
(the 75 % analysis stop is new).

Standard library only (``psutil`` on first use of ``total_ram``): the isolated I/O helpers import
it, through ``large_folder``. ``settings_defaults`` takes its rows' defaults from ``BOUNDS``, and
``constants.read_ram_limits`` reads them.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Literal, Mapping

# No limit that is a share of the computer's RAM may be set above this percent of it.
CEILING_PERCENT = 90
# The biggest-plots window opens again only after use has dropped this many points below its share.
REARM_GAP = 5

Of = Literal["budget", "ram"]


@dataclass(frozen=True)
class Bound:
    """One limit: its ``RamLimits`` field, what it is a share of, its default and allowed range in percent."""
    name: str
    of: Of
    default: int
    low: int
    high: int


BOUNDS: tuple[Bound, ...] = (
    Bound("status", "budget", 50, 10, 100),
    Bound("window", "budget", 75, 10, 100),
    Bound("release", "budget", 80, 10, 100),
    Bound("estimate_warn", "budget", 50, 10, 100),
    Bound("load_ask", "ram", 10, 1, CEILING_PERCENT),
    Bound("load_refuse", "ram", 30, 1, CEILING_PERCENT),
    Bound("analysis_stop", "ram", 75, 10, CEILING_PERCENT),
)
BOUND = {bound.name: bound for bound in BOUNDS}


def total_ram() -> int:
    """The computer's physical RAM in bytes (the one helper: ``constants`` and ``large_folder`` use it)."""
    import psutil
    return int(psutil.virtual_memory().total)


def clamp(name: str, value: Any) -> int:
    """``value`` as a whole percent within ``name``'s bounds; its default when it isn't a number."""
    bound = BOUND[name]
    try:
        percent = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return bound.default
    return max(bound.low, min(bound.high, percent))


@dataclass(frozen=True)
class RamLimits:
    """The limits in whole percent (``BOUNDS``). Build one with ``checked`` to keep each in bounds."""
    status: int = BOUND["status"].default
    window: int = BOUND["window"].default
    release: int = BOUND["release"].default
    estimate_warn: int = BOUND["estimate_warn"].default
    load_ask: int = BOUND["load_ask"].default
    load_refuse: int = BOUND["load_refuse"].default
    analysis_stop: int = BOUND["analysis_stop"].default

    @classmethod
    def checked(cls, values: Mapping[str, Any]) -> RamLimits:
        """Limits from ``values`` (percent by field name; a missing one is its default), each clamped to
        its bounds, and the load question never above the load refusal (it is lowered to it)."""
        known = {field.name: clamp(field.name, values.get(field.name, BOUND[field.name].default))
                 for field in fields(cls)}
        known["load_ask"] = min(known["load_ask"], known["load_refuse"])
        return cls(**known)

    def share(self, name: str) -> float:
        """A limit as a fraction (0.75 for 75 %)."""
        return int(getattr(self, name)) / 100

    @property
    def rearm(self) -> float:
        """The share of the budget below which the biggest-plots window may open again."""
        return max(0, self.window - REARM_GAP) / 100


DEFAULT_LIMITS = RamLimits()


def estimate_over(estimate: int, budget: int, limits: RamLimits = DEFAULT_LIMITS) -> bool:
    """Whether ``estimate`` bytes reach the warning share of a ``budget`` of bytes; never when either is
    unknown (0)."""
    return budget > 0 and estimate > 0 and estimate >= limits.share("estimate_warn") * budget


def analysis_refused(estimate: int, total: int, limits: RamLimits = DEFAULT_LIMITS) -> bool:
    """Whether an analysis estimated at ``estimate`` bytes is over the stop share of ``total`` bytes of RAM
    (so it doesn't run); never when either is unknown (0)."""
    return total > 0 and estimate > 0 and estimate > limits.share("analysis_stop") * total

"""Every RAM limit is a setting in one place (helab/utils/ram_limits.py; Settings → Cache › RAM limits; Tony
2026-12-21): their defaults are the limits HeLab had before (plus the new 75 % analysis stop), each is kept in
its bounds when read, none that is a share of the computer's RAM goes above the ceiling, and the load question
never above the refusal. The large-folder thresholds and the budget's shares follow them."""
from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings

from helab.analysis import budget_core
from helab.utils import constants, large_folder, ram_limits
from helab.utils.constants import read_ram_limits
from helab.utils.ram_limits import (BOUND, BOUNDS, CEILING_PERCENT, DEFAULT_LIMITS, RamLimits, analysis_refused,
                                    estimate_over)
from helab.utils.settings_defaults import RAM_LIMIT_SETTINGS, setting_default

GIB = 1 << 30


def ini(tmp_path: Path) -> QSettings:
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


def test_the_defaults_are_the_limits_helab_had() -> None:
    """50 % status bar, 75 % window (re-armed at 70 %), release above 80 %, the plot warning at 50 % of the
    budget; loads ask above 10 % and are refused above 30 % of RAM; an analysis stops above 75 % of RAM."""
    assert DEFAULT_LIMITS == RamLimits(status=50, window=75, release=80, estimate_warn=50, load_ask=10,
                                       load_refuse=30, analysis_stop=75)
    assert DEFAULT_LIMITS.rearm == pytest.approx(0.70) and DEFAULT_LIMITS.share("release") == 0.80
    assert {bound.name for bound in BOUNDS} == set(RAM_LIMIT_SETTINGS) == set(RamLimits.__dataclass_fields__)
    for name, key in RAM_LIMIT_SETTINGS.items():
        assert setting_default(key) == BOUND[name].default == getattr(DEFAULT_LIMITS, name)


def test_no_share_of_ram_can_go_past_the_ceiling() -> None:
    """A load or an analysis can never be allowed past physical RAM, whatever is saved."""
    assert CEILING_PERCENT < 100
    for bound in BOUNDS:
        assert 0 < bound.low <= bound.default <= bound.high
        assert bound.high <= (CEILING_PERCENT if bound.of == "ram" else 100), bound
    most = RamLimits.checked({name: 10_000 for name in RAM_LIMIT_SETTINGS})
    assert most.load_refuse == most.load_ask == most.analysis_stop == CEILING_PERCENT
    assert most.status == most.window == most.release == most.estimate_warn == 100
    least = RamLimits.checked({name: -5 for name in RAM_LIMIT_SETTINGS})
    assert all(getattr(least, bound.name) == bound.low for bound in BOUNDS)


def test_checked_keeps_each_in_bounds_and_the_question_under_the_refusal() -> None:
    assert RamLimits.checked({}) == DEFAULT_LIMITS
    assert RamLimits.checked({"status": "junk", "window": None, "release": "85"}) == RamLimits(release=85)
    assert RamLimits.checked({"release": 79.6}).release == 80
    assert RamLimits.checked({"load_ask": 40, "load_refuse": 20}).load_ask == 20
    assert RamLimits.checked({"load_ask": 15, "load_refuse": 20}).load_ask == 15


def test_read_from_settings_clamped(tmp_path: Path) -> None:
    settings = ini(tmp_path)
    assert read_ram_limits(settings) == DEFAULT_LIMITS
    settings.setValue(RAM_LIMIT_SETTINGS["analysis_stop"], 99)
    settings.setValue(RAM_LIMIT_SETTINGS["load_refuse"], 25)
    settings.setValue(RAM_LIMIT_SETTINGS["load_ask"], 40)
    settings.setValue(RAM_LIMIT_SETTINGS["estimate_warn"], "junk")
    settings.setValue(RAM_LIMIT_SETTINGS["window"], 60)
    limits = read_ram_limits(settings)
    assert limits.analysis_stop == CEILING_PERCENT and limits.load_refuse == 25 and limits.load_ask == 25
    assert limits.estimate_warn == 50 and limits.window == 60 and limits.rearm == pytest.approx(0.55)


def test_the_estimate_warning_and_the_analysis_stop() -> None:
    """The warning is a share of the budget, reached at it; the stop a share of RAM, only over it. Neither
    with an unknown (0) estimate, budget or RAM."""
    assert estimate_over(5 * GIB, 10 * GIB) and not estimate_over(5 * GIB - 1, 10 * GIB)
    assert not estimate_over(6 * GIB, 10 * GIB, RamLimits(estimate_warn=70))
    assert not estimate_over(0, 10 * GIB) and not estimate_over(5 * GIB, 0)
    assert budget_core.estimate_over is estimate_over  # (What the scripts import.)
    total = 16 * GIB
    assert not analysis_refused(12 * GIB, total) and analysis_refused(12 * GIB + 1, total)
    assert not analysis_refused(13 * GIB, total, RamLimits(analysis_stop=90))
    assert analysis_refused(9 * GIB, total, RamLimits(analysis_stop=50))
    assert not analysis_refused(0, total) and not analysis_refused(100 * GIB, 0)
    assert budget_core.refused_text(13 * GIB, total, 75) == (
        "Estimated memory 13.0 GiB: over 75 % of this computer's RAM (16.0 GiB): not run")


def test_the_large_folder_thresholds_follow_the_limits() -> None:
    total = 100_000
    assert large_folder.limits(50_000, total) == {"warn": 10_000, "refuse": 30_000}
    assert large_folder.limits(5_000, total) == {"warn": 5_000, "refuse": 30_000}  # (The budget, when lower.)
    shares = RamLimits.checked({"load_ask": 20, "load_refuse": 50})
    bounds = large_folder.limits(50_000, total, shares)
    assert bounds == {"warn": 20_000, "refuse": 50_000}
    assert large_folder.verdict(20_001, bounds) == "large" and large_folder.verdict(40_000, bounds, True) == ""
    assert large_folder.verdict(50_001, bounds, True) == "refused"


def test_one_total_ram() -> None:
    assert constants.total_ram is large_folder.total_ram is ram_limits.total_ram

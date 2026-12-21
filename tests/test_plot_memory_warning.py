"""A plot's memory warning on its settings page (Basic plots v2's 2D histograms first, Tony 2026-11-10): one line
shown as the settings change while their estimate (``DatasetAnalysis.estimated_bytes``) reaches the
``estimate_warn`` share of the RAM budget (``RamLimits``, Settings → Cache › RAM limits), with Undo and Cancel;
hidden under it, with the budget unknown and for a script with no estimate. The plot runs, unless the estimate is
over the ``analysis_stop`` share of the computer's RAM (Tony 2026-12-21): then it submits nothing, Rerun is off and
the line says so. One log warning per change of settings."""
from __future__ import annotations

import logging
from typing import Any, Iterator, Mapping

import pytest
from pytestqt.qtbot import QtBot

from test_plot_ram_budget import Copy, Window, cache, dataset, open_plot, runner, window  # noqa: F401 (fixtures)
from helab.analysis.parameter_tree import parameter_of
from helab.analysis.results import AnalysisContext
from helab.utils.folder_cache import FolderCache
from helab.utils.ram_limits import DEFAULT_LIMITS, RamLimits
from helab.views.plots.instance import AnalysisInstance
from helab.views.plots.memory_row import MemoryRow

GIB = 1 << 30
BUDGET = 10 * GIB
TOTAL = 64 * GIB  # The computer's RAM, as the cache measured it (fixed: CI runners have 7 GiB and up).


class Heavy(Copy):
    """``Copy`` whose runs would take Scale GiB; it keeps each run's budget."""

    def __init__(self) -> None:
        super().__init__()
        self.budgets: list[int] = []

    def estimated_bytes(self, action_name: str, values: Mapping[str, Any]) -> int:
        return int(values["scale"]) * GIB

    def compute(self, action_name: str, context: AnalysisContext) -> Any:
        self.budgets.append(context.ram_budget)
        return super().compute(action_name, context)


class Failing(Copy):
    def estimated_bytes(self, action_name: str, values: Mapping[str, Any]) -> int:
        raise RuntimeError("no estimate")


@pytest.fixture
def budgeted(cache: FolderCache) -> Iterator[FolderCache]:
    cache.max_data_bytes, cache.total_ram = BUDGET, TOTAL
    yield cache


def row_of(instance: AnalysisInstance) -> MemoryRow:
    assert instance.memory_row is not None
    return instance.memory_row


def set_scale(instance: AnalysisInstance, value: int) -> None:
    assert instance.parameter_root is not None
    parameter_of(instance.parameter_root, instance.script.parameters("Plot")[0]).setValue(value)


def shown(instance: AnalysisInstance) -> bool:
    return not row_of(instance).isHidden()


def test_the_row_shows_over_the_share_and_hides_under(window: Window, qtbot: QtBot, budgeted: FolderCache) -> None:
    script = Heavy()
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), script)
    assert not shown(instance) and script.budgets == [BUDGET]  # (Its run got the budget.)
    assert DEFAULT_LIMITS.estimate_warn == 50
    set_scale(instance, 6)  # 6 GiB of 10: over half.
    qtbot.waitUntil(lambda: shown(instance))
    assert row_of(instance).label.text() == "⚠ Estimated memory 6.0 GiB: 60 % of the RAM budget (10.0 GiB)"
    set_scale(instance, 5)  # Exactly half: it reaches it.
    qtbot.waitUntil(lambda: "50 %" in row_of(instance).label.text())
    set_scale(instance, 4)
    qtbot.waitUntil(lambda: not shown(instance))


def test_the_row_follows_the_budget_and_hides_with_it_unknown(window: Window, qtbot: QtBot,
                                                              budgeted: FolderCache) -> None:
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), Heavy())
    set_scale(instance, 6)
    qtbot.waitUntil(lambda: shown(instance))
    budgeted.set_ram_budget(20 * GIB)  # 6 of 20 GiB: under.
    window.budget.check()  # (As the main window does after a new budget: the plots' share of it.)
    qtbot.waitUntil(lambda: not shown(instance))
    budgeted.set_ram_budget(BUDGET)
    window.budget.check()
    qtbot.waitUntil(lambda: shown(instance))
    budgeted.max_data_bytes = 0  # Unknown: never shown.
    set_scale(instance, 9)
    qtbot.wait(50)
    assert not shown(instance)


def test_no_estimate_or_one_that_raises_shows_nothing(window: Window, qtbot: QtBot, budgeted: FolderCache,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    plain = open_plot(window, qtbot, dataset("plain", range(1, 3)), Copy())
    with caplog.at_level(logging.ERROR):
        failing = open_plot(window, qtbot, dataset("failing", range(1, 3)), Failing())
    for instance in (plain, failing):
        set_scale(instance, 10)
    qtbot.wait(50)
    assert not shown(plain) and not shown(failing)
    assert "estimated_bytes of Copy failed" in caplog.text


def test_undo_puts_back_the_settings_last_under_it(window: Window, qtbot: QtBot, budgeted: FolderCache) -> None:
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), Heavy())
    set_scale(instance, 2)
    qtbot.wait(20)
    set_scale(instance, 7)
    qtbot.waitUntil(lambda: shown(instance))
    row = row_of(instance)
    assert row.undo.isEnabled() and row.undo.toolTip() == "Put back: Scale 2 (now 7)"
    row.undo.click()
    assert instance.values()["scale"] == 2
    qtbot.waitUntil(lambda: not shown(instance))


def test_cancel_is_on_only_while_a_run_is_in_flight_and_cancels_it(window: Window, qtbot: QtBot,
                                                                   budgeted: FolderCache) -> None:
    script = Heavy()
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), script)
    set_scale(instance, 8)
    qtbot.waitUntil(lambda: shown(instance))
    row = row_of(instance)
    assert not row.cancel.isEnabled()
    script.go.clear()  # The next run waits.
    try:
        instance.run()
        assert instance.job_id and row.cancel.isEnabled()
        row.cancel.click()
    finally:
        script.go.set()
    qtbot.waitUntil(lambda: not instance.job_id, timeout=10_000)
    assert not row.cancel.isEnabled() and instance.status_label.text() == "Cancelled"


def test_one_log_warning_per_change_of_settings(window: Window, qtbot: QtBot, budgeted: FolderCache,
                                                caplog: pytest.LogCaptureFixture) -> None:
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), Heavy())

    def warnings() -> list[str]:
        return [record.getMessage() for record in caplog.records
                if record.levelno == logging.WARNING and "Estimated memory" in record.getMessage()]
    with caplog.at_level(logging.WARNING):
        set_scale(instance, 6)
        qtbot.waitUntil(lambda: len(warnings()) == 1)
        instance.run()  # (A run, a Live rerun, a budget check: the same settings, not logged again.)
        qtbot.waitUntil(lambda: not instance.job_id, timeout=10_000)
        instance._memory_check()
        assert len(warnings()) == 1
        set_scale(instance, 7)
        qtbot.waitUntil(lambda: len(warnings()) == 2)
    assert "7.0 GiB" in warnings()[1] and "it still runs" in warnings()[1]


def test_the_warning_share_is_a_setting(window: Window, qtbot: QtBot, budgeted: FolderCache) -> None:
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), Heavy())
    set_scale(instance, 6)
    qtbot.waitUntil(lambda: shown(instance))
    budgeted.set_ram_limits(RamLimits.checked({"estimate_warn": 70}))
    window.budget.check()  # (As the main window does after Settings: new limits tell the plots.)
    qtbot.waitUntil(lambda: not shown(instance))
    set_scale(instance, 7)  # 70 % of the budget: it reaches it.
    qtbot.waitUntil(lambda: shown(instance))


def test_over_the_stop_share_of_ram_the_plot_doesnt_run(window: Window, qtbot: QtBot, budgeted: FolderCache,
                                                         caplog: pytest.LogCaptureFixture) -> None:
    """Over 75 % of the computer's RAM (the default stop): no run, by Rerun, Live or a reload; Rerun is off and the
    line says so, with Undo. Back under it, it runs again. The stop is a setting too, at most 90 % of RAM."""
    budgeted.total_ram = 8 * GIB  # 75 %: 6 GiB.
    script = Heavy()
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), script)
    runs = len(script.budgets)
    set_scale(instance, 4)
    qtbot.wait(20)
    assert instance.rerun_button.isEnabled()
    with caplog.at_level(logging.WARNING):
        set_scale(instance, 7)  # 7 GiB of 8: over 75 %.
        qtbot.waitUntil(lambda: shown(instance) and not instance.rerun_button.isEnabled())
    row = row_of(instance)
    assert row.label.text() == "⚠ Estimated memory 7.0 GiB: over 75 % of this computer's RAM (8.0 GiB): not run"
    assert row.undo.isEnabled() and row.undo.toolTip() == "Put back: Scale 4 (now 7)"
    assert any("over 75 % of this computer's RAM" in record.getMessage() for record in caplog.records)
    instance.run()  # (Rerun is off; ``run`` itself, as Live and a reload call it, submits nothing either.)
    qtbot.wait(50)
    assert not instance.job_id and len(script.budgets) == runs
    assert instance.status_label.text() == "Not run: Estimated memory 7.0 GiB: over 75 % of this computer's RAM (8.0 GiB)"
    budgeted.set_ram_limits(RamLimits.checked({"analysis_stop": 99}))  # Kept to 90 %: 7.2 GiB.
    assert budgeted.ram_limits.analysis_stop == 90
    window.budget.check()
    qtbot.waitUntil(lambda: instance.rerun_button.isEnabled())
    assert "over" not in row.label.text()  # (Still over half the budget: the warning.)
    budgeted.set_ram_limits(DEFAULT_LIMITS)
    window.budget.check()
    qtbot.waitUntil(lambda: not instance.rerun_button.isEnabled())
    row.undo.click()  # Back to 4 GiB: under the stop and the warning.
    qtbot.waitUntil(lambda: not shown(instance) and instance.rerun_button.isEnabled())
    instance.run()
    qtbot.waitUntil(lambda: len(script.budgets) == runs + 1, timeout=10_000)


def test_no_stop_with_the_ram_unknown(window: Window, qtbot: QtBot, budgeted: FolderCache) -> None:
    budgeted.total_ram = 0
    instance = open_plot(window, qtbot, dataset("heavy", range(1, 3)), Heavy())
    set_scale(instance, 10)
    qtbot.waitUntil(lambda: shown(instance))
    assert instance.rerun_button.isEnabled() and "not run" not in row_of(instance).label.text()


def test_a_released_plot_over_the_stop_isnt_left_reloading(window: Window, qtbot: QtBot,
                                                            budgeted: FolderCache) -> None:
    """A released plot whose reload is over the stop (the limit lowered since it ran): nothing runs, and its
    picture says so with Reload still on, not "reloading…" for ever. Under the stop again, Reload draws it."""
    from test_plot_ram_budget import folder, hold
    budgeted.total_ram = 8 * GIB
    hold(budgeted, dataset("heavy", range(1, 3)))
    script = Heavy()
    instance = open_plot(window, qtbot, budgeted.datasets[(folder("heavy"), "sig-heavy-2", 0)], script)
    open_plot(window, qtbot, dataset("other", range(1, 2)))
    set_scale(instance, 4)
    qtbot.wait(20)
    instance.run()
    qtbot.waitUntil(lambda: not instance.job_id, timeout=10_000)
    runs = len(script.budgets)
    assert instance.release()
    released = instance.released
    assert released is not None
    budgeted.set_ram_limits(RamLimits.checked({"analysis_stop": 40}))  # 3.2 GiB: under 4.
    instance.run()  # (Rerun on a released plot reloads it.)
    qtbot.waitUntil(lambda: "not reloaded" in released.state.text())
    assert released.reload_button.isEnabled() and not instance.job_id and len(script.budgets) == runs
    budgeted.set_ram_limits(DEFAULT_LIMITS)
    released.reload_button.click()
    qtbot.waitUntil(lambda: len(script.budgets) == runs + 1, timeout=10_000)

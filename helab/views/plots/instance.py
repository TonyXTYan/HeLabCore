"""A plot's controller: ``AnalysisInstance`` runs a dataset analysis, draws it in its dock
and Settings page, follows Live, and is released and reloaded for the RAM budget."""
from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import time
from dataclasses import replace
from datetime import datetime
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, TYPE_CHECKING
from uuid import uuid4

from PyQt6 import sip
from PyQt6.QtCore import QDynamicPropertyChangeEvent, QEvent, QObject, QSize, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QDockWidget, QLabel, QPushButton, QTabWidget, QTreeWidgetItemIterator, QVBoxLayout, QWidget
from pyqtgraph.parametertree import Parameter, ParameterTree

from helab.analysis.backends import BACKEND, backend_specs
from helab.analysis.constant_layers import (changed_keys, describe_constants, source_name, value_and_origin,
                                           without_constants)
from helab.analysis.physics import TABLE, ResolvedConstants
from helab.analysis.budget import RamBudget
from helab.analysis.budget_core import (RELOAD_GRACE, Restored, analysis_refused, estimate_over, estimate_text,
                                        hollow, refused_text, restore, shots_list, view_buffers)
from helab.analysis.dataset_view import DatasetView, ViewKey, revise, view_of
from helab.analysis.follow import FOLLOW, Follow, LivePolicy, changes, live_specs, policy_of, shots_text
from helab.analysis.live_feed import LiveFeed
from helab.analysis.parameter_tree import build_tree, commit_pending_text, parameter_of, settings_widget, tree_values
from helab.analysis import result_cache
from helab.analysis.outputs import digest
from helab.analysis.parameters import describe
from helab.analysis.presets import PlotCheck, SavedPlot, ScriptPreset, ScriptRef, TxyChoice, check_plot, is_waiting
from helab.analysis.results import DISK_CACHED, RAM_ONLY, AnalysisContext, AnalysisResult
from helab.analysis.result_outputs import outputs_of
from helab.analysis.runner import AnalysisRunner, get_analysis_runner
from helab.convert.profile import DetectorProfile, file_tag
from helab.scripts.base import DatasetAnalysis, ScriptMetadata
from helab.utils.accessible import id_part, identify
from helab.utils.constants import QDOCKWIDGET_STYLESHEET
from helab.utils.folder_cache import Dataset, FolderCache, get_folder_cache, store_options
from helab.utils.io_service import IORequest, get_io_service
from helab.utils.number_format import byte_size
from helab.utils import gui_delivery, txy_sources
from helab.utils.ram_buffers import Buffers, arrays_in, buffers
from helab.utils.ram_limits import DEFAULT_LIMITS, RamLimits
from helab.views.plots.cached_results import PENDING_NOTE, VERIFY_NOTE, CachedRuns
from helab.views.plots.dock import AnalysisDock, release_figures
from helab.views.plots.memory_row import MemoryRow
from helab.views.plots.pictures import ReleasedPlot, snapshot
from helab.views.ElidedLabel import ElidedLabel
from helab.views.plots.plot_info import PlotInfo
from helab.views.plots.txy_source import TxySourceRow, known_profiles, profile_by_tag
from helab.views.txy_list import known_names
if TYPE_CHECKING:
    from helab.views.plots.arrangement import FolderWait
    from helab.views.plots.presets import PresetBar
    from helab.views.plots.workspace import PlotWorkspace

# How an outdated saved result's note ends while the run that replaces it goes on.
RERUNNING = ": rerunning"


def identify_parameters(settings: QWidget) -> QWidget:
    """IDs and names for a plot's settings (pyqtgraph's parameter trees, helab/utils/accessible.py):
    each tree ``plot_settings`` (with pages, ``plot_settings_<n>`` and the page tabs
    ``plot_settings_pages``), each value's editor ``param_<group>.<name>`` named by its title, and
    its reset button ``param_<group>.<name>_reset``. ``settings`` itself, for chaining."""
    trees = [settings] if isinstance(settings, ParameterTree) else settings.findChildren(ParameterTree)
    if isinstance(settings, QTabWidget) and (bar := settings.tabBar()) is not None:
        identify(bar, "plot_settings_pages", "Plot settings pages")
    for number, tree in enumerate(trees, start=1):
        identify(tree, "plot_settings" if len(trees) == 1 else f"plot_settings_{number}", "Plot settings")
        found = QTreeWidgetItemIterator(tree)
        while (item := found.value()) is not None:
            found += 1
            param = getattr(item, "param", None)
            if not isinstance(param, Parameter):
                continue
            path: List[str] = []
            step: Optional[Parameter] = param
            while step is not None and step.parent() is not None:
                path.insert(0, id_part(step.name()))
                step = step.parent()
            ident, title = "param_" + ".".join(path), str(param.title())
            for attribute, suffix, name in (("widget", "", title), ("addWidget", "_add", f"Add to {title}"),
                                            ("button", "", ""), ("defaultBtn", "_reset", f"Reset {title}")):
                widget = getattr(item, attribute, None)
                if isinstance(widget, QWidget):
                    identify(widget, ident + suffix, name,
                             "Set it back to its default" if attribute == "defaultBtn" else "")
    return settings


WARNING_MARK = re.compile(r"(?:^| · )⚠ (.+?)(?= · ⚠ |$)")


def flags(text: str, listed: Sequence[str] = ()) -> List[str]:
    """The warnings a run's description (``describe_run``, ``describe_result``: text) holds beyond ``listed``, the
    run's warnings that come as lists (parameter warnings, constants' notes), which are taken out first: each other
    "⚠ " mark is one warning, its text running to the next mark or the end, so a warning may hold " · "."""
    for warning in listed:
        text = text.replace(f"⚠ {warning}", "")
    return WARNING_MARK.findall(text)


# A script's hook on the GUI thread (``render``, ``update``, ``draw``, ``describe_*``, ``estimated_bytes``…) taking
# longer than this is logged with its name: HeLab's window waits for it (GT-17).
SLOW_HOOK_SECONDS = 0.5


@contextlib.contextmanager
def timed_hook(plot: str, script: object, hook: str) -> Iterator[None]:
    """Log a warning naming ``plot``, its script's class and ``hook`` if the code inside takes over
    ``SLOW_HOOK_SECONDS`` (it runs on the GUI thread)."""
    started = time.monotonic()
    try:
        yield
    finally:
        took = time.monotonic() - started
        if took > SLOW_HOOK_SECONDS:
            logging.warning("%s: %s.%s took %.2f s on the GUI thread (HeLab's window waited for it)", plot,
                            type(script).__qualname__, hook, took)

class LinkedAnalysisInstance(QObject):
    """Manages a linked pair of dock widget and its page in the Settings panel.
    
    This class handles:
    - Unique instance identification
    - Synchronized closing of linked UI components
    - Cleanup of resources when either component is closed, or the dock is deleted unclosed
      (its window went). That runs through Qt slots: PyQt can drop a plain Python callable
      connected to ``destroyed`` before it runs.
    
    Args:
        name: Base name of the analysis (used for display)
        instance_id: Unique identifier for this instance
        workspace: The plot area it opens in (None: no dock, as in tests of the plot alone)
    """
    
    ended = pyqtSignal(str)  # instance_id, once closed

    def __init__(self, name: str, instance_id: str, workspace: Optional[PlotWorkspace]):
        super().__init__()
        self.name = name
        self.instance_id = instance_id
        self.workspace = workspace
        self.dock_widget: Optional[QDockWidget] = None
        self.param_tab: Optional[QWidget] = None
        self.is_closed = False
        
    def setup_dock_widget(self, content: QWidget) -> None:
        """Create and setup the dock widget."""
        if self.workspace is None:
            return
            
        dock = AnalysisDock(f"{self.name} ({self.instance_id})", self.workspace.host)
        dock.plot_id = self.instance_id
        dock.setStyleSheet(QDOCKWIDGET_STYLESHEET)
        dock.setWidget(content)
        dock.closed.connect(self.close)
        # A dock deleted unclosed (its window went) still ends the run and its connections.
        dock.destroyed.connect(self.close)
        dock.installEventFilter(self)  # Its line relabelled reaches Plot info (``AnalysisInstance.eventFilter``).
        self.dock_widget = dock
        
    def setup_param_tab(self, param_tree: QWidget, title: str = "") -> None:
        """Add this plot's page to the Settings panel (after its dock is made)."""
        if self.workspace is None or self.dock_widget is None:
            return
        self.param_tab = param_tree
        self.workspace.panel_right_top_plot_settings.add_plot(
            self.dock_widget, param_tree, title or f"{self.name} ({self.instance_id})")
        
    @pyqtSlot()
    def close(self) -> None:
        """Close and cleanup both components (only what is still there: after the main window
        went, its widgets are deleted already)."""
        if self.is_closed:
            return
            
        self.is_closed = True
        self.ended.emit(self.instance_id)
        plots, dock = self.workspace, self.dock_widget
        if plots is None or sip.isdeleted(plots.host):
            return
        if dock is not None and dock in plots.dock_widgets:
            plots.dock_widgets.remove(dock)
        if self.param_tab is not None and not sip.isdeleted(self.param_tab):
            self.param_tab.deleteLater()
        if dock is None or sip.isdeleted(dock):
            return  # Deleted with the plot area: the Settings panel drops the page itself.
        plots.middle_mainwindow.removeDockWidget(dock)
        if (plot := dock.widget()) is not None:
            release_figures(plot)  # Now, not when this plot's cycles are collected (a figure's page goes).
        dock.deleteLater()
        if self.param_tab is not None:
            plots.panel_right_top_plot_settings.remove_plot(dock)
        plots.update_placeholder_visibility()


class AnalysisInstance(LinkedAnalysisInstance):
    """One plot of a dataset analysis: its dock and settings page, bound to the dataset view it
    started with. **Rerun with these settings** runs again on that data (cancelling a run in
    flight: the settings changed); a run on other data is a new plot (the script's button).

    A plot of the folder Live watches follows it (roadmaps/live-monitoring.md, L3): each newer
    revision of the folder's view (``LiveFeed``) is offered to it, and it reruns on the newest
    one as its Live settings allow (``Follow``: hold and coalesce, never cancelled for new data).
    Turning Follow Live off pins it at its revision. A failed run keeps the last plot drawn,
    with the error in amber, and following goes on.

    Plots count toward the RAM budget (``RamBudget``, helab/analysis/budget.py): one may be
    released to free RAM (``release``: a picture stays, its view and result go) and reloads
    from RAM or the disk cache, never its folder (``reload``), when shown again or on Reload."""

    def __init__(self, metadata: ScriptMetadata, script: DatasetAnalysis, action: str, view: DatasetView,
                 instance_id: str, workspace: Optional[PlotWorkspace],
                 runner: Optional[AnalysisRunner] = None, cache: Optional[FolderCache] = None) -> None:
        # The script's hooks first: one that raises leaves nothing connected (``run_analysis`` says so).
        policy, constant_keys = script.live_policy(action), script.constant_keys(action)
        super().__init__(metadata.name, instance_id, workspace)
        # The app's FolderCache unless given (tests); its lab and folder constants feed each run.
        self._given_cache = cache
        self.metadata, self.script, self.action = metadata, script, action
        self.runner = runner or get_analysis_runner()
        # The memory warning row (``_memory_check``): the settings last under it, and what was last logged.
        self.memory_row: Optional[MemoryRow] = None
        self._memory_under: Optional[Dict[str, Any]] = None
        self._memory_logged: Optional[str] = None
        # The settings' estimate is over the analysis stop's share of RAM (``RamLimits.analysis_stop``): no run.
        self._memory_refused = False
        self._memory_timer = QTimer(self)
        self._memory_timer.setSingleShot(True)
        self._memory_timer.setInterval(0)
        self._memory_timer.timeout.connect(self._memory_check)
        self.job_id = ""
        # The last result (whatever its state), and the completed one whose plot shows.
        self.result: Optional[AnalysisResult] = None
        self.shown: Optional[AnalysisResult] = None
        # The data of the run in flight, and of the result shown (what Follow Live off pins).
        self._job_view: Optional[DatasetView] = None
        self._shown_view: Optional[DatasetView] = None
        self._content: Optional[QWidget] = None  # The plot drawn (``render``), updated in place if it can
        self._drawn_with = ""  # The library ``_content`` was drawn with (``backend``)
        self.error = ""  # The last run's failure, while the plot before it stays
        self.policy = policy
        self.follow = Follow(view, self.policy)
        self.parameter_root: Optional[Parameter] = None
        # One line each, elided, the full text in the tooltip (ElidedLabel, LR-3); the input line heads Plot info.
        self.status_label = identify(ElidedLabel(), "plot_status")
        self.input_label = identify(ElidedLabel(), "plot_input")
        self.plot_info = PlotInfo(self.input_label)  # Closed; open or closed lasts as long as the plot (memory only).
        self.plot_info.toggle.toggled.connect(self._info_opened)
        self._identity = ("", "")  # (The result, by its job, and its line in Plot info: ``_identity_line``.)
        self.feed: Optional[LiveFeed] = workspace.live_feed if workspace is not None else None
        self._follow_timer = QTimer(self)
        self._follow_timer.setSingleShot(True)
        self._follow_timer.timeout.connect(self._follow_next)
        self._reran_after_live = ""  # The shown Live run ``_after_live`` last ran again (its job ID).
        self.runner.finished.connect(self._finished)
        if self.feed is not None:
            self.feed.revised.connect(self._revised)
            self.feed.ended.connect(self._live_ended)
        self.budget: Optional[RamBudget] = workspace.ram_budget if workspace is not None else None
        # Released to free RAM: the picture shown instead of the plot, until a run draws it again.
        self.released: Optional[ReleasedPlot] = None
        self._reload_owner = ""  # The disk-cache read of a reload in flight (its request's owner).
        self._reload_found: Optional[Restored] = None  # Meanwhile, the best match RAM had.
        self._reload_values: Optional[Dict[str, Any]] = None  # The settings it runs with.
        self._reload_shots: Optional[Tuple[int, ...]] = None  # The shots it takes (None: the view's).
        self._reload_note = ""  # What the last reload left out (changed or missing shots).
        self._picture_cost = 0  # Bytes its picture took when last taken (0: not yet).
        # A reload found its data nowhere: showing it doesn't try again until its folder's data
        # in RAM or its disk cache changes (Reload always tries).
        self._nowhere = False
        self._watching_folder = False
        self.reloaded_at = -math.inf  # Monotonic: when a reload last drew it.
        # Its runs, whose completed results RamResults may keep (counted as the plot's RAM).
        self._runs: List[str] = []
        # The constants its settings let it override (helab/analysis/constant_layers.py): each run
        # resolves them (lab, folder, this plot) when it is submitted. A lab or folder value that
        # changes afterwards marks the plot (open decision 5, proposed); the next run uses it.
        self.constant_keys = constant_keys
        self._constants_note = ""
        self._reload_constants: Optional[Mapping[str, Mapping[str, float]]] = None
        if self.constant_keys:
            self._cache().constantsChanged.connect(self._constants_changed)
        # The folder's own TXY list as the row's "As the folder's tab (…)" names it (TP-10).
        self._cache().folderPrefsChanged.connect(self._folder_prefs_changed)
        # Presets (helab/views/plots/presets.py): the settings page's Presets row, and the script
        # preset last applied (its name and when it was saved), which an arrangement records.
        self.presets: Optional[PresetBar] = None
        self.preset_from: Tuple[str, float] = ("", 0.0)
        # Reopened (at start, or from an arrangement preset): until its folder's data is found in
        # RAM or the disk cache, the plot waits (``FolderWait``) and holds ``waiting_view``.
        self._wait: Optional[FolderWait] = None
        self._waiting_message: Optional[QLabel] = None
        self.reopen_check: Optional[PlotCheck] = None  # What its saved settings gave when reopened
        self.open_error = ""  # Why its settings page couldn't open ("": it did)
        self._page: Optional[QWidget] = None  # Its settings page (``_fill_page``)
        # Live scripts (``adopt_script``): held while its script's folder reloads (it submits nothing),
        # and why it still runs the code it had when the last reload of its script failed.
        self._held = False
        self._script_note = ""
        self.code_loaded_at = 0.0  # When its script's code was loaded (wall clock; the Scripts panel sets it)
        # Its TXY choice (Q6.6, Q18.2, Q53.2, ``txy_source``): a TXY priority list (None: as the folder's tab),
        # ``Conversion`` among its entries for the conversion profile. The tab's choice is the tab's data;
        # another is a dataset the plot loads itself (``_source_owner``: that load in flight), again
        # whenever Live finds new shots. A reopened plot starts with its saved choice (Q14.2 = Q23.4), unless
        # "Keep this plot's TXY choice" (``txy_keep``) was off: then as the tab.
        self.txy_list: Optional[txy_sources.Entries] = None
        self.txy_keep = True
        # Reopened with its own choice before its folder was read this session (D4): it waits for a select of
        # the folder (a tab's load) or Rerun to load that choice, never reading the folder by itself.
        self._own_waits = False
        if view.txy_choice:
            self._choice_from(view.txy_choice)
        self.txy_row: Optional[TxySourceRow] = None
        self._source_owner = ""
        self._source_again = False  # Live found new shots while it loaded: load once more after.
        self._reload_from_source = False  # A deliberate Reload of a released plot waits for that load.

    @property
    def view(self) -> DatasetView:
        """The plot's data: the input of its run in flight, or of its last run."""
        return self.follow.ran

    @property
    def path(self) -> str:
        return self.follow.ran.identity.source_path

    def start(self, saved: Optional[SavedPlot] = None, wait: Optional[FolderWait] = None) -> None:
        """Open the dock and its settings page, then run with the defaults. Reopened (``saved``,
        with ``wait`` on its folder): with its saved settings (those that fit the script now;
        ``reopen_check``), and it waits for its folder's data instead of running."""
        waiting = saved is not None and wait is not None
        message = self._message(f"Running {self.name} on {self.view.key.short()}…" if not waiting
                                else f"Looking for {self.view.identity.name}'s data…")
        self.setup_dock_widget(message)
        try:
            self._open_settings()
        except Exception as error:
            # A script's parameters(), backends() or minimum_size() failing: the dock says so (in this
            # Qt slot the exception would abort the app).
            logging.exception("%s could not open its settings", self.name)
            message.setText(f"{self.name} failed: {error}")
            self.open_error = str(error) or type(error).__name__
            return
        if saved is None or wait is None:
            self.run()
            return
        self.reopen_check = self.apply_saved(saved, "at the script's defaults")
        self.preset_from = (saved.preset, saved.preset_saved_at)
        self._waiting_message = message
        self._wait = wait
        wait.waiting = self.waiting
        wait.found.connect(self.run_reopened)
        wait.noted.connect(self._waiting_noted)
        wait.look()

    def _open_settings(self) -> None:
        """The plot's settings page (its parameters, Drawing and Live) and its RAM budget entry."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._page = tab
        self._fill_page(tab)
        self.setup_param_tab(tab, self._title())
        if self.param_tab is not None and self.workspace is not None:
            self.workspace.panel_right_top_plot_settings.plotShown.connect(self._plot_shown)
        if self.budget is not None:
            self.budget.add(self)
            self.budget.changed.connect(self._memory_soon)

    def _fill_page(self, tab: QWidget) -> None:
        """The page's contents from the script's parameters, libraries and Live policy (again after a
        reload of its script, ``adopt_script``: the page itself stays, in the Settings panel or its
        floating window)."""
        if isinstance(self.dock_widget, AnalysisDock):
            self.dock_widget.set_minimum_plot_size(*self.script.minimum_size(self.action))
        specs = self.script.parameters(self.action)
        page = specs[0].page if specs else ""
        drawing = backend_specs(self.script.backends(self.action), page)
        live = live_specs(self.policy, page)
        self.parameter_root = build_tree([*specs, *drawing, *live])
        for spec in drawing:
            parameter_of(self.parameter_root, spec).sigValueChanged.connect(self._backend_changed)
        for spec in live:
            parameter_of(self.parameter_root, spec).sigValueChanged.connect(self._live_settings_changed)
        layout = tab.layout()
        assert isinstance(layout, QVBoxLayout)
        self.input_label.setToolTip(self.path)
        layout.addWidget(self.plot_info)
        self.txy_row = TxySourceRow(self.txy_list, self.set_txy_list, self._txy_context,
                                    keep=self.txy_keep, kept=self._keep_changed)
        layout.addWidget(self.txy_row)
        self._show_txy()
        layout.addWidget(identify_parameters(settings_widget(self.parameter_root, [*specs, *drawing, *live])), 1)
        self.memory_row = MemoryRow()
        self.memory_row.undo.clicked.connect(self._memory_undo)
        self.memory_row.cancel.clicked.connect(self._memory_cancel)
        self.memory_row.cancel.setEnabled(bool(self.job_id))
        layout.addWidget(self.memory_row)
        self._memory_under, self._memory_logged = None, None
        self.parameter_root.sigTreeStateChanged.connect(self._memory_soon)
        self._memory_check()
        self.rerun_button = identify(QPushButton("Rerun with these settings"), "plot_rerun")
        self.rerun_button.setEnabled(bool(specs) and not self._memory_refused)
        self.rerun_button.clicked.connect(self.run)
        layout.addWidget(self.rerun_button)
        layout.addWidget(self.status_label)
        self.presets = None
        if specs:
            from helab.views.plots.presets import PresetBar
            self.presets = PresetBar(self)
            layout.insertWidget(1, self.presets)

    def _empty_page(self) -> None:
        """Take the page's contents out (its Plot info, with the input line, and its status line stay, to be
        placed again)."""
        tab = self._page
        layout = tab.layout() if tab is not None and not sip.isdeleted(tab) else None
        while layout is not None and (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None and widget not in (self.plot_info, self.status_label):
                widget.hide()
                widget.deleteLater()
        self.parameter_root, self.txy_row, self.presets, self.memory_row = None, None, None, None

    @property
    def job_id(self) -> str:
        """The run in flight ("" for none): the memory warning's Cancel follows it."""
        return self._job_id

    @job_id.setter
    def job_id(self, value: str) -> None:
        self._job_id = value
        row = getattr(self, "memory_row", None)
        if row is not None and not sip.isdeleted(row):
            row.cancel.setEnabled(bool(value))

    # The memory warning (``memory_row``)

    def _ram_budget(self) -> int:
        """HeLab's RAM budget in bytes, 0 when unknown (no plot area: tests of the plot alone)."""
        return self.budget.cache.max_data_bytes if self.budget is not None else 0

    def _ram_limits(self) -> RamLimits:
        """HeLab's RAM limits (Settings → Cache › RAM limits); the defaults with no plot area."""
        return self.budget.cache.ram_limits if self.budget is not None else DEFAULT_LIMITS

    def _total_ram(self) -> int:
        """The computer's RAM in bytes, as the cache measured it; 0 when unknown (no plot area)."""
        return self.budget.cache.total_ram if self.budget is not None else 0

    def _estimate(self, values: Mapping[str, Any]) -> int:
        """The script's memory estimate for ``values`` in bytes (``estimated_bytes``), 0 for none."""
        estimate = self._hook("estimated_bytes", 0, values)
        return estimate if isinstance(estimate, int) and not isinstance(estimate, bool) else 0

    def _refusal(self, values: Mapping[str, Any]) -> str:
        """Why a run with ``values`` mustn't start (its estimate over the stop share of RAM), "" when it may."""
        estimate, total, limits = self._estimate(values), self._total_ram(), self._ram_limits()
        return refused_text(estimate, total, limits.analysis_stop) if analysis_refused(estimate, total, limits) else ""

    def _memory_soon(self, *_: Any) -> None:
        if not self.is_closed:
            self._memory_timer.start()

    def _memory_check(self) -> None:
        """The row from the settings as set: shown while their estimate reaches the warning share of the RAM
        budget (Undo back to the settings last under it), hidden otherwise; logged once per change of
        settings."""
        row = self.memory_row
        if self.is_closed or row is None or sip.isdeleted(row) or self.parameter_root is None:
            return
        values = self.values()
        estimate = self._estimate(values)
        budget, total, limits = self._ram_budget(), self._total_ram(), self._ram_limits()
        refused = analysis_refused(estimate, total, limits)
        self._memory_refused = refused
        button = getattr(self, "rerun_button", None)
        if button is not None and not sip.isdeleted(button):
            button.setEnabled(bool(self.script.parameters(self.action)) and not refused)
        if refused:
            text = refused_text(estimate, total, limits.analysis_stop)
            row.show_refusal(text, self._memory_changes(values))
        elif estimate_over(estimate, budget, limits):
            text = estimate_text(estimate, budget)
            row.show_warning(text, self._memory_changes(values))
        else:
            self._memory_under, self._memory_logged = values, None
            row.hide()
            return
        key = f"{budget}:{total}:{limits!r}:{sorted(values.items())!r}"
        if key != self._memory_logged:
            self._memory_logged = key
            logging.warning("%s (%s): %s%s", self.name, self.instance_id, text, "" if refused else "; it still runs")

    def _memory_changes(self, values: Mapping[str, Any]) -> str:
        """What Undo puts back: each setting changed since the settings last under the warning ("" for none)."""
        under = self._memory_under
        if under is None:
            return ""
        titles = {spec.name: spec.title for spec in self.script.parameters(self.action)}

        def shown(value: Any) -> str:
            return f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else str(value)
        return "; ".join(f"{titles.get(name, name)} {shown(under[name])} (now {shown(value)})"
                         for name, value in values.items() if name in under and under[name] != value)

    @pyqtSlot()
    def _memory_undo(self) -> None:
        """The settings changed since they were last under the warning, put back."""
        root, under = self.parameter_root, self._memory_under
        if self.is_closed or root is None or under is None:
            return
        values = self.values()
        for spec in self.script.parameters(self.action):
            if spec.name in under and values.get(spec.name) != under[spec.name]:
                parameter_of(root, spec).setValue(under[spec.name])
        self._memory_check()

    @pyqtSlot()
    def _memory_cancel(self) -> None:
        if not self.is_closed and self.job_id:
            self._cancel_run()

    def values(self) -> Dict[str, Any]:
        """The analysis's parameters as set (not the plot's Live settings)."""
        root = self.parameter_root
        return tree_values(root, self.script.parameters(self.action)) if root is not None else {}

    def backend(self) -> str:
        """The library the plot is drawn with (Drawing › Library), "" when the script names none."""
        specs = backend_specs(self.script.backends(self.action))
        root = self.parameter_root
        if not specs:
            return ""
        return str(tree_values(root, specs)[BACKEND]) if root is not None else str(specs[0].default)

    def live_values(self) -> Dict[str, Any]:
        root = self.parameter_root
        return tree_values(root, live_specs(self.policy)) if root is not None else {}

    def run(self) -> None:
        """Run with the settings shown, on the newest data the plot has (what waits for it while
        it follows Live, else its own); a run in flight is cancelled, its settings are old. A
        reopened plot still waiting for its folder's data looks for it again (RAM, then the disk
        cache) instead: deliberately, so its data under another data root is taken too."""
        if self.is_closed:
            return
        commit_pending_text()  # Text being typed (e.g. mask circles) counts for a deliberate run.
        if self.waiting():
            assert self._wait is not None
            self._wait.look(deliberate=True)
            return
        if self._own_waits:
            self._load_own_choice()  # Deliberately: reading the folder is the user's word (D4).
            return
        if self.released is not None and not self.job_id:
            # Its data was released: drawn again from RAM or the disk cache, with these settings.
            if self._reload_owner:
                self._reload_values = self.values()
            else:
                self.reload(self.values(), deliberate=True)
            return
        if self.job_id:
            self._cancel_run()
        self._submit(self.follow.latest, one_off=True)

    # Saved results (result caching R2, ``helab.views.plots.cached_results``): set on the first run
    # that may use them.
    _cached_link: Optional[CachedRuns] = None
    # The amber line's note while an outdated saved result shows (the run replacing it goes on), and
    # what the disk cache said of the last run (not saved, couldn't be read) for the status line.
    _cache_note = ""
    _cache_status = ""
    # What applying saved settings did, for a script with no parameters (``note_saved``): on the
    # status line, after each run too.
    _reopen_note = ""
    # The amber line's note when the last run's result couldn't be saved because its drive
    # couldn't be checked (``CachedRuns``' ``warn``); a new run or a save clears it.
    _save_note = ""

    def _cancel_run(self) -> None:
        """Cancel the run in flight, or its disk-cache lookup."""
        if self._cached_link is not None:
            self._cached_link.forget(self.job_id)
        self.runner.cancel(self.job_id)

    def _cached_runs(self) -> CachedRuns:
        if self._cached_link is None:
            self._cached_link = CachedRuns(self._cache(), self.script, self.action, self.name,
                                           found=self._cached_found, run=self._cached_run, saved=self._cached_saved,
                                           note=self._cached_status, closed=lambda: self.is_closed,
                                           removed=self._cached_removed, evicted=self._cached_evicted,
                                           notice=self._cached_notice, warn=self._cached_warning)
        return self._cached_link

    def _submit(self, view: DatasetView, values: Optional[Dict[str, Any]] = None, *, reloading: bool = False,
                constants: Optional[Mapping[str, Mapping[str, float]]] = None, live: bool = False,
                one_off: bool = False) -> None:
        """Run on ``view``. A ``one_off`` run (the user's: Rerun, the first run, a reload, a reopened
        plot's; never Live's) of a script whose results may be saved looks itself up in the disk
        cache first (R2). Held while its script reloads: nothing is submitted (what waits stays)."""
        self._follow_timer.stop()
        if self._held:
            self.status_label.setText("Waiting for its script to reload…")
            return
        if not reloading:
            self._reload_note = ""
        try:
            values = self.values() if values is None else values
        except Exception as error:  # The script's parameters() (a Qt slot: never raised from here).
            logging.exception("Parameters of %s failed", self.name)
            self.status_label.setText(f"Failed: {error}")
            return
        if refusal := self._refusal(values):
            # Over the analysis stop's share of RAM (Settings → Cache › RAM limits): nothing is submitted, Live's
            # reruns and reloads included; the settings page says so (``_memory_check``), with Undo.
            # (Logged once per change of settings, by ``_memory_check``.)
            self.status_label.setText(f"Not run: {refusal.removesuffix(': not run')}")
            self._memory_soon()
            return
        if constants is None:
            constants = self.constant_layers(view.identity.source_path)
        link = self._cached_runs() if one_off and not live else None
        cached = link is not None and link.supported() and not link.off_reason(view)
        if link is not None and self.dock_widget is not None and not sip.isdeleted(self.dock_widget):
            # The source line's mark: this plot's runs are looked up and saved (``disk cache reuse on``).
            self.dock_widget.setProperty("plotReuse", cached)
        context = self.runner.prepare(self.script, self.metadata, self.action, view, values, constants,
                                      owner=self.instance_id, live=live, to_cache=cached,
                                      ram_budget=self._ram_budget(), ram_limits=self._ram_limits())
        waiting = cached and link is not None and link.start(context)
        if not waiting:
            try:
                self.runner.enqueue(self.script, context)
            except RuntimeError as error:  # The runner is stopping: HeLab is closing.
                if link is not None:
                    link.forget(context.job_id)
                self.status_label.setText(str(error))
                return
        self._cache_status = ""
        self._save_note = ""
        self.job_id, self._job_view = context.job_id, view
        self._runs.append(context.job_id)
        self.follow.start(view)
        self.status_label.setText(f"Looking in the disk cache ({context.job_id})…" if waiting
                                  else f"Running ({context.job_id})…")
        self._show_constant_titles(context.resolved_constants)
        self._show_follow()

    def _cached_run(self, context: AnalysisContext) -> None:
        """Nothing saved matched exactly: the run computes now."""
        if self.is_closed or context.job_id != self.job_id:
            return
        try:
            self.runner.enqueue(self.script, context)
        except RuntimeError as error:  # The runner is stopping: HeLab is closing.
            self.job_id = ""
            self.follow.end(time.monotonic())
            self.status_label.setText(str(error))
            return
        if self._cache_note:
            self.status_label.setText(f"Showing a saved result; rerunning ({context.job_id})…")
        else:
            self.status_label.setText(f"Running ({context.job_id})…")

    def _cached_found(self, context: AnalysisContext, result: AnalysisResult) -> None:
        """A saved result for the run: an exact match is its result (the run is skipped); an
        outdated one shows while the run goes on."""
        if self.is_closed or context.job_id != self.job_id:
            return
        if not result.outdated:
            self.runner.results.add(result)
            self._finished(result)
            return
        specs = self.script.parameters(self.action)
        warnings = "; ".join(self._hook("parameter_warnings", [], result.parameters))
        try:
            content = self._updated(result) or self._draw(result)
        except Exception:
            logging.exception("Could not draw %s's saved result", self.name)
            return
        if self.shown is not None and self.shown.job_id != result.job_id:
            self._forget_run(self.shown.job_id)
        self.shown = result
        if self.released is not None:
            self.reloaded_at = time.monotonic()
        self.released = None
        when = datetime.fromtimestamp(result.finished_at).strftime("%Y-%m-%d %H:%M") if result.finished_at else "?"
        self._cache_note = f"saved result from {when} is outdated ({'; '.join(result.outdated)}){RERUNNING}"
        self._show_content(content, result, specs, warnings)

    def _cached_saved(self, result: AnalysisResult, size: int) -> None:
        """The run's result is now in the disk cache: its record says so; a large one is said."""
        if self._cache_status in (PENDING_NOTE, VERIFY_NOTE):
            self._cached_status("")  # Saved after Make room, or once its drive was checked.
        if self._save_note:
            self._cached_warning("")
        if size > result_cache.LARGE_RESULT_BYTES and self.workspace is not None:
            self.workspace.notice(f"Saved {self.name} ({self.view.identity.name}) in the disk cache: {byte_size(size, 'disk')}")
        shown = self.shown
        if shown is None or shown.job_id != result.job_id or self.released is not None:
            return
        self.shown = replace(shown, policy=DISK_CACHED)
        if self.result is shown:
            self.result = self.shown
        content = self._content
        if content is not None and not sip.isdeleted(content):
            specs = self.script.parameters(self.action)
            self._show_content(content, self.shown, specs,
                               "; ".join(self._hook("parameter_warnings", [], self.shown.parameters)))

    def _cached_removed(self, paths: Optional[List[str]]) -> None:
        """Clear cached analysis removed the folder's saved results: the record says RAM only again."""
        shown = self.shown
        if (shown is None or shown.policy != DISK_CACHED or self.released is not None
                or (paths is not None and FolderCache.key(self.path) not in paths)):
            return
        self.shown = replace(shown, policy=RAM_ONLY)
        if self.result is shown:
            self.result = self.shown
        content = self._content
        if content is not None and not sip.isdeleted(content):
            self._show_content(content, self.shown, self.script.parameters(self.action),
                               "; ".join(self._hook("parameter_warnings", [], self.shown.parameters)))

    def _cached_evicted(self, job_id: str) -> None:
        """Make room removed this run's saved result for another: the record says RAM only again."""
        shown = self.shown
        if shown is not None and shown.job_id == job_id:
            self._cached_removed(None)

    def _cached_notice(self, text: str) -> None:
        """What the disk cache says of the run in the status bar (a one-time notice)."""
        if self.workspace is not None and not self.is_closed:
            self.workspace.notice(text)

    def _cached_warning(self, text: str) -> None:
        """The disk cache's note in the plot's amber line ("" clears it)."""
        self._save_note = text
        if not self.is_closed:
            self._show_follow()

    def _cached_status(self, text: str) -> None:
        """What the disk cache said of the run (not saved, couldn't be read, waiting for an answer): on
        the status line, in place of what it said before ("" clears it); other warnings stay."""
        previous, self._cache_status = self._cache_status, text
        if self.is_closed:
            return
        parts = [part for part in self.status_label.text().split(" · ") if part and part != f"⚠ {previous}"]
        self.status_label.setText(" · ".join([*parts, *([f"⚠ {text}"] if text else [])]))

    @pyqtSlot(object)
    def _finished(self, result: AnalysisResult) -> None:
        # A slot (no PyQt proxy object): closing disconnects it at once, not at a later deletion.
        if self.is_closed or result.job_id != self.job_id:
            if result.job_id in self._runs and (self.shown is None or self.shown.job_id != result.job_id):
                self._forget_run(result.job_id)  # A run another has replaced, that ended all the same.
            return
        # Its render and update don't open a modal box (``gui_delivery.outside``, GT-1).
        with gui_delivery.delivering("analysis"):
            self._ended(result)

    def _ended(self, result: AnalysisResult) -> None:
        if self._cached_link is not None:
            self._cached_link.finished(result)  # Saves a completed result packed for the disk cache.
        if result.packed is not None:
            result = replace(result, packed=None)
        self.job_id = ""
        self.follow.end(time.monotonic())
        view, self._job_view = self._job_view, None
        # The run an outdated saved result waited for has ended (failed, cancelled or not shown): it stays.
        self._cache_note = self._cache_note.removesuffix(RERUNNING)
        if self.released is not None:
            self.released.set_state("")  # A reload's run ended; a failure shows in the amber line.
        if result.state == "cancelled":
            self.status_label.setText("Cancelled")
            self._still_released()
            self._show_follow()
            return
        if not self.follow.on and view is not None and view.key != self.follow.ran.key:
            # A Live rerun that started before Follow Live went off: the plot stays pinned.
            self.status_label.setText(f"Pinned at rev {self.follow.ran.revision}: "
                                      f"the run on rev {view.revision} isn't shown")
            self._forget_run(result.job_id)
            self._still_released()
            self._show_follow()
            return
        self.result = result
        specs = self.script.parameters(self.action)
        warnings = "; ".join(self._hook("parameter_warnings", [], result.parameters))
        content: Optional[QWidget] = None
        error = result.error if result.state == "failed" else ""
        if result.state == "completed":
            self._show_detected(result)
            try:
                content = self._updated(result)
                if content is None:
                    content = self._draw(result)
            except Exception as exc:
                logging.exception("Could not draw %s", self.name)
                error = f"could not draw it: {exc}"
        if self.budget is not None:
            self.budget.schedule()
        if error:
            self.status_label.setText(f"Failed: {error}")
            if self.shown is not None:
                # The last plot stays; the error shows above it until a run succeeds.
                self.error = f"rev {result.input.revision} failed: {error} · showing rev {self.shown.input.revision}"
                if self.shown.job_id != result.job_id:
                    self._forget_run(result.job_id)
                self._still_released()
                self._show_follow()
                self._follow_next()
                return
            content = self._message(f"{self.name} failed: {error}")
        else:
            self.status_label.setText(" · ".join(filter(None, (self._reopen_note,
                                                               f"⚠ {warnings}" if warnings else "",
                                                               self._cache_status and f"⚠ {self._cache_status}"))))
        assert content is not None
        self.error = ""
        if self.shown is not None:
            # (An outdated saved result shown while its run went on has the run's own id.)
            if self.shown.job_id != result.job_id:
                self._forget_run(self.shown.job_id)
            self.shown = None
        if result.state == "completed" and not error:
            self._cache_note = ""  # An outdated saved result shown meanwhile is replaced.
            self.shown, self._shown_view = result, view
            self.runner.results.pin(result.job_id)
            if self.released is not None:
                self.reloaded_at = time.monotonic()
            self.released = None  # Drawn again: its picture goes.
            self._nowhere = False
        self._check_constants()
        self._show_content(content, result, specs, warnings, view)
        self._follow_next()

    def _still_released(self) -> None:
        """A run ended without drawing while the plot is released (a reload failed or was
        cancelled): it keeps no data, so the data that run had goes (it couldn't be freed
        otherwise: a released plot isn't released again)."""
        if self.released is not None and self.follow.ran.event_count:
            self.follow.ran = hollow(self.follow.ran)
            if self.budget is not None:
                self.budget.schedule()

    def _updated(self, result: AnalysisResult) -> Optional[QWidget]:
        """The plot drawn, showing ``result`` in place (the script's ``update``), or None."""
        drawn = self._content
        if (self.shown is None or self.released is not None or drawn is None or sip.isdeleted(drawn)
                or self._drawn_with != self.backend()):
            return None
        with timed_hook(self.name, self.script, "update"):
            updated = self.script.update(drawn, result)
        return drawn if updated else None

    def _draw(self, result: AnalysisResult) -> QWidget:
        """``result``'s plot drawn anew, with the library chosen."""
        backend = self.backend()
        with timed_hook(self.name, self.script, f"draw ({backend})" if backend else "render"):
            content = self.script.draw(result, backend) if backend else self.script.render(result)
        self._drawn_with = backend
        return content

    def _backend_changed(self) -> None:
        """Another library: the plot shown is drawn again with it, from its result (no rerun). A
        released plot is drawn with it when it reloads."""
        result = self.shown
        if self.is_closed or result is None or self.released is not None or self._drawn_with == self.backend():
            return
        specs = self.script.parameters(self.action)
        warnings = "; ".join(self._hook("parameter_warnings", [], result.parameters))
        try:
            content = self._draw(result)
        except Exception as exc:
            logging.exception("Could not draw %s with %s", self.name, self.backend())
            self.status_label.setText(f"Failed: could not draw it with {self.backend()}: {exc}")
            return
        self._show_content(content, result, specs, warnings)

    def _show_content(self, content: QWidget, result: AnalysisResult, specs: List[Any], warnings: str,
                      view: Optional[DatasetView] = None) -> None:
        """Show ``result``'s plot ``content``; ``view``: the data it ran on (default: the shown result's,
        none for an outdated saved result's, which is no data a tab shows)."""
        self._content = content
        if view is None and result is self.shown and not result.outdated:
            view = self._shown_view
        if self.dock_widget is None:
            content.deleteLater()
            return
        if self.workspace is not None:
            chosen, settings = self._hook("describe_run", ("", ""), result.parameters, self.view)
            record = describe(without_constants(specs), result.parameters, every=True)
            # What the run warns of, each in full (the dock's line counts them, "⚠ N", and its tooltip lists them):
            # the lists as they come, then each other warning its descriptions hold (``flags``).
            constants = result.resolved_constants
            listed = [*(self._hook("parameter_warnings", [], result.parameters) if warnings else ()),
                      *(constants.notes if constants is not None else ())]
            flagged = [*listed, *flags(chosen, listed), *flags(settings, listed)]
            if constants is not None:
                # The constants not at their defaults (all of them, with origins, are in the record).
                used = describe_constants(constants, result.constant_keys)
                settings = " · ".join(filter(None, (settings, used and f"constants: {used}",
                                                    *(f"⚠ {note}" for note in constants.notes))))
            found = self._hook("result_record", [], result) if result.state == "completed" else []
            if found:
                record = "\n".join((record, *found))
            if self._drawn_with:
                record = f"{record}\nDrawn with {self._drawn_with}"
            if result.state == "completed":
                described = self._hook("describe_result", "", result)
                flagged.extend(flags(described, listed))
                settings = " · ".join(filter(None, (settings, described)))
            if warnings:
                settings = " · ".join(filter(None, (settings, f"⚠ {warnings}")))
                record = f"{record}\nWarning: {warnings}"
            self.workspace.set_plot_result(self.dock_widget, content, result, settings, record, chosen, view,
                                           not self.on_tab_choice(), list(dict.fromkeys(flagged)))  # (Once each.)
        elif self.dock_widget.widget() is not content:
            old = self.dock_widget.widget()
            self.dock_widget.setWidget(content)
            if old is not None:
                old.deleteLater()
        self._show_follow()

    def _hook(self, name: str, fallback: Any, *args: Any) -> Any:
        """The script's ``name`` hook for this action, or ``fallback`` if it raises (logged): these run
        in Qt slots, where an exception from a user's script would abort the app."""
        try:
            with timed_hook(self.name, self.script, name):
                return getattr(self.script, name)(self.action, *args)
        except Exception:
            logging.exception("%s of %s failed", name, self.name)
            return fallback

    def _show_detected(self, result: AnalysisResult) -> None:
        """Put what the run found into the settings (they don't rerun it), except a setting changed
        since the run started (what was typed meanwhile stays) or already holding the value."""
        root = self.parameter_root
        if root is None:
            return
        specs = {spec.name: spec for spec in self.script.parameters(self.action)}
        for name, value in self._hook("detected_parameters", {}, result).items():
            if name in specs:
                parameter, value = parameter_of(root, specs[name]), specs[name].coerce(value)
                if parameter.value() == result.parameters.get(name) and parameter.value() != value:
                    parameter.setValue(value)

    # Presets and reopening (helab/views/plots/presets.py, arrangement.py)

    def script_ref(self) -> ScriptRef:
        return ScriptRef.of(self.metadata.identity(), self.action, self.metadata.name)

    def apply_saved(self, saved: SavedPlot | ScriptPreset, kept: str, what: str = "Reopened") -> PlotCheck:
        """Put saved settings into the plot's settings: each that fits the script now (``check_plot``);
        the others aren't applied, named in the Presets row's note (one line, the rest in its tooltip),
        ``kept`` as they are ("at the script's defaults" for a plot just opened, "left as they were"
        for an open one). An edit like any other: it reruns only as an edit would (a library
        draws the plot again)."""
        root = self.parameter_root
        specs = self.script.parameters(self.action)
        backends = self.script.backends(self.action)
        profiles = {name: file_tag(profile) for name, profile in known_profiles().items()}
        check = check_plot(saved, self.metadata.identity(), specs, backends, live_specs(self.policy), profiles)
        if root is None:
            return check
        for spec in specs:
            if spec.name in check.values:
                parameter_of(root, spec).setValue(check.values[spec.name])
        if check.backend:
            for spec in backend_specs(backends):
                parameter_of(root, spec).setValue(check.backend)
        for spec in live_specs(self.policy):
            if spec.name in check.live:
                parameter_of(root, spec).setValue(check.live[spec.name])
        if isinstance(saved, SavedPlot):
            self.set_txy_keep(saved.txy_keep)
        if check.txy is not None:  # (None: none saved, or it doesn't fit. A preset without one leaves it: D2.)
            self._apply_txy(check.txy)
        if isinstance(saved, ScriptPreset):
            self.note_saved(f"Preset “{saved.name}”", check, kept)
        else:  # Reopened (or reloaded): said only if a setting wasn't restored, or the script changed.
            self.note_saved(what, check, kept, quiet=True)
        return check

    def note_saved(self, what: str, check: PlotCheck, kept: str, quiet: bool = False) -> None:
        """Say what applying saved settings did (``PresetBar.set_note``) in the Presets row, or, for a
        script with no parameters (no Presets row), on the plot's status line (Tony, 2026-10-26):
        e.g. "Reopened · Library not restored", kept there after its runs."""
        if self.presets is not None:
            self.presets.set_note(what, check, kept, quiet=quiet)
            return
        summary = check.summary(kept)
        if quiet and not summary:
            return
        self._reopen_note = " · ".join(filter(None, (f"{what} applied" if not quiet else what, summary)))
        self.status_label.setText(self._reopen_note)
        self.status_label.setToolTip(check.details() or self._reopen_note)

    def txy_saved(self) -> Optional[TxyChoice]:
        """Its TXY choice as its records save it (None while "Keep this plot's TXY choice" is off)."""
        if not self.txy_keep:
            return None
        return TxyChoice.of_list(self.txy_list, known_names())

    def set_txy_keep(self, keep: bool) -> None:
        """Keep this plot's TXY choice (its row's Keep box)."""
        self.txy_keep = bool(keep)
        box = self.txy_row.keep_box if self.txy_row is not None and not sip.isdeleted(self.txy_row) else None
        if box is not None and box.isChecked() != self.txy_keep:
            box.blockSignals(True)
            box.setChecked(self.txy_keep)
            box.blockSignals(False)

    def _keep_changed(self, keep: bool) -> None:
        self.txy_keep = bool(keep)

    def _apply_txy(self, choice: TxyChoice) -> None:
        """A saved TXY choice: an open plot switches to it (as choosing it in its row does); a plot still
        waiting for its folder's data takes it as its choice (it loads it when its data is found)."""
        entries = choice.tokens()
        if self.result is None and not self.job_id and is_waiting(self.follow.ran):
            self.txy_list = entries
            self._show_txy()
            return
        self.set_txy_list(entries)

    def saved_plot(self) -> SavedPlot:
        """The plot as an arrangement records it (its place is added by ``arrangement.capture``)."""
        view = self.view
        dock = self.dock_widget
        open_, width = ((dock.settings.is_open, dock.settings.open_width) if isinstance(dock, AnalysisDock)
                        else (False, 0))
        commit_pending_text()
        return SavedPlot(self.script_ref(), view.identity.source_path, view.identity.root_key, self.values(),
                         self.backend(), self.live_values(), self.instance_id, f"{self.name} ({self.instance_id})",
                         open_, width, preset=self.preset_from[0], preset_saved_at=self.preset_from[1],
                         txy=self.txy_saved(), txy_keep=self.txy_keep)

    def waiting(self) -> bool:
        """Reopened and still waiting for its folder's data (no run yet)."""
        return self._wait is not None and self.result is None and not self.job_id and is_waiting(self.follow.ran)

    @pyqtSlot(object)
    def run_reopened(self, view: DatasetView) -> None:
        """The one place a reopened plot decides to run: its folder's data was found (in RAM or
        the disk cache, ``FolderWait``), so it runs on it with its settings, as the user's first run
        does: a result saved for exactly these settings and data shows instead (R2)."""
        if self.is_closed or not self.waiting():
            return
        message = self._waiting_message
        self._end_wait()
        if self.on_tab_choice():
            self._submit(view, one_off=True)
            return
        # Its own TXY choice: a dataset of the folder it loads itself (RAM only, never in the disk cache).
        if self._folder_read():
            self._load_source()
            return
        self._own_waits = True  # D4: never the folder by itself.
        text = f"Select {view.identity.name}, or Rerun, to load {self.txy_label()}"
        if message is not None and not sip.isdeleted(message):
            message.setText(text)
        self.status_label.setText(text)
        self._cache().datasetChanged.connect(self._own_folder_changed)
        self._show_follow()

    def _folder_read(self) -> bool:
        """Whether HeLab has read the plot's folder this session (D4): listed it, or loaded or checked its
        data against it (a cached read alone doesn't count)."""
        cache = self._cache()
        path = cache.key(self.path)
        if path in cache.snapshots:
            return True
        dataset = cache.current_dataset(path) or cache.latest_dataset(path)
        return dataset is not None and cache.verified(dataset) and math.isfinite(
            float(dataset.metadata.get("checked_at", -math.inf)))

    @pyqtSlot(str)
    def _own_folder_changed(self, path: str) -> None:
        """While its own choice waits: a tab's load of its folder (which read it) lets it load its choice."""
        cache = self._cache()
        if self._own_waits and not self.is_closed and path == cache.key(self.path) and self._folder_read():
            self._load_own_choice()

    def _load_own_choice(self) -> None:
        if self._own_waits:
            self._own_waits = False
            try:
                self._cache().datasetChanged.disconnect(self._own_folder_changed)
            except TypeError:
                pass
        self._load_source()

    def _look_again(self) -> bool:
        """Still waiting as reopened: its folder's data is looked for again (``FolderWait``, under its
        rules), never taken from Live here: only ``run_reopened`` runs it. True if so."""
        if not self.waiting():
            return False
        assert self._wait is not None
        self._wait.look()
        return True

    @pyqtSlot(str)
    def _waiting_noted(self, text: str) -> None:
        message = self._waiting_message
        if message is not None and not sip.isdeleted(message) and self.waiting():
            message.setText(text)
            self.status_label.setText(" · ".join(filter(None, (self._reopen_note, text))))
        self._show_follow()

    def _end_wait(self) -> None:
        wait, self._wait = self._wait, None
        if wait is not None:
            for signal, slot in ((wait.found, self.run_reopened), (wait.noted, self._waiting_noted)):
                try:
                    signal.disconnect(slot)
                except TypeError:
                    pass
            wait.stop()
        self._waiting_message = None

    # Live scripts (helab/views/plots/script_tree.py reloads a folder's scripts)

    def hold_for_reload(self) -> None:
        """Its script's folder is about to reload: its run in flight is cancelled (it ran the old code)
        and it submits nothing until ``adopt_script`` or ``keep_script``; what Live brings meanwhile
        waits, as for a run in flight."""
        if self.is_closed:
            return
        self._held = True
        if self.job_id:
            self._cancel_run()

    def adopt_script(self, metadata: ScriptMetadata, script: DatasetAnalysis) -> bool:
        """Run on the reloaded code of its script: its settings page is made again from the new script
        (in place: the dock, its place, number and the page's window stay), the settings it had are put
        back where they still fit (``check_plot``; one that was removed, retyped or no longer fits starts
        at the new default, named in the Presets row's note, "Reloaded · ⚠ …"), and it reruns, drawn
        anew. A waiting (reopened) plot keeps waiting, also one waiting to load its own TXY choice (D4); a
        released one reloads as Rerun would. If the new
        script's hooks fail, it keeps the old code (``keep_script``). Whether it took the new code."""
        if self.is_closed:
            return False
        try:  # The new script's hooks, before anything changes.
            policy, constant_keys = script.live_policy(self.action), script.constant_keys(self.action)
        except Exception as error:
            logging.exception("%s: its reloaded script failed", metadata.name)
            self.keep_script(f"{type(error).__name__}: {error}")
            return False
        commit_pending_text()
        saved = self.saved_plot()
        old = (self.metadata, self.script, self.policy, self.constant_keys)
        if self.job_id:  # (A disk-cache lookup in flight: forgotten; a run has ended before a reload.)
            self._cancel_run()
            self.job_id = ""
            self.follow.end(time.monotonic())
        self._swap_script(metadata, script, policy, constant_keys)
        try:
            self._rebuild_page()
        except Exception as error:  # The new script's parameters(), backends() or minimum_size().
            logging.exception("%s: its reloaded script's settings failed", metadata.name)
            self._swap_script(*old)
            self._rebuild_page()
            self.keep_script(f"{type(error).__name__}: {error}")
            return False
        try:
            old[1].plot_closed(self.action, self.instance_id, self.path)  # What the old code kept for it.
        except Exception:
            logging.exception("%s: plot_closed failed", self.name)
        # Its saved script reference is the new one's, so a reload isn't "another copy"; a new version says so.
        ref = self.script_ref()
        self.apply_saved(replace(saved, script=replace(saved.script, file_hash=ref.file_hash)),
                         "at the script's defaults", what="Reloaded")
        self._held, self._script_note = False, ""
        self._cached_link = None
        self._content, self._drawn_with = None, ""  # Drawn anew by the new code (not its update).
        self._retitle()
        if self.waiting() or self._own_waits:
            # Still waiting for its data, or to load its own TXY choice: a reload isn't the user's word to
            # read its folder (D4); a select of the folder or Rerun still is.
            self._show_follow()
            return True
        self.run()
        return True

    def keep_script(self, why: str) -> None:
        """Its script didn't reload (``why``: the file's error, its class or action gone, its folder
        removed): it keeps the code it has and its last result, says so in amber, and goes on (Rerun
        and Live run the code it has) until a reload gives it new code. A plot that has no result yet runs it
        now."""
        if self.is_closed:
            return
        when = self.code_loaded_at
        loaded = f" loaded at {datetime.fromtimestamp(when).strftime('%H:%M')}" if when else ""
        self._script_note = f"⚠ Script didn't reload ({why}): still running the code{loaded}"
        self._held = False
        self.status_label.setText(self._script_note)
        self.status_label.setToolTip("Fix the script and Reload it in the Scripts panel (its load error is "
                                     "listed there); meanwhile Rerun and Live run the code this plot has.")
        self._show_follow()
        if self.job_id or self.waiting():
            return
        if self.shown is None and not self._own_waits:
            # Held before its first run (opened while its folder was tested or waited to reload, or that run
            # cancelled by the reload): it runs the code it keeps now (C4-1; no import of it follows).
            self.run()
        else:
            self._follow_next()  # What waited while it was held.

    def _swap_script(self, metadata: ScriptMetadata, script: DatasetAnalysis, policy: LivePolicy,
                     constant_keys: Tuple[str, ...]) -> None:
        had_constants = bool(self.constant_keys)
        self.metadata, self.script, self.name = metadata, script, metadata.name
        self.policy, self.constant_keys = policy, tuple(constant_keys)
        self.follow.policy = policy
        cache = self._cache()
        if had_constants and not self.constant_keys:
            try:
                cache.constantsChanged.disconnect(self._constants_changed)
            except TypeError:
                pass
        elif self.constant_keys and not had_constants:
            cache.constantsChanged.connect(self._constants_changed)

    def _rebuild_page(self) -> None:
        self._empty_page()
        if self._page is not None and not sip.isdeleted(self._page):
            self._fill_page(self._page)
            if self.budget is not None:
                self.budget.schedule()

    def _retitle(self) -> None:
        """The dock's and the page's title after a reload (a script may be renamed)."""
        dock = self.dock_widget
        if dock is not None and not sip.isdeleted(dock):
            dock.setWindowTitle(f"{self.name} ({self.instance_id})")
        self._show_follow()

    # Constants (F0b)

    def constant_layers(self, path: Optional[str] = None) -> Dict[str, Dict[str, float]]:
        """The lab and folder layers a run on ``path`` (default: the plot's folder) takes now, from
        memory (``AnalysisContext.constants``): Settings → Lab parameters, and the folder's own or
        inherited values (``FolderCache.effective_folder_constants``)."""
        cache = self._cache()
        return {"lab": dict(cache.lab_constants), "folder": cache.effective_folder_constants(path or self.path)}

    def resolve_constants(self, values: Dict[str, Any], path: Optional[str] = None) -> Optional[ResolvedConstants]:
        """What a run with ``values`` on ``path`` would resolve now (the script's ``run_constants``
        on ``constant_layers``); None if the plot uses no constants."""
        if not self.constant_keys:
            return None
        return self.script.run_constants(self.action, values, self.constant_layers(path))

    @pyqtSlot(str)
    def _constants_changed(self, path: str) -> None:
        """A lab value ("") or a folder's own values changed: this plot's, if it is that folder or below."""
        mine = self.path
        if self.is_closed or (path and path != mine and not mine.startswith(path.rstrip(os.sep) + os.sep)):
            return
        self._check_constants()
        self._show_follow()

    def _check_constants(self) -> None:
        """Mark the plot when the constants it would use now differ from those its plot was drawn
        with (open decision 5, proposed): it keeps its plot until Rerun or the next Live update."""
        shown = self.shown
        if shown is None or shown.resolved_constants is None:
            self._constants_note = ""
            return
        try:
            now = self.resolve_constants(dict(shown.parameters))
        except Exception:
            logging.exception("Constants of %s: not compared", self.name)
            now = None
        if now is None:
            self._constants_note = ""
            return
        # The keys the shown run used (``run_constant_keys``): another one changing doesn't concern it.
        changed = changed_keys(shown.resolved_constants, now, shown.constant_keys)
        self._constants_note = (f"constants changed ({', '.join(TABLE[key].title for key in changed)}): "
                                "Rerun to use them") if changed else ""
        self._show_constant_titles(now)

    def _show_constant_titles(self, constants: Optional[ResolvedConstants]) -> None:
        """Each constant's choice in the settings names the value a run takes and where it comes
        from: "Fall distance h: 0.848 m (folder)"."""
        root = self.parameter_root
        if constants is None or root is None:
            return
        specs = {spec.name: spec for spec in self.script.parameters(self.action)}
        for key in self.constant_keys:
            spec = specs.get(source_name(key))
            if spec is None:
                continue
            parameter = parameter_of(root, spec)
            title = f"{TABLE[key].title}: {value_and_origin(constants, key)}"
            if parameter.opts.get("title") != title:
                parameter.setOpts(title=title)

    # The TXY source (Q6.6)

    def _choice_from(self, choice: str) -> None:
        """The plot's list from a view's choice (``txy_sources.choice_text``: ``mode@tag`` or a list's text),
        unless it is the tab's (then the plot is as the tab). The conversion profile's tag reads as
        ``Conversion``, as a choice made before Q53.2 named it."""
        cache = self._cache()
        if choice == cache.tab_choice():
            return
        entries = txy_sources.parse_list(choice) or txy_sources.parse_list(choice.partition("@")[0])
        if entries is not None:
            tag = cache.convert_profile_tag()
            self.txy_list = tuple(txy_sources.CONVERSION if token == tag else token for token in entries)

    def _txy_context(self) -> tuple[str, str]:
        """The conversion profile's tag and the folder tab's list in short (the row's button and editor)."""
        cache = self._cache()
        tag = cache.convert_profile_tag()
        return tag, txy_sources.summary(cache.folder_list(self.path), tag)

    def txy_choice(self) -> str:
        """The plot's TXY choice as a dataset records it (``FolderCache.dataset_choice``)."""
        cache = self._cache()
        found = cache.resolved(self.txy_list or cache.folder_list(self.path))
        return txy_sources.choice_text(str(found["source"]), str(found.get("profile_tag") or ""))

    def on_tab_choice(self) -> bool:
        """Whether the plot runs on the folder tab's data ("As the folder's tab": whatever choice the tab's
        data was loaded with; a choice made here, even the tab's, is the plot's own dataset)."""
        return self.txy_list is None

    def txy_label(self) -> str:
        cache = self._cache()
        return txy_sources.summary(self.txy_list or cache.folder_list(self.path), cache.convert_profile_tag())

    @property
    def txy_source(self) -> str:
        """The plot's list as a load sends it ("" as the tab; a mode, or a list's text)."""
        return "" if self.txy_list is None else str(self._cache().resolved(self.txy_list)["source"])

    @property
    def txy_profile(self) -> Optional[DetectorProfile]:
        """The profile of a plot's list that is a mode naming one (None: as the tab, Conversion, or a list)."""
        mode = txy_sources.mode_of(self.txy_list) if self.txy_list is not None else None
        return profile_by_tag(mode[1]) if mode is not None and mode[1] not in ("", txy_sources.CONVERSION) else None

    def set_txy_source(self, source: str, profile: str = "") -> None:
        """A mode and a profile's name ("": the conversion profile's) as the plot's list (as the row's pick was
        before Q53.2); ``source`` "": as the tab."""
        if source and source not in txy_sources.SOURCES:
            return
        chosen = known_profiles().get(profile) if profile else None
        self.set_txy_list(txy_sources.list_of(source, file_tag(chosen) if chosen is not None else "")
                          if source else None)

    def set_txy_list(self, entries: Optional[Sequence[str]]) -> None:
        """Run on another TXY choice's data of the plot's folder: the tab's (None: as the tab), else a dataset
        of it the plot loads (RAM only; ``FolderCache`` keeps it apart from the tab's)."""
        entries = tuple(entries) if entries is not None else None
        if self.is_closed or entries is not None and txy_sources.valid_list(entries) is None:
            return
        if entries == self.txy_list:
            return
        self.txy_list = entries
        cache = self._cache()
        if self._own_waits:  # (Chosen again: as choosing it does, it loads now.)
            self._own_waits = False
            try:
                cache.datasetChanged.disconnect(self._own_folder_changed)
            except TypeError:
                pass
        if self._source_owner:
            self._end_source_load(cache)
        if self.on_tab_choice():
            dataset = cache.current_dataset(self.path) or cache.latest_dataset(self.path)
            if dataset is None:
                self.status_label.setText("The folder's data isn't in RAM: load it in its tab, then Rerun.")
            else:
                self._switch_view(view_of(dataset, cache.root_of(dataset.path)))
        else:
            self._load_source()
        self._show_follow()

    def _load_source(self) -> None:
        """Load the folder's dataset of the plot's TXY source (shots it holds already are kept)."""
        if self._source_owner:
            self._source_again = True
            return
        cache = self._cache()
        owner = f"plot-txy:{self.instance_id}:{uuid4().hex}"
        cache.resultReady.connect(self._source_event)
        self._source_owner = owner
        # (Its list, which FolderCache resolves: Conversion, the profiles by tag, Q53.2.)
        txy: Dict[str, Any] = {"list": list(self.txy_list or cache.folder_list(self.path))}
        payload: Dict[str, Any] = {
            txy_sources.TXY_FIELD: txy, "cache": store_options(), "no_cache": True,
            "check_level": cache.check_level, "limits": cache.large_limits(), "deliberate": True,
            "allow_large": True}
        if not cache.submit(owner, 0, self.path, "load", payload, priority=True):
            self._end_source_load(cache)
            self.status_label.setText("Can't load this TXY source now (the I/O queue is full, or HeLab works "
                                      "offline).")
            return
        self.status_label.setText(f"Loading {self.txy_label()}…")

    def _end_source_load(self, cache: FolderCache) -> None:
        owner, self._source_owner = self._source_owner, ""
        if owner:
            try:
                cache.resultReady.disconnect(self._source_event)
            except TypeError:
                pass
            cache.cancel(owner)

    @pyqtSlot(object, object)
    def _source_event(self, request: IORequest, event: Dict[str, Any]) -> None:
        if request.owner != self._source_owner or self.is_closed:
            return
        kind = event.get("kind")
        if kind not in ("loaded", "error", "too_large", "cancelled"):
            return
        cache = self._cache()
        self._end_source_load(cache)
        dataset = event.get("dataset")
        if kind == "loaded" and isinstance(dataset, Dataset):
            self._source_loaded(dataset)
        else:
            why = str(event.get("message") or "") if kind == "error" else (
                "too large" if kind == "too_large" else "cancelled")
            self.status_label.setText(f"{self.txy_label()}: couldn't load ({why})")
            if self._reload_from_source:
                self._reload_from_source = False
                self._reload_failed(f"its TXY source couldn't be loaded ({why})")
        if self._source_again:
            self._source_again = False
            self._load_source()
        self._show_follow()

    def _source_loaded(self, dataset: Dataset) -> None:
        """The plot's source's dataset: its first (a new input), or a newer one Live asked for (a revision)."""
        cache = self._cache()
        if cache.is_tab_dataset(dataset) or cache.dataset_choice(dataset) != self.txy_choice():
            return  # Asked for before the choice was changed again.
        if self._reload_from_source:
            self._reload_from_source = False
            if self.released is not None and self.shown is not None and not self.job_id:
                # The user's Reload of a released plot: drawn again on exactly its shots, as from RAM.
                view = self._shown_view or self.follow.ran
                self._reload_from(restore(view, dataset, self._reload_shots), "its TXY source")
                return
        root = self._cache().root_of(dataset.path)
        latest = self.follow.latest
        if latest.txy_choice == txy_sources.metadata_choice(dataset.metadata):
            view = revise(latest, dataset, root)
            if view is latest:
                self.status_label.setText("")
                return  # Nothing new.
            if view.revision == 1:
                self._switch_view(view)  # Not a revision of it (shots gone): new data of its source.
                return
            if self.follow.offer(view):
                self._follow_next()
            return
        self._switch_view(view_of(dataset, root))

    def _switch_view(self, view: DatasetView) -> None:
        """Run on ``view`` now, the plot's data from now on (another TXY source's)."""
        if self.job_id:
            self._cancel_run()
        self.follow.pending = view
        self._submit(view, one_off=True)

    def _folder_prefs_changed(self, path: str) -> None:
        """A folder's own choices changed: the row names the tab's list afresh when it is this plot's folder."""
        if FolderCache.key(path) == FolderCache.key(self.path):
            self._show_txy()

    def _show_txy(self) -> None:
        if self.txy_row is None or sip.isdeleted(self.txy_row):
            return
        self.txy_row.set_entries(self.txy_list)
        self.txy_row.show_profile(self._shown_view or self.view, self._cache().convert_profile().name)

    # Following Live

    def live(self) -> Optional[DatasetView]:
        """The newest revision of the plot's folder while Live watches it (None: it doesn't)."""
        return self.feed.latest(self.path) if self.feed is not None else None

    @pyqtSlot(object)
    def _revised(self, view: DatasetView) -> None:
        if self.is_closed or view.identity.source_path != self.path:
            return  # Plots of other folders stay put.
        if self._look_again():
            return
        if not self.on_tab_choice():
            # Live found new shots in the tab's data: this plot's own source is loaded again (its held
            # shots kept), and that revision is offered (``_source_loaded``).
            self.follow.live_on()
            if self.follow.on:
                self._load_source()
            return
        self.follow.live_on()
        if self.follow.offer(view):
            self._follow_next()
        self._show_follow()

    @pyqtSlot(str)
    def _live_ended(self, path: str) -> None:
        """Live stopped for the plot's folder: shots held back run once more, at once (and a Live
        run that left work out runs again: ``_after_live``)."""
        if not self.is_closed and path == self.path and not self._look_again():
            self.follow.live_ended()
            self._follow_timer.stop()
            self._follow_next()

    def _after_live(self) -> Optional[DatasetView]:
        """Once Live has stopped and no run is in flight, the shots of the plot's last Live run when
        that run left work out (``rerun_after_live``: a skipped bootstrap), to run once more; else
        None. Once per shown result, so a failed rerun isn't repeated; never for a pinned plot (Follow
        Live off: it stays as it is) or a released one (its data may be gone: it runs again when shown)."""
        shown, view = self.shown, self._shown_view
        if (not self.follow.final or not self.follow.on or self.follow.running or self.live() is not None or shown is None
                or view is None or self.released is not None or shown.job_id == self._reran_after_live):
            return None
        return view if self._hook("rerun_after_live", False, shown) else None

    @pyqtSlot()
    def _follow_next(self) -> None:
        """Run on the newest revision waiting if the run in flight has ended and the policy
        allows; else wait for the policy's delay, or for more shots."""
        if self.is_closed:
            return
        view, wait = self.follow.due(time.monotonic())
        if view is not None:
            # While Live watches the folder (not the catch-up once it stops: the feed has dropped it).
            self._submit(view, live=self.live() is not None)
            return
        if (view := self._after_live()) is not None:
            assert self.shown is not None
            self._reran_after_live = self.shown.job_id
            self._submit(view)
            return
        if wait > 0:
            self._follow_timer.start(max(1, math.ceil(wait * 1000)))
        self._show_follow()

    @pyqtSlot()
    def _live_settings_changed(self) -> None:
        values = self.live_values()
        self.follow.policy = policy_of(values, self.policy)
        if not values.get(FOLLOW, True):
            self.follow.pin(self._shown_view)  # Not newer data a run in flight may bring.
            self._follow_timer.stop()
        elif not self.follow.on:
            self.follow.unpin()
            if (latest := self.live()) is not None:
                self.follow.offer(latest)  # Catch up with what came while pinned.
        self._follow_next()

    def follow_text(self) -> str:
        """The plot's TXY source when it isn't MATLAB's alone (Q6.6) and its Live state, for its source
        line: ``TXY: HeLab only · following Live · 3 new shots waiting`` ("" when neither applies)."""
        txy = self._txy_text()
        text = self._live_text()
        return " · ".join(part for part in (txy, text) if part)

    def _txy_text(self) -> str:
        view = self._shown_view or self.view
        if self.on_tab_choice():
            count = len(view.origins)
            return f"TXY: {count:,} shot{'' if count == 1 else 's'} from HeLab's" if count else ""
        return f"TXY: {self.txy_label()}" + (" (loading…)" if self._source_owner else "")

    def _live_text(self) -> str:
        live = self.live()
        follow = self.follow
        if not follow.on:
            if live is None:
                return ""
            added, other = changes(live, follow.ran)
            return "pinned (Follow Live off)" + (f" · {shots_text(added, other, 'newer')}" if added + other else "")
        parts = ["following Live"] if live is not None else []
        shown = self.shown.input if self.shown is not None else None
        if follow.running and shown is not None and follow.ran.key != shown:
            parts.append(f"updating to rev {follow.ran.revision}")
        added, other = follow.changes()
        waiting, shots = added + other, shots_text(added, other)
        if not waiting:
            pass
        elif live is None:
            parts.append(f"Live off · {shots} waiting")  # The catch-up, after the run in flight.
        elif self._follow_timer.isActive():
            parts.append(f"{shots} waiting (runs {follow.policy.min_delay:g} s after the last run)")
        elif follow.running:
            parts.append(f"{shots} waiting")
        else:
            parts.append(f"{shots} waiting (runs every {follow.policy.every_shots:,})")
        return " · ".join(parts)

    def _show_follow(self) -> None:
        """The source line's Live state and error, the settings' input line and title."""
        following = self.follow.on and self.live() is not None
        if self.waiting():
            self.input_label.setText(f"Input: {self.view.identity.name} (waiting for its data)")
        else:
            self.input_label.setText(f"Input: {self._shown_key().short()}"
                                     + (" · following Live" if following else " (stays with this plot)"))
        self.input_label.setToolTip(f"{self.input_label.text()}\n{self.path}")
        self._show_txy()
        dock, plots = self.dock_widget, self.workspace
        if dock is None or plots is None or sip.isdeleted(dock):
            self._show_info()
            return
        dock.setProperty("plotFollow", self.follow_text())
        dock.setProperty("plotFollowing", following)
        dock.setProperty("plotError", " · ".join(filter(None, (self._script_note, self.error or self._reload_note,
                                                               self._constants_note, self._cache_note,
                                                               self._save_note))))
        plots.update_plot_source(dock)
        if self.param_tab is not None:
            plots.panel_right_top_plot_settings.set_title(dock, self._title())
        self._show_info()

    # Plot info (LR-4)

    @pyqtSlot(bool)
    def _info_opened(self, opened: bool) -> None:
        """The section opened: its line that takes a moment to work out is added now."""
        if opened:
            self._show_info()

    def _identity_line(self) -> str:
        """What names the shown result and its numbers, to compare with a headless run's (an AI agent's, say):
        its result ID (``result_cache.result_id``) and the SHA-256 of its numbers (``outputs.digest``). Worked
        out only while the section is open, once per result: it reads every number the plot shows."""
        result = self.shown
        if (not self.plot_info.is_open() or result is None or result.state != "completed" or result.data is None
                or result.outdated):
            return ""
        if self._identity[0] != result.job_id:
            view = self._shown_view or self.view
            text = f"Result ID: {result_cache.result_id(result, view.provenance.txy_reader)}"
            try:
                outputs = outputs_of(self.script, result.analysis.analysis_id, self.action, result.data)
                if outputs:
                    text += f" · numbers SHA-256 {digest(outputs)[:16]}"
            except Exception:  # (A user script's hook: logged, as every hook's.)
                logging.exception("The outputs of %s couldn't be read", self.name)
            self._identity = (result.job_id, text)
        return self._identity[1]

    def _show_info(self) -> None:
        """The Plot info section's lines (LR-4): the input in full, the dock's source line as shown
        (``plotSourceText``, ``PlotWorkspace``), the shots, analysis and saved-result mark (``plotSourceDetail``),
        the settings in short (``plotSourceSettings``), the data's TXY and the record (memory only)."""
        dock = self.dock_widget
        alive = dock is not None and not sip.isdeleted(dock)

        def text(name: str) -> str:
            value = dock.property(name) if dock is not None and alive else None
            return value if isinstance(value, str) else ""
        view = self._shown_view or self.view
        record = text("plotSourceRecord")
        # The record's first line, the analysis, is in the detail; its next, "Input: <path> · revision N", names
        # the folder in full (before a result, the path is given here).
        lines = [text("plotSourceText"), text("plotSourceDetail"), text("plotSourceSettings"),
                 view.txy_text() if not self.waiting() else "",  # ("TXY: External", "TXY: 3 HeLab (m19v1)…")
                 *(record.splitlines()[1:] if record else (f"Input: {self.path}",)), self._identity_line()]
        self.plot_info.set_lines(lines)
        self.plot_info.set_summary_tip(f"{self.input_label.text()}\n{self.path}")

    def eventFilter(self, a0: Optional[QObject], a1: Optional[QEvent]) -> bool:
        """The dock's line relabelled: by the plot's own run or Live state, or by the main window when the tab
        moves on to other data ("Showing previously loaded data"). Plot info's first line, a copy of it, follows."""
        if (a0 is not None and a0 is self.dock_widget and isinstance(a1, QDynamicPropertyChangeEvent)
                and a1.propertyName().data() == b"plotSourceText"):
            self._show_info()
        return super().eventFilter(a0, a1)

    def _shown_key(self) -> ViewKey:
        """The data the plot shows (before its first result: what it runs on)."""
        return self.shown.input if self.shown is not None else self.view.key

    def _title(self) -> str:
        if is_waiting(self._shown_view or self.view) and self.shown is None:
            return f"{self.name} ({self.instance_id}) · {self.view.identity.name} · waiting for its data"
        return f"{self.name} ({self.instance_id}) · {self._shown_key().short()}"

    @staticmethod
    def _message(text: str) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        return label

    # The RAM budget (helab/analysis/budget.py)

    @property
    def is_released(self) -> bool:
        return self.released is not None

    def following(self) -> bool:
        """Whether the plot follows Live now (Live watches its folder and Follow Live is on)."""
        return self.follow.on and self.live() is not None

    def ram_buffers(self) -> Buffers:
        """The memory this plot's data uses: the views it shows, runs on or holds waiting, and
        its result's arrays (and any older one RamResults still has); once released, its picture
        (its view keeps no events)."""
        merged: Buffers = dict(self.released.ram_buffers()) if self.released is not None else {}
        for view in (self.follow.ran, self.follow.pending, self._shown_view, self._job_view):
            if view is not None:
                merged.update(view_buffers(view))
        kept = [(job, self.runner.results.peek(job)) for job in self._runs]
        self._runs = [job for job, result in kept if result is not None or job == self.job_id]
        results = {id(result): result for result in (self.shown, self.result, *(result for _, result in kept))
                   if result is not None}
        for result in results.values():
            merged.update(buffers(arrays_in(result.data)))
        try:
            merged.update(self.script.plot_buffers(self.action, self.instance_id))
        except Exception:  # A script's hook never stops the budget's count.
            logging.exception("%s: plot_buffers failed", self.name)
        return merged

    def _forget_run(self, job_id: str) -> None:
        """A result this plot shows no more, or never did, goes from RamResults: nothing reads it again, and a
        Live plot makes one per shot (16 MB each for a 1,000 × 1,000 image)."""
        self.runner.results.discard(job_id)
        self._runs = [job for job in self._runs if job != job_id]

    def _forget_runs(self) -> None:
        """Its older results go from RamResults (released or closed: nothing reads them again)."""
        for job in self._runs:
            if job != self.job_id:
                self.runner.results.discard(job)
        self._runs = [self.job_id] if self.job_id else []

    def ram_label(self) -> str:
        return self._title()

    def releasable(self) -> bool:
        """Whether the budget may release it: a plot drawn, not released, not running or
        reloading, nothing waiting to run, not following Live. (The budget never offers the
        shown plot.)"""
        content = self._content
        return (not self.is_closed and self.released is None and not self.job_id and not self._reload_owner
                and self.shown is not None and content is not None and not sip.isdeleted(content)
                and self.dock_widget is not None and self.follow.pending is None and not self.following())

    def picture_cost(self) -> int:
        """What its picture took last time it was released or tried (0: not known yet)."""
        return self._picture_cost

    def release(self, frees: Optional[int] = None) -> bool:
        """Free the plot's data to keep RAM within the budget: its views and results go, and a
        picture of the plot stays in its place (no longer interactive), with Reload. It keeps
        its shot numbers and fingerprints, to reload exactly those (``reload``). With ``frees``
        (the bytes releasing it frees), not if its picture would take as much. Whether it did."""
        if not self.releasable():
            return False
        assert self.shown is not None and self._content is not None
        area = self.workspace.middle_mainwindow if self.workspace is not None else None
        picture = snapshot(self._content, area.size() if isinstance(area, QWidget) else QSize())
        self._picture_cost = len(picture.png)
        if frees is not None and self._picture_cost >= frees:
            return False  # It would cost more than it frees.
        last, shown = self.result, self.runner.results.released(self.shown)
        self.result = shown if last is None or last is self.shown else self.runner.results.released(last)
        self.shown = shown
        self._forget_runs()
        try:
            self.script.plot_released(self.action, self.instance_id, self.path)
        except Exception:  # A script's cleanup never stops a release.
            logging.exception("%s: plot_released failed", self.name)
        drawn = self._shown_view or self.follow.ran
        view = hollow(drawn)
        self.follow.ran = view if self.follow.ran is drawn else hollow(self.follow.ran)
        self._shown_view = view
        self.released = ReleasedPlot(picture, lambda: self.reload(deliberate=True))
        self._content = self.released
        self._swap_content(self.released)
        self.status_label.setText("Released to free RAM: Reload or Rerun draws it again")
        self._show_follow()
        logging.info("Released plot %s (RAM budget)", self._title())
        return True

    def _swap_content(self, content: QWidget) -> None:
        """Show ``content`` in the dock in place of the plot, keeping its source lines."""
        dock, plots = self.dock_widget, self.workspace
        if dock is None or sip.isdeleted(dock):
            content.deleteLater()
            return
        if plots is not None:
            plots.replace_plot_content(dock, content)
            return
        old = dock.widget()
        dock.setWidget(content)
        if old is not None:
            old.deleteLater()

    @pyqtSlot(QDockWidget)
    def _plot_shown(self, dock: QDockWidget) -> None:
        """Shown again (its settings show): a released plot reloads, if Settings → Cache says so."""
        if (dock is self.dock_widget and self.released is not None and self.budget is not None
                and self.budget.auto_reload and not self._nowhere):
            self.reload()

    def recently_reloaded(self) -> bool:
        """Drawn again by a reload in the last ``RELOAD_GRACE`` seconds: the budget releases
        other plots before it, so two plots don't keep releasing and reloading each other."""
        return time.monotonic() - self.reloaded_at < RELOAD_GRACE

    @pyqtSlot(str)
    def _folder_changed(self, path: str) -> None:
        """The folder's data in RAM or its disk cache changed: a reload may find it now."""
        if self._nowhere and FolderCache.key(path) == FolderCache.key(self.path):
            self._nowhere = False

    def _cache(self) -> FolderCache:
        if self._given_cache is not None:
            return self._given_cache
        return self.budget.cache if self.budget is not None else get_folder_cache(get_io_service())

    def reload(self, values: Optional[Dict[str, Any]] = None, *, deliberate: bool = False) -> None:
        """Draw a released plot again: by default with the settings it was drawn with, on exactly
        the shots it drew (``coverage``), by their fingerprints, never a shot it didn't draw; with
        ``values`` (Rerun's new settings), on its view's shots. From the folder's dataset in RAM,
        else from the local disk cache, never from the folder. If neither has them, it says so
        and keeps its picture; shots changed or missing are left out and named. A plot on another TXY
        source than the default (Q6.6: RAM only, not disk cached) is loaded again from its folder, as
        choosing that source does, but only on the user's Reload or Rerun (``deliberate``)."""
        if self.is_closed or self.released is None or self.shown is None or self.job_id:
            return
        self._reload_values = dict(self.shown.parameters) if values is None else values
        # Drawn again as it was: with the constants it was drawn with (new settings resolve anew).
        self._reload_constants = self.shown.constant_layers if values is None else None
        self._reload_shots = tuple(self.shown.coverage.shots) if values is None else None
        if self._reload_owner:
            return  # Reading the disk cache already.
        cache, view = self._cache(), self._shown_view or self.follow.ran
        found = self._in_ram(cache, view, self._reload_shots)
        if found is not None and not found.changed and not found.missing:
            self._reload_from(found, "RAM")
            return
        self._reload_found = found
        if self._read_disk_cache(cache, view.identity.source_path):
            self.released.set_state("reading the disk cache…", busy=True)
            self.status_label.setText("Reloading from the disk cache…")
            return
        self._reload_found = None
        if found is not None:
            self._reload_from(found, "RAM")
        elif not self.on_tab_choice() and deliberate:
            # Another TXY source's data is RAM only (not disk cached): the user's Reload (or Rerun) loads it
            # again, from the folder, as choosing the source did; a reload on showing the plot never does.
            self._reload_from_source = True
            self.released.set_state("loading its TXY source…", busy=True)
            self._load_source()
        elif not self.on_tab_choice():
            self._reload_failed(f"its TXY source's data ({self.txy_label()}) isn't in RAM, and only the tab's is "
                                "disk cached; Reload loads it again from the folder")
        else:
            self._reload_failed("its data isn't in RAM or in the disk cache")

    @staticmethod
    def _in_ram(cache: FolderCache, view: DatasetView, shots: Optional[Tuple[int, ...]]) -> Optional[Restored]:
        """The folder's dataset held in RAM (shown in a tab or not) with most of the shots wanted."""
        path = cache.key(view.identity.source_path)
        choice = view.txy_choice or cache.tab_choice()  # (Only its own TXY choice's data.)
        held = {id(entry): entry for entry in (*cache.pins.values(), *cache.datasets.values())
                if entry.path == path and cache.dataset_choice(entry) == choice}
        found = [restore(view, entry, shots) for entry in held.values()]
        return max(found, key=lambda item: (len(item.kept), -len(item.changed)), default=None)

    def _read_disk_cache(self, cache: FolderCache, path: str) -> bool:
        """Ask a helper for the folder's dataset from the local disk cache (the local lane: it
        never reads the folder). False if the disk cache is off or can't be asked now."""
        options = store_options()
        if not options or path in cache.mismatched or not self.on_tab_choice():
            return False  # (The disk cache holds the tab's choice's dataset only.)
        owner = f"plot-reload:{uuid4().hex}"
        cache.resultReady.connect(self._reload_event)
        self._reload_owner = owner
        if cache.submit(owner, 0, path, "cached",
                        {"cache": options, "verified_volumes": cache.verified_volumes(),
                         "limits": cache.large_limits(), "deliberate": True, "allow_large": True}, priority=True):
            return True
        self._end_disk_read(cache)
        return False

    def _end_disk_read(self, cache: FolderCache) -> None:
        owner, self._reload_owner = self._reload_owner, ""
        if owner:
            try:
                cache.resultReady.disconnect(self._reload_event)
            except TypeError:
                pass
            cache.cancel(owner)

    @pyqtSlot(object, object)
    def _reload_event(self, request: IORequest, event: Dict[str, Any]) -> None:
        if request.owner != self._reload_owner or self.is_closed:
            return
        kind = event.get("kind")
        dataset = event.get("dataset")
        if kind not in ("loaded", "error", "too_large", "cancelled"):
            return  # Progress.
        cache = self._cache()
        self._end_disk_read(cache)
        found, self._reload_found = self._reload_found, None
        if self.released is None or self.shown is None:
            return
        if self.job_id:
            # A run started meanwhile (Live's next revision): it draws the plot, not this reload.
            self._reload_values = self._reload_shots = None
            self.released.set_state("", busy=True)
            return
        view = self._shown_view or self.follow.ran
        read = restore(view, dataset, self._reload_shots) if kind == "loaded" and isinstance(dataset, Dataset) else None
        if read is not None and (found is None or len(read.kept) >= len(found.kept)):
            self._reload_from(read, "the disk cache")
        elif found is not None:
            self._reload_from(found, "RAM")
        else:
            why = str(event.get("message") or "") if kind == "error" else (
                "it is too large to read back" if kind == "too_large" else "")
            self._reload_failed("its data isn't in RAM, and the disk cache couldn't give it"
                                + (f" ({why})" if why else ""))

    def _reload_from(self, found: Restored, where: str) -> None:
        """Run on the restored view; name the plot's shots it lacks."""
        assert self.released is not None and self.shown is not None
        changed, missing, asked = found.changed, found.missing, found.asked
        if asked and not found.kept:
            self._reload_failed(f"none of its {asked:,} shots are in RAM or the disk cache as they were")
            return
        lost = []
        if changed:
            lost.append(f"shot{'' if len(changed) == 1 else 's'} {shots_list(changed)} changed since")
        if missing:
            lost.append(f"shot{'' if len(missing) == 1 else 's'} {shots_list(missing)} missing")
        self._reload_note = (f"Reloaded from {where} without {len(changed) + len(missing):,} of its "
                             f"{asked:,} shots: {'; '.join(lost)}") if lost else ""
        if refusal := self._refusal(self._reload_values if self._reload_values is not None else self.values()):
            # Over the analysis stop's share of RAM: no run to end the reload, so it isn't marked busy (Reload
            # stays on for when the limit or the settings change), and Rerun's settings wait for it.
            self.released.set_state(f"not reloaded: {refusal.removesuffix(': not run')}")
            self.status_label.setText(f"Not run: {refusal.removesuffix(': not run')}")
            self._memory_soon()
            return
        values, self._reload_values = self._reload_values, None
        constants, self._reload_constants = self._reload_constants, None
        self.released.set_state(f"reloading from {where}…", busy=True)
        self._submit(found.view, values, reloading=True, constants=constants, one_off=True)
        self.status_label.setText(f"Reloading from {where}…")

    def _reload_failed(self, why: str) -> None:
        """Nothing to reload from: the picture stays and says why. Showing it again won't try
        again until the folder's data or disk cache changes."""
        self._reload_values = None
        self._nowhere = True
        if not self._watching_folder:
            cache = self._cache()
            cache.datasetChanged.connect(self._folder_changed)
            cache.diskCacheChanged.connect(self._folder_changed)
            self._watching_folder = True
        if self.released is not None:
            self.released.set_state(f"can't reload: {why}")
        self.status_label.setText(f"Can't reload: {why}. Load the folder again, then Reload.")
        self._show_follow()

    @pyqtSlot()
    def close(self) -> None:
        if self.is_closed:
            return
        self._end_wait()
        self._follow_timer.stop()
        if self.job_id:
            self.runner.cancel(self.job_id)
        if self.shown is not None:
            self.runner.results.unpin(self.shown.job_id)
        self._forget_runs()
        if self._reload_owner:
            self._end_disk_read(self._cache())
        if self._source_owner:
            self._end_source_load(self._cache())
        if self._own_waits:
            self._own_waits = False
            try:
                self._cache().datasetChanged.disconnect(self._own_folder_changed)
            except TypeError:
                pass
        if self._watching_folder:
            cache = self._cache()
            for signal in (cache.datasetChanged, cache.diskCacheChanged):
                try:
                    signal.disconnect(self._folder_changed)
                except TypeError:
                    pass
        plots = self.workspace
        panel = (plots.panel_right_top_plot_settings
                 if self.param_tab is not None and plots is not None and not sip.isdeleted(plots.host) else None)
        for signal, slot in ((self.runner.finished, self._finished),
                             *(((self.feed.revised, self._revised), (self.feed.ended, self._live_ended))
                               if self.feed is not None else ()),
                             *(((panel.plotShown, self._plot_shown),) if panel is not None and not sip.isdeleted(panel)
                               else ())):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass
        if self.constant_keys:
            try:
                self._cache().constantsChanged.disconnect(self._constants_changed)
            except TypeError:
                pass
        try:
            self._cache().folderPrefsChanged.disconnect(self._folder_prefs_changed)
        except TypeError:
            pass
        if self.budget is not None:
            self.budget.remove(self)
            try:
                self.budget.changed.disconnect(self._memory_soon)
            except TypeError:  # (Its settings page never opened.)
                pass
        self._memory_timer.stop()
        try:
            self.script.plot_closed(self.action, self.instance_id, self.path)
        except Exception:  # A script's cleanup never stops a plot from closing.
            logging.exception("%s: plot_closed failed", self.name)
        super().close()



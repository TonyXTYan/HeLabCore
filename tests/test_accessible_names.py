"""Every interactive control in HeLab's windows and dialogs has an accessible name, which a test
runner (macOS ``app_ax_find``, Windows UI Automation) searches for instead of clicking by pixel
(roadmaps/smoke-automation.md, item 4).

Each case opens a window or dialog (with synthetic data where a control only appears with a folder
or a plot: every script of every group, and one plot per Library), walks its interactive widgets and
fails listing every one whose effective accessible name is empty, that has no ID (its objectName, the
same as its accessible identifier, which Qt 6.11 gives as macOS's AXIdentifier and Windows'
AutomationId), or whose ID another shown control of its window has. A guard fails on any widget class
in ``helab/views``, ``helab/analysis`` or ``helab/scripts`` that no case opens and that ``SKIPPED``
doesn't list with a reason, so a new window, dialog or plot widget can't escape the walk. Message boxes
HeLab builds where it asks are walked as they open (``ASKS``); the dialogs Qt builds itself, and the
boxes no case opens, are in ``INLINE_SKIPPED`` with why (they aren't classes the guard could see).

**The effective name.** PyQt6 doesn't bind ``QAccessible``, so ``effective_name`` follows Qt 6.11's
own rules (``src/widgets/accessible``): ``QAccessibleWidget::text(Name)`` is the widget's
``accessibleName()``, else a window's title, else the text of a ``QLabel`` whose buddy it is, or its
``QGroupBox`` parent's title (``buddyString``); a button's (``QAccessibleButton``) falls back to its
text, "&" stripped; a tab (``QAccessibleTabButton``) is its ``accessibleTabName`` or its text. A
combo box's current text and a line edit's placeholder are not counted. **Combo boxes:** Qt on macOS
and Linux (``Q_OS_UNIX``) names a combo by its current text whatever its accessible name, so on the
Mac its AXTitle is the choice shown; the test checks the name Qt gives on Windows (the accessible
name), and a runner on the Mac finds a combo by its ID (AXIdentifier: ``script_group``,
``preset_combo``, …) or uses Debug › Script Group. PyQt6 can't change Qt's accessible interfaces.
Tooltips are the description (Qt's fallback for ``Description``), never the name.

**Interactive classes** (``INTERACTIVE``): ``QAbstractButton`` (push, tool, check and radio
buttons, and HeLab's own), ``QComboBox``, ``QLineEdit``, ``QAbstractSpinBox``, ``QAbstractSlider``,
``QTabBar`` (each tab), ``QAbstractItemView`` (trees, lists, tables), and editable ``QTextEdit`` /
``QPlainTextEdit``: everything a runner clicks, types into or picks from. Labels, progress bars and
frames are read, not operated, and Qt names labels by their text. Left out as parts of another
control, named by it (``part_of_another``): a scroll area's scroll bars, an item view's header,
the line edit inside a spin box or combo box, a combo's popup list, and Qt's own buttons that Qt
names itself (a tab bar's scroll arrows, a dock's Float and Close, a toolbar's extension arrow).
"""
from __future__ import annotations

import ast
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator

import pytest
from PyQt6 import QtWebEngineWidgets  # noqa: F401  (before any QApplication: the main window)
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider,
                             QAbstractSpinBox, QComboBox, QDialog, QDockWidget, QGroupBox, QHeaderView, QLabel,
                             QLineEdit, QPlainTextEdit, QPushButton, QScrollBar, QTabBar, QTextEdit, QToolBar,
                             QWidget)
from pytestqt.qtbot import QtBot

from helab.utils.folder_cache import FolderCache, get_folder_cache
from helab.utils.io_service import IORequest, IOService, get_io_service
from helab.utils.settings_store import app_settings

if TYPE_CHECKING:
    from helab.views.plots.script_tree import TreePanelWidget

HELAB = Path(__file__).resolve().parent.parent / "helab"
# The packages whose widget classes the guard lists: HeLab's windows, and the plots' widgets.
GUARDED = ("views", "analysis", "scripts")

INTERACTIVE: tuple[type[QWidget], ...] = (
    QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox, QAbstractSlider, QTabBar, QAbstractItemView,
    QTextEdit, QPlainTextEdit)

# Qt's own buttons that Qt names itself (qtabbar.cpp, qdockwidget.cpp, qtoolbarextension.cpp).
QT_NAMED_PARTS = ("ScrollLeftButton", "ScrollRightButton", "qt_dockwidget_floatbutton",
                  "qt_dockwidget_closebutton", "qt_toolbar_ext_button",
                  # A menu bar's ">>", shown only when it is too narrow for its menus, which a runner uses.
                  "qt_menubar_ext_button")


def strip_amp(text: str) -> str:
    """``qt_accStripAmp``: "&" marks a mnemonic, "&&" is a literal "&"."""
    return text.replace("&&", "\0").replace("&", "").replace("\0", "&")


def buddy_text(widget: QWidget) -> str:
    """``buddyString``: a sibling label's text whose buddy is ``widget``, or its group box's title."""
    parent = widget.parentWidget()
    if parent is None:
        return ""
    for child in parent.children():
        if isinstance(child, QLabel) and child.buddy() is widget:
            return strip_amp(child.text())
    return strip_amp(parent.title()) if isinstance(parent, QGroupBox) else ""


def effective_name(widget: QWidget) -> str:
    """The accessible name Qt reports for ``widget`` (see the module docstring)."""
    if widget.accessibleName():
        return widget.accessibleName()
    if isinstance(widget, QAbstractButton) and widget.text():
        return strip_amp(widget.text())
    if widget.isWindow():
        return widget.windowTitle()
    return buddy_text(widget)


def unnamed_tabs(bar: QTabBar) -> list[int]:
    return [index for index in range(bar.count()) if not (bar.accessibleTabName(index) or bar.tabText(index))]


def part_of_another(widget: QWidget) -> bool:
    """A control's own part, named by that control (see the module docstring)."""
    parent = widget.parentWidget()
    if isinstance(widget, QScrollBar):
        return True
    if isinstance(widget, QHeaderView) and isinstance(parent, QAbstractItemView):
        return True
    if isinstance(widget, QLineEdit) and isinstance(parent, (QAbstractSpinBox, QComboBox)):
        return True
    if isinstance(widget, QAbstractItemView) and any(
            isinstance(ancestor, QComboBox) or ancestor.inherits("QComboBoxPrivateContainer")
            for ancestor in ancestors(widget)):
        return True
    return widget.objectName() in QT_NAMED_PARTS


def ancestors(widget: QWidget) -> Iterator[QWidget]:
    parent = widget.parentWidget()
    while parent is not None:
        yield parent
        parent = parent.parentWidget()


def interactive(widget: QWidget) -> bool:
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        return not widget.isReadOnly()
    return isinstance(widget, INTERACTIVE)


def where(widget: QWidget) -> str:
    chain = [widget, *ancestors(widget)][:4]
    path = " < ".join(f"{type(w).__name__}{'#' + w.objectName() if w.objectName() else ''}" for w in chain)
    hint = widget.toolTip().splitlines()[0][:50] if widget.toolTip() else ""
    return f"{path}" + (f" (tooltip: {hint!r})" if hint else "")


def controls(window: QWidget) -> list[QWidget]:
    """The interactive controls of ``window``, shown or not, enabled or not (those of a window of
    their own, such as a floating plot or a tool window, are walked as that window)."""
    return [widget for widget in window.findChildren(QWidget)
            if interactive(widget) and not part_of_another(widget) and widget.window() is window]


def unnamed(window: QWidget) -> list[str]:
    """Every control of ``window`` without an accessible name or a stable ID: an ``objectName``, the
    same as its accessible identifier (what macOS and Windows report). Among the controls it shows,
    each ID is unique; hidden ones may share one with a shown one (each plot's settings page has
    the same controls, one page shown at a time; each folder tab the same path bar)."""
    missing = []
    ids: dict[str, QWidget] = {}
    for widget in controls(window):
        if isinstance(widget, QTabBar):
            missing += [f"{where(widget)}: tab {index} has no name" for index in unnamed_tabs(widget)]
        elif not effective_name(widget):
            missing.append(f"{where(widget)}: no name")
        ident = widget.objectName()
        if not ident:
            missing.append(f"{where(widget)}: no ID")
        elif widget.accessibleIdentifier() != ident:
            missing.append(f"{where(widget)}: accessible identifier {widget.accessibleIdentifier()!r} isn't its ID")
        elif not widget.isVisibleTo(window):
            continue
        elif ident in ids:
            missing.append(f"{where(widget)}: ID {ident!r} also used by {where(ids[ident])}")
        else:
            ids[ident] = widget
    return missing


class Walk:
    """The windows a case walked: every control without a name, and the classes seen."""

    def __init__(self) -> None:
        self.missing: list[str] = []
        self.seen: set[type] = set()

    def __call__(self, window: QWidget, label: str = "") -> None:
        name = label or type(window).__name__
        # A plot area's tab bars get their IDs in a fit its debounce timer runs: one still pending (a GUI stall
        # delayed it) runs now, or the walk finds a bar Qt just made without its ID (the Windows CI flake, GT-10).
        from helab.views.plots.dock import DockTabCloser
        for closer in window.findChildren(DockTabCloser):
            if closer._fit_soon.isActive():
                closer._fit_soon.stop()
                closer.fit()
        self.missing += [f"{name}: {line}" for line in unnamed(window)]
        self.seen |= {type(window), *(type(child) for child in window.findChildren(QWidget))}

    def check(self, covers: Iterable[str]) -> None:
        names = {cls.__name__ for cls in self.seen if cls.__module__.startswith("helab.")}
        assert not self.missing, "Controls without an accessible name:\n" + "\n".join(self.missing)
        assert not set(covers) - names, f"Not walked: {sorted(set(covers) - names)}"


# Every QWidget subclass in helab/views and the case that opens it, or why none does.
COVERED: dict[str, str] = {}
SKIPPED: dict[str, str] = {}


def covered_by(test: str) -> list[str]:
    """The classes ``test`` says it opens (``covers``)."""
    return [name for name, case in COVERED.items() if case == test]


def covers(*names: str) -> Callable[[Callable[..., None]], Callable[..., None]]:
    def mark(test: Callable[..., None]) -> Callable[..., None]:
        for name in names:
            COVERED[name] = test.__name__
        return test
    return mark


def frozen(monkeypatch: pytest.MonkeyPatch) -> tuple[IOService, FolderCache]:
    """A cache whose helpers never start (dialogs that only show its state)."""
    service = IOService()
    service.timer.stop()
    monkeypatch.setattr(service, "_dispatch", lambda: None)
    return service, FolderCache(service)


def run_folder(root: Path, shots: int = 3) -> Path:
    """A synthetic TXY folder, settled (modified a minute ago)."""
    run = root / "run"
    run.mkdir()
    old = time.time() - 60
    for shot in range(1, shots + 1):
        path = run / f"d_txy_forc{shot}.txt"
        path.write_text("".join(f"{0.1 + i * 1e-3:.6f},{(i % 7) * 1e-3:.6f},{(i % 5) * 1e-3:.6f}\n"
                                for i in range(300)))
        os.utime(path, (old, old))
    return run


def quit_window(qtbot: QtBot, window: QWidget) -> None:
    """Close the main window as quitting does, and wait until it has (tests/test_presets_window.py)."""
    window.close()
    qtbot.waitUntil(lambda: getattr(window, "_closing"), timeout=30_000)


def script_button(window: QWidget, name: str) -> QPushButton:
    from helab.views.HelabMainWindow import HelabMainWindow
    assert isinstance(window, HelabMainWindow)
    tree = window.panel_right_bottom_script_selector.tree_widget
    group = tree.topLevelItem(0)
    assert group is not None
    for index in range(group.childCount()):
        item = group.child(index)
        if item is not None and item.text(0) == name:
            button = tree.itemWidget(item, 1)
            assert isinstance(button, QPushButton)
            return button
    raise AssertionError(f"No script {name!r} in {window.panel_right_bottom_script_selector.group_selector.currentText()}")


@pytest.mark.no_auto_data_root  # RAM only: no save left for the quit to wait for (handoff A~5).
@covers("HelabMainWindow", "FolderTabWidget", "FolderExplorer", "FolderDetailsPanel", "LoadBar", "CentralHint",
        "ClickableLabel", "ElidedLabel", "HoverMenuToolButton", "TreePanelWidget", "PlotSettingsPanel", "PresetBar",
        "TxySourceRow", "ElidedButton", "AnalysisDock", "FloatingSettings", "SettingsToggle", "ReleasedPlot", "PlotPicture",
        "PlotInfo", "MemoryRow")
def test_the_main_window_with_a_folder_and_plots(qtbot: QtBot, tmp_path: Path) -> None:
    """The main window empty, then with a synthetic folder loaded, two plots tabbed together, one
    released (its picture and Reload) and one floating (its own settings section)."""
    from helab.views.FolderExplorer import FolderExplorer
    from helab.views.HelabMainWindow import HelabMainWindow
    from helab.views.plots.dock import AnalysisDock
    from helab.views.plots.instance import AnalysisInstance
    run = run_folder(tmp_path)
    walk = Walk()
    window = HelabMainWindow()
    qtbot.addWidget(window)
    window.show()
    try:
        qtbot.waitUntil(lambda: isinstance(window.tab_widget.currentWidget(), FolderExplorer), timeout=10_000)
        walk(window, "empty")
        window.add_new_folder_explorer_tab(target_path=str(run))
        explorer = window.tab_widget.currentWidget()
        assert isinstance(explorer, FolderExplorer)
        qtbot.waitUntil(lambda: explorer.displayed_dataset is not None
                        and explorer.displayed_dataset.path == str(run), timeout=30_000)
        walk(window, "loaded")
        for name in ("Counts per shot", "T, X, Y histograms"):
            script_button(window, name).click()
        scripts = window.panel_right_bottom_script_selector
        qtbot.waitUntil(lambda: len(scripts.instances()) == 2
                        and all(i.shown is not None for i in scripts.instances()), timeout=30_000)
        qtbot.wait(100)  # The docks' tab bar gets its close buttons on the next pass (DockTabCloser).
        walk(window, "plots")
        first, second = scripts.instances()
        assert isinstance(first, AnalysisInstance) and first.release()
        walk(window, "released")
        dock = second.dock_widget
        assert isinstance(dock, AnalysisDock)
        dock.setFloating(True)
        qtbot.waitUntil(lambda: dock.settings.page is not None, timeout=10_000)
        walk(dock, "floating plot")
        dock.set_settings_open(True)
        walk(dock, "floating plot, its settings open")
        walk(window, "with a floating plot")
    finally:
        quit_window(qtbot, window)
    walk.check(covered_by("test_the_main_window_with_a_folder_and_plots"))



def wait_for_plots(qtbot: QtBot, window: QWidget, count: int) -> None:
    """``count`` plots open and none of them running."""
    from helab.views.HelabMainWindow import HelabMainWindow
    assert isinstance(window, HelabMainWindow)
    scripts = window.panel_right_bottom_script_selector
    qtbot.waitUntil(lambda: len(scripts.instances()) == count
                    and all(not instance.job_id and (instance.shown is not None or instance.result is not None)
                            for instance in scripts.instances()), timeout=120_000)


def close_web_views(scripts: TreePanelWidget) -> int:
    """Close the open plots drawn in a web view (Plotly) once walked, so no more than one is ever open
    (each is a Chromium renderer; Wren's round 5). How many closed."""
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    docks = [instance.dock_widget for instance in scripts.instances() if instance.dock_widget is not None]
    closing = [dock for dock in docks if dock.findChild(QWebEngineView) is not None]
    for dock in closing:
        dock.close()
    return len(closing)


# Every script and library in one walk: 66-99 s on macOS and Windows CI, 109-123 s on a slow macOS runner
# (caching-v2 CI 41389534725, timed out at CI's --timeout=120): its own 300 s (A~2 of Quick Fixes 9).
WALK_SECONDS = 300


@pytest.mark.timeout(WALK_SECONDS)
@pytest.mark.no_auto_data_root  # RAM only: no save left for the quit to wait for (handoff A~5).
@covers("PlotlyPane", "MatplotlibPane", "UnitSpinBox", "CommitTextEdit", "SettingsTree", "PositionPlot", "DensityPlot",
        "ReleasePlot", "SpectrumPlot", "CountsPlot", "FractionsPlot", "HistogramsWidget", "HotSpotsPlot",
        "ShotTimesWidget", "TrendsWidget", "VelocityWidget")
def test_every_script_and_each_library(qtbot: QtBot, tmp_path: Path) -> None:
    """Every script of every group, once, on a synthetic folder, then one plot per Library (Drawing ›
    Library): the controls a plot's drawing holds (its script's, Plotly's Open in browser,
    Matplotlib's toolbar) are named and carry the plot's number in their IDs."""
    from helab.analysis.backends import BACKEND, BACKENDS
    from helab.views.FolderExplorer import FolderExplorer
    from helab.views.HelabMainWindow import HelabMainWindow
    run = run_folder(tmp_path)
    walk = Walk()
    window = HelabMainWindow()
    qtbot.addWidget(window)
    window.show()
    scripts = window.panel_right_bottom_script_selector
    try:
        qtbot.waitUntil(lambda: isinstance(window.tab_widget.currentWidget(), FolderExplorer), timeout=10_000)
        window.add_new_folder_explorer_tab(target_path=str(run))
        explorer = window.tab_widget.currentWidget()
        assert isinstance(explorer, FolderExplorer)
        qtbot.waitUntil(lambda: explorer.displayed_dataset is not None
                        and explorer.displayed_dataset.path == str(run), timeout=30_000)
        opened = 0
        for group in range(scripts.group_selector.count()):
            scripts.group_selector.setCurrentIndex(group)
            tree = scripts.tree_widget
            assert tree.topLevelItemCount()
            # Every top-level node: a family's versions too (Basic Plots' v2 and v1), the collapsed ones included.
            children = [top.child(index) for node in range(tree.topLevelItemCount())
                        if (top := tree.topLevelItem(node)) is not None for index in range(top.childCount())]
            for child in children:
                for column in (1, 2):  # Each script's run buttons (its first two actions).
                    button = tree.itemWidget(child, column)
                    if isinstance(button, QPushButton):
                        button.click()
                        opened += 1
                        wait_for_plots(qtbot, window, opened)
                        walk(window, f"{scripts.group_selector.currentText()} › {button.accessibleName()}")
                        opened -= close_web_views(scripts)
        for instance in scripts.instances():
            dock = instance.dock_widget
            assert dock is not None
            dock.raise_()
            qtbot.wait(20)
            walk(window, f"shown: {dock.windowTitle()}")
        scripts.group_selector.setCurrentIndex(0)
        for library in BACKENDS:
            script_button(window, "Counts per shot").click()
            opened += 1
            wait_for_plots(qtbot, window, opened)
            instance = scripts.instances()[-1]
            assert instance.parameter_root is not None
            instance.parameter_root.child("Drawing", BACKEND).setValue(library)
            qtbot.waitUntil(lambda: instance.backend() == library and not instance.job_id
                            and instance.shown is not None, timeout=60_000)
            qtbot.wait(50)
            walk(window, f"Counts per shot in {library}")
            opened -= close_web_views(scripts)
    finally:
        quit_window(qtbot, window)
    walk.check(covered_by("test_every_script_and_each_library"))


def test_the_walk_keeps_more_time_than_cis_per_test_timeout() -> None:
    """``test_every_script_and_each_library`` keeps its own timeout over CI's ``--timeout=120``."""
    [mark] = [mark for mark in getattr(test_every_script_and_each_library, "pytestmark", []) if mark.name == "timeout"]
    assert mark.args == (WALK_SECONDS,) and WALK_SECONDS >= 300


def settled(qtbot: QtBot, service: IOService) -> None:
    """The app's helpers have answered (a window's lists filled from them)."""
    qtbot.waitUntil(lambda: not service.active and not service.pending, timeout=30_000)


@covers("SettingsDialog", "LabParametersTab", "ConverterTab", "CacheTab", "RamBudgetSpinBox", "DataRootsTab", "PluginsTab",
        "WrapRow",
        "ProfileEditor")
def test_settings_and_each_of_its_tabs(qtbot: QtBot) -> None:
    from helab.convert.profile import MATLAB_2019
    from helab.views.ConverterTab import ProfileEditor
    from helab.views.SettingsDialog import SettingsDialog
    service = get_io_service()
    dialog = SettingsDialog(settings=app_settings(), cache=get_folder_cache(service))
    qtbot.addWidget(dialog)
    dialog.show()
    walk = Walk()
    try:
        settled(qtbot, service)
        for index in range(dialog.tabs.count()):
            dialog.tabs.setCurrentIndex(index)
            walk(dialog, f"Settings › {dialog.tabs.tabText(index)}")
        editor = ProfileEditor(MATLAB_2019.replace(name="mine"), dialog)
        editor.show()
        walk(editor)
        editor.reject()
    finally:
        dialog.reject()
    walk.check(covered_by("test_settings_and_each_of_its_tabs"))


def sighting(cache: FolderCache, path: str) -> None:
    """A .helab-root also seen elsewhere (tests/test_root_duplicates.py)."""
    request = IORequest("tab", 0, path, "list", {}, 60.0)
    cache.service.resultReady.emit(request, {
        "kind": "root_duplicate", "path": path, "location": "smb://host/second", "uuid": "u", "label": "second",
        "other_locations": ["smb://host/first"], "marker": {"size": 10, "mtime": 1.0, "ino": 7},
        "others": [{"location": "smb://host/first", "path": "/helab-test-nowhere/first",
                    "marker": {"size": 10, "mtime": 1.0, "ino": 7}}]})


def presets_inspector(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.PresetsInspector import PresetsInspector
    return PresetsInspector(cache)


def folder_constants(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.FolderConstantsDialog import FolderConstantsDialog
    cache.set_lab_constants({"g": 9.8})
    return FolderConstantsDialog(str(path), cache)


def missing_shots(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.MissingShotsWindow import MissingShotsWindow
    window = MissingShotsWindow(cache)
    for run in ("run1", "run2"):
        cache._mismatch(str(path / run), {"missing": [1, 2], "missing_count": 2, "known_count": 3,
                                          "listed_count": 1}, "load")
    return window


def last_copies(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.LastCopiesDialog import LastCopiesDialog
    run = {"token": "t", "path": str(path / "run1"), "why": "gone", "detail": "", "missing": 2, "changed": 0,
           "raw_shots": 2, "txy_shots": 2, "converted_shots": 0, "bytes": 1000, "seen_at": 1.7e9}
    return LastCopiesDialog({"runs": [run], "more": 0, "folders": 1, "bytes": 1000, "whole": False})


def root_duplicates(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.RootDuplicatesWindow import RootDuplicatesWindow
    window = RootDuplicatesWindow(cache)
    sighting(cache, str(path / "second"))
    return window


def copy_root(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.RootDuplicatesWindow import CopyRootDialog
    return CopyRootDialog(None, {"location": "smb://host/second", "path": str(path / "second"),
                                 "others": [{"location": "smb://host/first", "path": ""}]})


def manual_marker(cache: FolderCache, path: Path) -> QWidget:
    from helab.utils import data_roots
    from helab.views.DataRootDialogs import ManualMarkerDialog
    _, contents = data_roots.new_marker(str(path))
    return ManualMarkerDialog(None, cache, str(path), ".helab-root", contents.decode("utf-8"), "Read-only file system")


def place_root(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.DataRootDialogs import PlaceRootBox
    return PlaceRootBox(None, cache, str(path / "data" / "run"))


def large_folder(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.LargeFolderDialog import LargeFolderDialog
    return LargeFolderDialog(str(path), 2 * 10**9, 16 * 10**9, 128 * 10**9)


def quit_save(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.QuitSaveDialog import QuitSaveDialog
    return QuitSaveDialog(cache)


def debug_icons(cache: FolderCache, path: Path) -> QWidget:
    from helab.resources.icons import IconsInitUtil
    from helab.views.DebugIconsWindow import DebugIconsWindow
    IconsInitUtil.initialise_icons()  # (As main.py does before the window opens.)
    return DebugIconsWindow()


def correlation_plot(cache: FolderCache, path: Path) -> QWidget:
    """Correlations' drawing, before its first data: synthetic shots have no velocities in its range, so
    the script shows an empty pane there instead (test_every_script_and_each_library)."""
    from helab.scripts.dld.correlations_plot import CorrelationPlot
    return CorrelationPlot()


def memory_usage(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.MemoryUsageWindow import MemoryUsageWindow
    return MemoryUsageWindow()


def txy_list(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.txy_list import TxyListDialog
    return TxyListDialog("TXY for this folder", "This folder's tab and Live read:", ("m23v1", "External"), "m19v1",
                         {"m19v1": "matlab-2019", "m23v1": "matlab-2023-lab-edit"}, "As Settings",
                         "HeLab Default (m19v1) › External")


def copy_folder(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.CopiesWindow import CopyFolderDialog
    from helab.views.folder_copies import FolderCopies
    return CopyFolderDialog(FolderCopies(cache, str(path / "app")), str(path))


def move_folder(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.CopiesWindow import MoveFolderDialog
    from helab.views.folder_copies import FolderCopies
    return MoveFolderDialog(FolderCopies(cache, str(path / "app")), str(path))


def pack_folder(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.CopiesWindow import PackFolderDialog
    from helab.views.folder_copies import FolderCopies
    return PackFolderDialog(FolderCopies(cache, str(path / "app")), str(path))


def mark_original(cache: FolderCache, path: Path) -> QWidget:
    from helab.archive import records
    from helab.views.CopiesWindow import MarkDialog
    from helab.views.folder_copies import FolderCopies
    return MarkDialog(FolderCopies(cache, str(path / "app")), records.new("copy", str(path), str(path / "copy")))


def zip_benchmark(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.ZipBenchmark import ZipBenchmarkDialog
    from helab.views.folder_copies import FolderCopies
    return ZipBenchmarkDialog(FolderCopies(cache, str(path / "app")), str(path))


def copies_window(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.CopiesWindow import CopiesWindow
    from helab.views.folder_copies import FolderCopies
    copies = FolderCopies(cache, str(path / "app"))
    copies.start(str(path), str(path.parent / "copy"))
    return CopiesWindow(copies)


def convert_folder(cache: FolderCache, path: Path) -> QWidget:
    from helab.convert.profile import BUILTIN_PROFILES, file_tag
    from helab.views.explorer_convert import ConvertFolderDialog
    return ConvertFolderDialog(None, str(path), {file_tag(p): p for p in BUILTIN_PROFILES.values()}, "m19v1", "cache",
                               "", lambda profile, where: None)


def activity_window(cache: FolderCache, path: Path) -> QWidget:
    """Activity with queued tasks in two groups, the first selected (its buttons enabled)."""
    from helab.views.ActivityWindow import ActivitySources, ActivityWindow
    cache.service.submit("a", 0, str(path / "run1"), "scan")
    cache.service.submit("b", 0, str(path / "run2"), "raw_fill")
    window = ActivityWindow(ActivitySources(cache.service, cache))
    window.refresh()
    groups = window.now.topLevelItem(0)
    if groups is not None and groups.child(0) is not None:
        window.now.setCurrentItem(groups.child(0))
    return window


@covers("ExternalScriptDialog")
def test_external_script_window(qtbot: QtBot, tmp_path: Path) -> None:
    from helab.views.plots.external import ExternalScriptDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = ExternalScriptDialog(tmp_path / "analysis.m", lambda: None, parent)
    dialog.show()
    qtbot.wait(50)
    walk = Walk()
    walk(dialog, "external script")
    walk.check(covered_by("test_external_script_window"))
    dialog.close()


def update_window(cache: FolderCache, path: Path) -> QWidget:
    """The update window, its buttons for an offered release shown (a transport that never answers)."""
    from helab.build_info import BuildInfo
    from helab.updates.check import UpdateCheck
    from helab.updates.dialog import UpdateWindow

    class Silent:
        def get(self, url: str, headers: dict[str, str], done: Callable[..., None]) -> None:
            pass
    check = UpdateCheck(BuildInfo(commit="a" * 40, branch="detached"), str(path), None, transport=Silent())
    window = UpdateWindow(check, update=lambda offer, stash, confirmed: None)
    setattr(window, "_check", check)  # (Kept alive with the window.)
    for button in (window.download_button, window.update_button, window.skip_button):
        button.show()
    return window


def folder_info_window(cache: FolderCache, path: Path) -> QWidget:
    """Folder info with a read of every part, its saved results' list open beside it (its detail pane)."""
    from helab.views.FolderInfoWindow import FolderInfoSources, FolderInfoWindow
    window = FolderInfoWindow(FolderInfoSources(cache, lambda: [], lambda: None))
    folder = str(path / "run1")
    window.show_folder(folder)
    rows = [{"result_id": f"r{index}", "analysis_id": "a", "version": "1", "file_name": "a.py", "action": "Plot",
             "settings": "", "settings_full": "", "bytes": 1, "computed_at": time.time() - 600,
             "saved_at": time.time() - 600, "last_used": time.time() - 60, "damaged": False} for index in range(6)]
    window.answer = {"kind": "folder_info", "path": folder, "key": "", "root_state": "rooted", "layout": 4,
                     "read_at": time.time(), "store": "", "parts": {}, "raw": None, "layers": [], "layers_more": 0,
                     "views": [], "views_more": 0, "seed_bytes": 0, "results": {"count": 6, "bytes": 6, "rows": rows,
                                                                                "more": 0},
                     "prefs": None, "convert_prefs": None, "choices": None, "constants": None, "history": None,
                     "summary": None, "listing_at": None, "converted": []}
    window.rebuild()
    window.open_detail("results")
    return window


def allow_agents(cache: FolderCache, path: Path) -> QWidget:
    from helab.views.AgentAccess import AllowDialog
    return AllowDialog(str(path))


def agent_access(cache: FolderCache, path: Path) -> QWidget:
    """What agents may read, with a folder allowed and a script folder."""
    from agent_data import allow_only
    from helab.views.AgentAccess import AgentAccessPanel
    allow_only(path, "uuid", scripts=(path / "mine",))
    return AgentAccessPanel([str(path / "scripts")])


DIALOGS: dict[str, tuple[Callable[[FolderCache, Path], QWidget], tuple[str, ...]]] = {
    "activity": (activity_window, ("ActivityWindow",)),
    "folder info": (folder_info_window, ("FolderInfoWindow",)),
    "presets inspector": (presets_inspector, ("PresetsInspector",)),
    "folder constants": (folder_constants, ("FolderConstantsDialog", "PresetCombo")),
    "missing shots": (missing_shots, ("MissingShotsWindow",)),
    "last copies": (last_copies, ("LastCopiesDialog",)),
    "root duplicates": (root_duplicates, ("RootDuplicatesWindow",)),
    "copy root": (copy_root, ("CopyRootDialog",)),
    "manual marker": (manual_marker, ("ManualMarkerDialog",)),
    "place root": (place_root, ("PlaceRootBox",)),
    "large folder": (large_folder, ("LargeFolderDialog",)),
    "quit save": (quit_save, ("QuitSaveDialog",)),
    "debug icons": (debug_icons, ("DebugIconsWindow", "_IconGroup")),
    "memory usage": (memory_usage, ("MemoryUsageWindow",)),
    "correlation plot": (correlation_plot, ("CorrelationPlot",)),
    "txy list": (txy_list, ("TxyListDialog", "TxyListEditor")),
    "convert folder": (convert_folder, ("ConvertFolderDialog",)),
    "allow agents": (allow_agents, ("AllowDialog",)),
    "agent access": (agent_access, ("AgentAccessPanel",)),
    "copy folder": (copy_folder, ("CopyFolderDialog",)),
    "move folder": (move_folder, ("MoveFolderDialog",)),
    "pack folder": (pack_folder, ("PackFolderDialog",)),
    "zip benchmark": (zip_benchmark, ("ZipBenchmarkDialog",)),
    "mark original": (mark_original, ("MarkDialog",)),
    "copies": (copies_window, ("CopiesWindow",)),
    "update window": (update_window, ()),  # (helab/updates, outside the guarded packages: walked anyway.)
}
COVERED.update({name: f"test_dialog[{case}]" for case, (_, names) in DIALOGS.items() for name in names})


@pytest.mark.parametrize("case", list(DIALOGS))
def test_dialog(case: str, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    make, names = DIALOGS[case]
    service, cache = frozen(monkeypatch)
    try:
        window = make(cache, tmp_path)
        qtbot.addWidget(window)
        window.show()
        qtbot.wait(50)
        walk = Walk()
        walk(window, case)
        walk.check(names)
        if isinstance(window, QDialog):
            window.reject()
        window.close()
    finally:
        service.shutdown()



# Message boxes HeLab builds where it asks (``QMessageBox(...)`` with its own buttons), each walked
# as it opens (``exec`` caught), and how to make each ask.
def ask_old_traces(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.HelabMainWindow import HelabMainWindow
    HelabMainWindow._ask_delete_old_traces(parent, 3, 4_000, "/helab-test-nowhere/io-traces")  # type: ignore[arg-type]


def ask_replace_or_add(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.plots.presets import replace_or_add
    replace_or_add(parent, "Open preset", "Replace the open plots, or add beside them?")


def ask_preset_confirm(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.plots.presets import confirm
    confirm(parent, "Delete preset", "Delete the preset?", "Delete")


def ask_cache_tab(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.CacheTab import CacheTab
    CacheTab(cache, app_settings(), parent)._confirm("Clear", "Clear cached data?", "Clear")


def ask_converter_tab(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.ConverterTab import ConverterTab
    ConverterTab(cache, app_settings(), parent).confirm("Delete profile", "Delete mine?", "Delete")


def ask_data_roots_tab(cache: FolderCache, parent: QWidget) -> None:
    from helab.views.DataRootsTab import DataRootsTab
    DataRootsTab(cache, parent)._confirm("Forget", "Forget this data root?", "Forget")


ASKS: dict[str, Callable[[FolderCache, QWidget], None]] = {
    "old I/O traces": ask_old_traces, "replace or add": ask_replace_or_add, "preset confirm": ask_preset_confirm,
    "Cache tab": ask_cache_tab, "TXY converter tab": ask_converter_tab, "Data roots tab": ask_data_roots_tab}

# Dialogs Qt builds itself, or HeLab's boxes this file doesn't open, and why (they aren't classes,
# so the class guard can't see them).
INLINE_SKIPPED = {
    "QMessageBox.question / warning / information / about": "Qt's own box with Qt's standard buttons, named by "
    "their text; no handle before it shows, so no IDs (Work online?, alerts, About HeLab)",
    "QInputDialog.getText / getInt (Open Folder, scan depth, Live interval, preset and profile names)": "Qt's own "
    "dialog: its field is named by its label (Qt sets the label's buddy), OK and Cancel by their text; no IDs. "
    "A runner types into the focused field",
    "QFileDialog (screenshots, profiles, script folders, cache folder)": "the system's dialog on macOS and "
    "Windows, outside Qt's widgets",
    "Disk cache questions (CacheDialogs), clock skew, old logs, plots not reopened, RAM report, cache move's "
    "result and progress": "built from live state (a held save, a sighting, a finished move); their buttons get "
    "IDs the same way (identify_buttons) as the boxes walked above",
}


@pytest.mark.parametrize("case", list(ASKS))
def test_message_box(case: str, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from PyQt6.QtWidgets import QMessageBox
    walk = Walk()

    def opened(box: QMessageBox) -> int:
        box.show()
        walk(box, case)
        box.close()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", opened)
    service, cache = frozen(monkeypatch)
    parent = QWidget()
    qtbot.addWidget(parent)
    try:
        ASKS[case](cache, parent)
    finally:
        service.shutdown()
    assert walk.seen, "No box opened"
    walk.check(())


def test_the_walk_finds_unnamed_controls_and_repeated_ids(qtbot: QtBot) -> None:
    """The walk itself: an icon-only button, an unlabelled box and a reused ID are each listed; a
    labelled button, a buddy's box and a hidden page's repeat are not."""
    from PyQt6.QtWidgets import QSpinBox, QToolButton, QVBoxLayout
    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    icon_only, named = QToolButton(), QPushButton("&Save")
    labelled, unlabelled = QSpinBox(), QSpinBox()
    buddy = QLabel("&Shots")
    buddy.setBuddy(labelled)
    hidden = QPushButton("Save")
    no_id, tabs = QPushButton("Load"), QTabBar()
    tabs.addTab("Plots")
    tabs.addTab("")
    widgets: list[QWidget] = [icon_only, named, buddy, labelled, unlabelled, hidden, no_id, tabs]
    for widget in widgets:
        layout.addWidget(widget)
    ids: list[tuple[QWidget, str]] = [(icon_only, "icon"), (named, "save"), (labelled, "shots"),
                                      (unlabelled, "shots"), (hidden, "save"), (tabs, "tabs")]
    for widget, ident in ids:
        widget.setObjectName(ident)
        widget.setAccessibleIdentifier(ident)
    hidden.hide()
    window.show()
    assert effective_name(named) == "Save" and effective_name(labelled) == "Shots"
    missing = unnamed(window)
    assert sorted(line.split(": ", 1)[1] for line in missing) == sorted([
        "no name", "no name", "ID 'shots' also used by QSpinBox#shots < QWidget", "no ID", "tab 1 has no name"]), missing
    icon_only.setObjectName("other")
    assert any("accessible identifier 'icon' isn't its ID" in line for line in unnamed(window))


def widget_classes() -> dict[str, type]:
    """Every QWidget subclass defined in a module of helab/views, helab/analysis or helab/scripts (by
    class name; unique there), less helab/scripts/legacy_plotly (the old Dash scripts, not loaded)."""
    import importlib
    import inspect
    found: dict[str, type] = {}
    paths = [path for package in GUARDED for path in sorted((HELAB / package).rglob("*.py"))
             if "legacy_plotly" not in path.parts]
    for path in paths:
        module = importlib.import_module(".".join(("helab", *path.relative_to(HELAB).with_suffix("").parts)))
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and issubclass(cls, QWidget):
                assert found.setdefault(name, cls) is cls, f"Two widget classes named {name}"
    return found


def test_every_widget_class_is_walked_or_skipped_with_a_reason() -> None:
    """A new window, dialog or widget in helab/views, or a plot's widget in helab/analysis or
    helab/scripts, must be opened by a case here (``covers``,
    ``DIALOGS``) or skipped with its reason (``SKIPPED``)."""
    classes = set(widget_classes())
    assert not classes - set(COVERED) - set(SKIPPED), (
        f"Widget classes no case opens: {sorted(classes - set(COVERED) - set(SKIPPED))}. Open each in a case "
        "here (with synthetic data if its controls need a folder or a plot), or add it to SKIPPED with why.")
    assert not (set(COVERED) | set(SKIPPED)) - classes, f"Listed but gone: {sorted((set(COVERED) | set(SKIPPED)) - classes)}"
    assert not set(COVERED) & set(SKIPPED)

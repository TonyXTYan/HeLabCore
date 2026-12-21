"""A filesystem tree whose Qt queries only read memory.

Directory discovery and status computation belong to IOService's helper
processes. Native icons are supplied by a separate helper and held in memory.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import datetime
import heapq
import logging
import math
import os
import time
from typing import Any, Iterator, cast, overload
from uuid import uuid4

from PyQt6.QtCore import QAbstractItemModel, QModelIndex, QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import QApplication, QStyle, QTreeView

from helab.models.StatusReport import StatusReport
from helab.resources.icons import StatusIcons
from helab.utils.io_service import IORequest, IOService, get_io_service
from helab.utils.number_format import byte_size
from helab.utils import folder_cache
from helab.utils.folder_cache import SCANS, analysis_cached_text, data_root_text, get_folder_cache
from helab.utils.time_format import relative_age
from helab.utils.cache_freshness import CacheFreshness, cache_freshness, data_as_of, metadata_date


def _date_text(timestamp: float) -> str:
    """A source file's or folder's time as local time, "" if the OS can't convert it (a corrupt
    far-future mtime on a share: Windows' localtime refuses those past about year 3000)."""
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return ""


def _stamp(timestamp: float | None) -> str:
    """An exact local time with its age, e.g. "2026-10-09 00:16:08 (2h ago)"."""
    if timestamp is None or not (exact := _date_text(timestamp)):
        return "date not recorded"
    return f"{exact} ({relative_age(time.time() - timestamp)})"


# A cache's freshness against the folder's observed modified time, as a suffix.
_FRESHNESS = {CacheFreshness.UNCHANGED: " · folder not modified since",
              CacheFreshness.POSSIBLY_OLD: " · may be outdated",
              CacheFreshness.CHANGED: " · changes detected (different TXY fingerprints)",
              CacheFreshness.UNKNOWN: " · freshness unknown"}


@dataclass(eq=False)
class FolderNode:
    path: str
    parent: FolderNode | None = None
    row: int = 0
    children: list[FolderNode] = field(default_factory=list)
    loaded: bool = False
    state: str = "idle"
    error: str = ""
    modified: float | None = None
    modified_observed_at: float | None = None
    saved_modified: float | None = None
    scanned_at: float | None = None
    report: StatusReport | None = None
    signature: str = ""
    checked_at: float = 0
    empty: bool | None = None
    cached_report: bool = False
    raw_count: int = 0
    txy_count: int = 0
    scan_skipped: bool = False
    # A manual retry with no timeout: when it was requested, and entries listed so far.
    retry_since: float | None = None
    listed: int = 0
    # When the row's listing/check was queued or started (wall clock), for tooltips.
    state_since: float | None = None
    # Status derived from the subfolders ("something"/"nothing", or "" to show the
    # folder's own) and whether it may be outdated. ``subtree_info`` is the record
    # shown: derived now from this tab's listed subfolders (``subtree_live``) or
    # saved earlier. ``subtree_saved`` is the saved record a listing sent.
    # ``report`` stays this folder's own checked files.
    subtree: str = ""
    subtree_older: bool = False
    subtree_info: dict[str, Any] | None = None
    subtree_live: bool = False
    subtree_saved: dict[str, Any] | None = None
    # Whether the folder had subfolders at its last listing (saved with its summary);
    # None if unknown. An unlisted folder known to have none shows no expand arrow.
    has_dirs: bool | None = None
    # Working offline: when the saved listing shown was made, and whether the folder was never
    # listed while online (its subfolders unknown; only those leading to data roots show).
    offline_listed_at: float | None = None
    offline_unlisted: bool = False


class SnapshotFileSystemModel(QAbstractItemModel):
    COLUMN_NAME = 0
    COLUMN_SIZE = 1
    COLUMN_TYPE = 2
    COLUMN_DATE_MODIFIED = 3
    COLUMN_STATUS_NUMBER = 4
    COLUMN_STATUS_ICON = 5
    COLUMN_RIGHTFILL = 6
    # The badges after the status icon: QIcons, and "load" where the delegate draws the load's spinner.
    STATUS_EXTRA_ICONS_ROLE = int(Qt.ItemDataRole.UserRole) + 1
    # The row's activity: "load", "queued" or "paused" (its load), shown beside the status icon
    # in the RAM badge's place; "check" or "check_queued" (its listing or status check), a small
    # spinner or dotted ring on the status icon, or a full one in its place before the first
    # status; or "".
    ACTIVITY_ROLE = int(Qt.ItemDataRole.UserRole) + 10
    # Seconds a load must wait before its row shows the queued indicator instead of a spinner.
    QUEUED_INDICATOR_DELAY = 0.5
    statusReady = pyqtSignal(str)
    directoryLoaded = pyqtSignal(str)
    rootPathChanged = pyqtSignal(str)
    activityChanged = pyqtSignal()
    refreshStateChanged = pyqtSignal()

    def __init__(self, parent: QObject | None = None, service: IOService | None = None) -> None:
        super().__init__(parent)
        self.service = service or get_io_service()
        self.cache = get_folder_cache(self.service)
        style = QApplication.style()
        self._folder_icon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon) if style else QIcon()
        self._cache_options: dict[str, Any] = folder_cache.store_options()
        self.owner = uuid4().hex
        self.generation = 0
        self.root: FolderNode | None = None
        self.nodes: dict[str, FolderNode] = {}
        self.view: QTreeView | None = None
        self.closed = False
        # Inside ``one_activity`` (a depth), and whether a row changed meanwhile.
        self._holding_activity = 0
        self._activity_held = False
        self._refresh_sequence = 0
        self._refresh_paths: set[str] = set()
        self._refresh_submitting = False
        # Folder names each request has listed; None when it joined a running job
        # and missed earlier names, so it must not prune children.
        self._scan_seen: dict[IORequest, set[str] | None] = {}
        self._tree_requests: dict[str, IORequest] = {}
        # Folders whose details (browse step 2) wait for Refresh to finish.
        self._refresh_details: set[str] = set()
        self.folder_opened_path: str | None = None
        # Dataset loads by path ("queued", "loading" or "paused"); kept across root changes
        # because background loads outlive the visible tree.
        self.load_states: dict[str, str] = {}
        # When each folder's load state last changed (monotonic), for the queued indicator's delay.
        self.load_state_since: dict[str, float] = {}
        # The tab's selected folder whose automatic load waits while the disk cache is 80% full.
        self.auto_load_paused_path: str | None = None
        # Folders whose load stopped, or didn't start, for being large: (estimate, refused).
        self.large_paths: dict[str, tuple[int, bool]] = {}
        self.cache.resultReady.connect(self._on_event)
        self.cache.snapshotChanged.connect(self._shared_snapshot_changed)
        self.cache.datasetChanged.connect(self._shared_dataset_changed)
        self.cache.diskCacheChanged.connect(self._shared_dataset_changed)
        self.cache.scanHistoryChanged.connect(self._shared_dataset_changed)
        self.cache.folderIconChanged.connect(self._folder_icon_changed)
        self.cache.subtreeChanged.connect(self._shared_subtree_changed)
        self.cache.savedRefreshed.connect(self._saved_refreshed)
        self.cache.cacheRemoved.connect(self._cache_removed)
        self.cache.dataRootsChanged.connect(self._data_root_changed)
        self.cache.resultCountsChanged.connect(self._result_counts_changed)
        # Locations waiting for Same folder or Copy: their rows show ROOT_PENDING (memory only).
        self._pending_roots = {str(entry["path"]) for entry in self.cache.root_duplicates.values()}
        self.cache.rootDuplicatesChanged.connect(self._root_duplicates_changed)
        self.cache.offlineChanged.connect(self._offline_changed)

    def node(self, index: QModelIndex) -> FolderNode | None:
        return cast(FolderNode, index.internalPointer()) if index.isValid() else None

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if row < 0 or column < 0 or column >= self.columnCount() or parent.column() > 0:
            return QModelIndex()
        node = self.node(parent)
        children = node.children if node else ([self.root] if self.root else [])
        if row >= len(children):
            return QModelIndex()
        return self.createIndex(row, column, children[row])

    @overload
    def parent(self, child: QModelIndex) -> QModelIndex: ...

    @overload
    def parent(self) -> QObject | None: ...

    def parent(self, child: QModelIndex | None = None) -> QObject | QModelIndex | None:
        if child is None:
            return QObject.parent(self)
        node = self.node(child)
        if node is None or node.parent is None:
            return QModelIndex()
        return self.createIndex(node.parent.row, 0, node.parent)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.column() > 0:
            return 0
        node = self.node(parent)
        return len(node.children) if node else int(self.root is not None)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 7

    def hasChildren(self, parent: QModelIndex = QModelIndex()) -> bool:
        if parent.column() > 0:
            return False
        node = self.node(parent)
        return (bool(node.children) or not node.loaded and node.has_dirs is not False) if node else self.root is not None

    def canFetchMore(self, parent: QModelIndex) -> bool:
        node = self.node(parent)
        return bool(node and not node.loaded and node.has_dirs is not False and node.state == "idle")

    def fetchMore(self, parent: QModelIndex) -> None:
        node = self.node(parent)
        if node is not None:
            self.request_scan(node.path)

    def status_freshness(self, node: FolderNode) -> CacheFreshness:
        if (node.cached_report and node.saved_modified is not None and node.modified is not None
                and abs(node.modified - node.saved_modified) >= 2.0):
            return CacheFreshness.POSSIBLY_OLD
        return cache_freshness(node.scanned_at, node.modified)

    def data_freshness(self, node: FolderNode) -> CacheFreshness:
        info = self.cache.cache_status(node.path).info
        as_of = data_as_of(info)
        changed = bool(not node.cached_report and node.scanned_at is not None and as_of is not None
                       and node.scanned_at >= as_of and node.signature and info.get("signature")
                       and node.signature != info["signature"])
        return cache_freshness(as_of, node.modified, changed=changed)

    def display_status(self, node: FolderNode) -> str | None:
        """The folder's own status when it holds data, else one derived from its subfolders."""
        own = node.report.status if node.report else None
        return own if own in StatusReport.STATUS_CONTAINS_DATA_HERE else node.subtree or own

    def display_older(self, node: FolderNode) -> bool:
        if node.subtree and not (node.report and node.report.status in StatusReport.STATUS_CONTAINS_DATA_HERE):
            return node.subtree_older
        return self.status_freshness(node) == CacheFreshness.POSSIBLY_OLD

    def _derive(self, node: FolderNode) -> bool:
        """Derive the folder's status from its subfolders; returns whether it changed.

        Any listed subfolder with data makes it "something"; it is "nothing" when the
        listing is complete and every subfolder was checked and has nothing; with some
        unchecked its own status shows. Only when no listed subfolder was checked (or
        none is listed yet) does the saved result show. Subfolders count with what
        they show, including their own saved results, so this never recurses.
        """
        own = node.report.status if node.report else None
        info: dict[str, Any] | None = None
        live = False
        if own not in StatusReport.STATUS_CONTAINS_DATA_HERE:
            statuses = [(self.display_status(child), child) for child in node.children]
            checked = [(status, child) for status, child in statuses if status is not None]
            if checked or node.loaded and not node.children:
                live = True
                own_older = node.report is not None and self.status_freshness(node) == CacheFreshness.POSSIBLY_OLD
                data = [child for status, child in checked if status in StatusReport.STATUS_CONTAINS_DATA]
                status, older = "", False
                if data:
                    # Possibly outdated only when every subfolder showing data may be.
                    status, older = "something", own_older or all(self.display_older(child) for child in data)
                elif (node.loaded and node.children and len(checked) == len(statuses)
                      and all(status in StatusReport.STATUS_NOTHING for status, _ in checked)):
                    status = "nothing"
                    older = own_older or any(self.display_older(child) for child in node.children)
                info = {"status": status, "older": older, "derived_at": time.time(),
                        "modified": node.modified, "data": len(data), "checked": len(checked),
                        "total": len(statuses)}
                if not status and (not node.loaded or bool(node.children)):
                    # Partial listings and unchecked children cannot disprove a saved result.
                    saved = self.cache.subtree(node.path, node.subtree_saved)
                    if saved:
                        # A child checked in this session may contradict that saved result.
                        # Keep it visible, but signal that it needs rechecking.
                        checked_here = any((child.report is not None and not child.cached_report)
                                           or child.subtree_live for _, child in checked)
                        info, live = ({**saved, "older": True}
                                      if checked_here and saved["status"] == "something" else saved), False
                if not info["status"] and node.subtree:
                    logging.debug("Derived status of %s cleared (was %s): %d of %d subfolders checked, none with data",
                                  node.path, node.subtree, len(checked), len(statuses))
                if node.loaded and live:
                    self._save_subtree(node, info)
            else:
                saved = self.cache.subtree(node.path, node.subtree_saved)
                if saved:
                    info = saved
        subtree = info["status"] if info else ""
        older = False if info is None else info["older"] if live else self._saved_subtree_older(node, info)
        unchanged = (subtree, older, live) == (node.subtree, node.subtree_older, node.subtree_live)
        node.subtree, node.subtree_older, node.subtree_info, node.subtree_live = subtree, older, info, live
        return not unchanged

    @staticmethod
    def _saved_subtree_older(node: FolderNode, info: dict[str, Any]) -> bool:
        """A saved derivation may be outdated when the folder changed after it."""
        saved_modified = metadata_date(info.get("modified"))
        if (saved_modified is not None and node.modified is not None
                and abs(node.modified - saved_modified) >= 2.0):
            return True
        return bool(info["older"]) or cache_freshness(info["derived_at"], node.modified) == CacheFreshness.POSSIBLY_OLD

    def _save_subtree(self, node: FolderNode, info: dict[str, Any]) -> None:
        """Save a complete listing's derivation when it differs from the saved one,
        including its outdated hint, so the save date stays meaningful."""
        saved = self.cache.subtree(node.path, node.subtree_saved)
        if saved is None and not info["status"]:
            return
        if (saved and (saved["status"], self._saved_subtree_older(node, saved)) == (info["status"], info["older"])
                and (node.modified is None or saved.get("modified") == node.modified)):
            return
        self.cache.save_subtree(node.path, info, self._cache_options)

    def _update_ancestors(self, node: FolderNode) -> None:
        """The folder's status or subfolders changed: re-derive it and, while that
        changes what they show, its ancestors."""
        if self._derive(node):
            self.changed(node)
        parent = node.parent
        while parent is not None and self._derive(parent):
            self.changed(parent)
            parent = parent.parent

    def observe_modified(self, path: str, modified: object, observed_at: object) -> None:
        """A folder modification time seen outside browsing, e.g. by a load's check."""
        node = self.nodes.get(path)
        if node is not None:
            self._observe_modified(node, modified, observed_at)
            self.changed(node)
            self._update_ancestors(node)

    @staticmethod
    def _observe_modified(node: FolderNode, modified: object, observed_at: object) -> None:
        observed = metadata_date(observed_at)
        if node.modified_observed_at is not None and (observed is None or observed < node.modified_observed_at):
            return
        node.modified = metadata_date(modified)
        node.modified_observed_at = observed

    def data(self, index: QModelIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> object:
        node = self.node(index)
        if node is None:
            return None
        column = index.column()
        load_state = self.load_states.get(node.path, "")
        # A load queued for a moment (behind its folder's listing, or beside its cached read)
        # shows as loading: the queued indicator would flash between two spinners.
        briefly_queued = load_state == "queued" and (
            time.monotonic() - self.load_state_since.get(node.path, 0.0) < self.QUEUED_INDICATOR_DELAY)
        # Likewise a listing or status check queued for a moment spins rather than flash its ring.
        check_queued = node.state == "queued" and (
            time.time() - (node.state_since or 0.0) >= self.QUEUED_INDICATOR_DELAY)
        activity = ("load" if load_state == "loading" or briefly_queued else load_state
                    or ("check_queued" if check_queued else "check" if node.state in ("queued", "running") else ""))
        if role == self.ACTIVITY_ROLE:
            return activity
        if role == int(Qt.ItemDataRole.ToolTipRole):
            return self._tooltip(node, load_state)
        if role == int(Qt.ItemDataRole.ForegroundRole) and node.error:
            return QColor("#b86c1d")
        if role == int(Qt.ItemDataRole.DisplayRole):
            if column == self.COLUMN_NAME:
                return os.path.basename(node.path.rstrip(os.sep)) or node.path
            if column == self.COLUMN_DATE_MODIFIED and node.modified is not None:
                return _date_text(node.modified)
            if column == self.COLUMN_STATUS_NUMBER:
                return str(node.report.count) if node.report and node.report.count >= 0 else ""
            if column == self.COLUMN_STATUS_ICON and node.error:
                if node.state != "error":
                    return "Cancelled"
                # The scan-failed badge says this; the error stays in the tooltip.
                return "" if self.cache.scan_history(node.path)["blocked"] else "Unavailable"
        if role == int(Qt.ItemDataRole.DecorationRole) and column == self.COLUMN_NAME:
            icon = self.cache.folder_icons.get(node.path)
            return icon if icon is not None and not icon.isNull() else self._folder_icon
        if role == int(Qt.ItemDataRole.DecorationRole) and column == self.COLUMN_STATUS_ICON:
            # The last known status stays while the folder is checked or loaded.
            status = self.display_status(node)
            if status:
                icons = StatusIcons.ICONS_STATUS_OLDER if self.display_older(node) else StatusIcons.ICONS_STATUS
                return icons.get(status)
        if role == self.STATUS_EXTRA_ICONS_ROLE:
            # Build icons from in-memory values; never call methods that update caches.
            extras = [k for k in (node.report.extra_icons if node.report else [])
                      if k not in ("ram", "ram_single", "ram_opened", "cached", "cached_older", "scan_failed")]
            if node.path in self.cache.data_roots:
                extras.insert(0, "data_root")  # Beside the status icon: this folder holds a .helab-root.
            if self.cache.pending_root(node.path) is not None:
                extras.insert(0, "root_pending")  # Same folder or a copy? RAM only until answered.
            if self.cache.scan_history(node.path)["blocked"]:
                extras.append("scan_failed")
            prefs = self.cache.folder_prefs(node.path)
            extras += [key for key in ("no_cache", "no_auto_load") if prefs[key]]
            older = self.data_freshness(node) in (CacheFreshness.POSSIBLY_OLD, CacheFreshness.CHANGED)
            # A load takes the RAM badge's place (a check spins on the status icon instead).
            badges: dict[str, QIcon | str] = {
                "load": "load", "queued": StatusIcons.ICON_LOAD_QUEUED, "paused": StatusIcons.ICON_LOAD_PAUSED}
            badge = badges.get(activity)
            # The activity badge takes the RAM badge's place; the data cache's badge stays after it.
            cached = ""
            opened = bool(self.cache.current_dataset(node.path))
            if opened:
                extras.append("ram_opened")
                if self.cache.disk_cached(node.path) and older:
                    cached = "cached_older"
            elif self.cache.disk_cached(node.path):
                cached = "cached_older" if older else "cached"
            shown: list[QIcon | str] = [StatusIcons.ICONS_EXTRA[k] for k in extras
                                        if k in StatusIcons.ICONS_EXTRA and not (badge and k == "ram_opened")]
            if badge is not None:
                shown.append(badge)
            if cached in StatusIcons.ICONS_EXTRA:
                shown.append(StatusIcons.ICONS_EXTRA[cached])
            if self.cache.analysis_cached(node.path) is not None:
                shown.append(StatusIcons.ICONS_EXTRA["report"])  # Saved analysis results reuse will use.
            return shown
        return None

    def _tooltip(self, node: FolderNode, load_state: str) -> str:
        """One fact per line, in a fixed order, each matching what the row shows:

        path · activity (busy only) · Here (own files) · Subfolders (with a derived
        status's freshness) · Folder modified · Status cache/checked · Data cache (each
        with its date and freshness against that modified time) · RAM · scan failures
        · one action hint.

        Qt does not rebuild an open tooltip while the mouse rests, so busy lines give
        start times rather than elapsed counters, and FolderExplorer re-shows an open
        tooltip when its row changes. Memory only, like all rendering.
        """
        from helab.utils.scan_history import history_tooltip
        lines = [node.path]
        busy = node.state in ("queued", "running")
        report = node.report
        if busy:
            request = self._tree_requests.get(node.path)
            check = request is not None and request.operation == "scan"
            text = (("Queued to check folder status" if check else "Queued to list folder") if node.state == "queued"
                    else "Checking folder status…" if check else "Listing folder…")
            if node.state_since is not None:
                text += f" since {datetime.fromtimestamp(node.state_since):%H:%M:%S}"
            if node.retry_since is not None:
                text += " · no time limit"
            lines.append(text + (" · showing last results" if report else ""))
        elif node.error:
            lines.append("Last check cancelled · showing earlier results" if node.state == "cancelled"
                         else f"Last check failed: {node.error.removesuffix(' — Retry')} · showing earlier results")
        if load_state:
            lines.append({"loading": "Loading dataset…", "queued": "Queued to load dataset",
                          "paused": "Loading paused while the current tab browses or loads"}.get(load_state, load_state))
        elif node.path == self.auto_load_paused_path:
            lines.append("Auto-load paused — disk cache 80% full · right-click › Load data")
        elif node.path in self.large_paths:
            estimate, refused = self.large_paths[node.path]
            lines.append(f"Too large to load · ~{byte_size(estimate, 'ram')} in RAM, over "
                         f"{self.cache.ram_limits.load_refuse}% of RAM" if refused else
                         f"Large folder · ~{byte_size(estimate, 'ram')} in RAM · right-click › Load data")
        prefs = self.cache.folder_prefs(node.path)
        if prefs["no_cache"]:
            lines.append("Not cached: your choice")
        if prefs["no_auto_load"]:
            lines.append("Not auto-loaded: your choice")
        lines.append("Here: " + self._own_text(node) + self._on_read_text(node))
        lines.append("Subfolders: " + self._subfolders_text(node))
        # Each cache: its date and its freshness against the folder's modified time, stated once.
        disk_cached = self.cache.disk_cached(node.path)
        if report or disk_cached:
            lines.append("Folder modified: " + (_stamp(node.modified) if node.modified is not None else "not known yet"))
        if text := data_root_text(self.cache, node.path):
            lines.append(text)
        if report:
            # Loaded from cache and not rechecked, or checked in this session: a fresh
            # check only notes a later sign of change.
            freshness = self.status_freshness(node)
            lines.append(("Status cache: " if node.cached_report else "Status checked: ") + _stamp(node.scanned_at)
                         + (_FRESHNESS[freshness] if node.cached_report or freshness in (
                             CacheFreshness.POSSIBLY_OLD, CacheFreshness.CHANGED) else ""))
        if disk_cached:
            saved_at = metadata_date(self.cache.cache_status(node.path).info.get("saved_at"))
            lines.append("Data cache: " + _stamp(saved_at) + _FRESHNESS[self.data_freshness(node)])
        if text := analysis_cached_text(self.cache, node.path):
            lines.append(text)
        if self.cache.current_dataset(node.path):
            lines.append("Data: shared RAM dataset open (read-only arrays)")
        clock = bool(self.display_status(node)) and not busy and not load_state and self.display_older(node)
        history = self.cache.scan_history(node.path)
        if text := history_tooltip(history, time.time()):
            lines.append(text)
        if warning := self.cache.scan_history_errors.get(node.path):
            lines.append(warning)
        if warning := self.cache.cache_read_errors.get(node.path):
            lines.append(f"Saved results unknown: {warning}")
        if self.cache.offline and not busy:
            saved_at = node.offline_listed_at or node.scanned_at
            lines.append("Offline: not listed while online" if node.offline_unlisted and not node.children else
                         f"Offline: showing saved results from {_stamp(saved_at)}" if saved_at is not None
                         else "Offline: nothing saved for this folder")
        elif not busy and not load_state and not history["blocked"]:
            if node.error:
                lines.append("Use Retry / Refresh to try again.")
            elif report is None and not node.subtree:
                lines.append("Select the folder to check it.")
            elif clock and node.subtree_live and node.subtree == self.display_status(node):
                # Its listing is current; the outdated part is a subfolder's result.
                lines.append("Select the outdated subfolder to check it again.")
            elif clock or node.cached_report or (node.subtree and not node.subtree_live):
                lines.append("Select the folder to check it again.")
        return "\n".join(lines)

    def _on_read_text(self, node: FolderNode) -> str:
        """Stage 3 (S3~5): the shots a load would convert from their raw files, in store-v4."""
        count = self.cache.on_read_shots(node.path, node.raw_count, node.txy_count) if node.report else 0
        return f" · {count:,} converted when loaded" if count else ""

    @staticmethod
    def _own_text(node: FolderNode) -> str:
        """The folder's own files, from its last check."""
        report = node.report
        if report is None:
            return "not checked yet"
        raw, txy = node.raw_count, node.txy_count

        def shots(count: int) -> str:
            return f"{count:,} shot" + ("" if count == 1 else "s")
        if report.status == "ok":
            return f"{shots(txy)}, all converted"
        if report.status == "fixable":
            return f"{txy:,} of {shots(raw)} converted"
        if report.status in ("warning", "critical"):
            if not raw:
                return f"{shots(txy)} converted, no raw files"
            if not txy:
                return f"{shots(raw)}, none converted"
            return (f"{raw:,} raw, {txy:,} converted · "
                    + ("converted shots without matching raw files" if report.status == "critical"
                       else "raw and converted shots do not match"))
        return "empty folder" if node.empty else "no TXY files"

    def _subfolders_text(self, node: FolderNode) -> str:
        """What is known about the subfolders: listed in this tab, else saved."""
        info = node.subtree_info
        saved = info is not None and not node.subtree_live
        if node.offline_unlisted and not node.children:
            return "not listed while online"
        if node.loaded or node.children:
            total = len(node.children)
            if total == 0:
                return "none"
            if not saved:
                statuses = [self.display_status(child) for child in node.children]
                data = sum(status in StatusReport.STATUS_CONTAINS_DATA for status in statuses)
                checked = sum(status is not None for status in statuses)
                outdated = " · may be outdated" if node.subtree and node.subtree_older else ""
                if data:
                    return f"{total:,} · TXY data in {data:,}{outdated}"
                if checked == total and all(status in StatusReport.STATUS_NOTHING for status in statuses):
                    return f"{total:,} · all checked, no TXY data{outdated}"
                return (f"{total:,} · none checked yet" if not checked
                        else f"{total:,} · {checked:,} checked, no TXY data so far")
        elif node.has_dirs is False:
            return "none"
        if info is not None and saved:
            what = f"TXY data in {info['data']:,}" if info["status"] == "something" else "all checked, no TXY data"
            outdated = " · may be outdated" if node.subtree_older else ""
            return f"{info['total']:,} · {what} · saved {_stamp(info['derived_at'])}{outdated}"
        return "not listed yet"

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = int(Qt.ItemDataRole.DisplayRole)) -> object:
        if orientation == Qt.Orientation.Horizontal and role == int(Qt.ItemDataRole.DisplayRole):
            return ["Name", "Size", "Type", "Modified", "Counts", "Status", ""][section]
        return None

    def filePath(self, index: QModelIndex) -> str:
        node = self.node(index)
        return node.path if node else ""

    def path_index(self, path: str, column: int = 0) -> QModelIndex:
        node = self.nodes.get(os.path.abspath(path))
        return self.createIndex(node.row, column, node) if node else QModelIndex()

    def rootPath(self) -> str:
        return self.root.path if self.root else ""

    def setRootPath(self, path: str, *, scan: bool = True) -> QModelIndex:
        self.cache.cancel(self.owner)
        self._reset_refresh()
        self._scan_seen.clear()
        self._tree_requests.clear()
        self.generation += 1
        self.beginResetModel()
        self.root = FolderNode(os.path.abspath(path))
        self.nodes = {self.root.path: self.root}
        self.endResetModel()
        self.rootPathChanged.emit(self.root.path)
        if scan:
            self.request_scan(self.root.path, priority=True)
        return self.path_index(self.root.path)

    def fetch_status(self, path: str) -> StatusReport:
        node = self.nodes.get(path)
        if node and node.report:
            return node.report
        return StatusReport(path, "loading" if node and node.state in ("queued", "running") else "unknown", -1, [])

    def set_load_state(self, path: str, state: str) -> None:
        if state:
            if self.load_states.get(path) != state:
                self.load_state_since[path] = time.monotonic()
            self.load_states[path] = state
        else:
            self.load_state_since.pop(path, None)
            if self.load_states.pop(path, None) is None:
                return
        node = self.nodes.get(path)
        if node:
            self.changed(node)

    def changed(self, node: FolderNode) -> None:
        self.dataChanged.emit(self.path_index(node.path), self.path_index(node.path, 6))
        if self._holding_activity:
            self._activity_held = True  # (Said once, at ``one_activity``'s end.)
        else:
            self.activityChanged.emit()

    def request_folder_icons(self, paths: list[str]) -> bool:
        """Called after viewport changes, never by data() or other render queries."""
        if self.closed or self.root is None:
            return False
        if self.cache.offline:
            return True  # Working offline: generic icons (and those already in memory).
        missing = [path for path in dict.fromkeys(paths)
                   if path in self.nodes and path not in self.cache.folder_icons][:64]
        if not missing:
            return True
        return self.cache.submit(self.owner, self.generation, self.root.path, "icons",
                                 {"paths": missing}, timeout=5.0)

    def _data_root_changed(self, path: str) -> None:
        if not self.closed and (node := self.nodes.get(path)) is not None:
            self.changed(node)

    def _root_duplicates_changed(self) -> None:
        """A location became pending or was answered: its rows and their descendants change."""
        if self.closed:
            return
        pending = {str(entry["path"]) for entry in self.cache.root_duplicates.values()}
        touched, self._pending_roots = pending ^ self._pending_roots, pending
        for path, node in self.nodes.items():
            if any(path == top or path.startswith(top.rstrip("/\\") + os.sep) for top in touched):
                self.changed(node)

    def _folder_icon_changed(self, path: str) -> None:
        if not self.closed and path in self.nodes:
            index = self.path_index(path)
            self.dataChanged.emit(index, index, [int(Qt.ItemDataRole.DecorationRole)])

    def request_scan(self, path: str, *, priority: bool = False, force: bool = False,
                     metadata_only: bool = False, automatic: bool = False, no_timeout: bool = False,
                     listing_only: bool = False) -> bool:
        """Browse a folder (list names, then details in the background) or, with
        ``metadata_only``, run a folder status check. ``no_timeout`` is for a manual retry of
        one folder: it runs until done or cancelled. ``listing_only`` refreshes
        tree entries without details, status updates or automatic dataset loads.
        """
        node = self.nodes.get(path)
        if self.closed or node is None:
            return False
        listing_only = listing_only or path in self.cache.listing_notifications
        metadata_only = not listing_only and (metadata_only or path in self.cache.metadata_notifications)
        if no_timeout and self.refresh_pending(path):
            return False
        if self.refreshing and not listing_only and (automatic or metadata_only and not force):
            return False
        operation = "scan" if metadata_only else "list"
        job = self.cache.jobs.get((operation, self.cache.key(path)))
        if force and not automatic and not listing_only and job:
            # A manual check joining automatic work is now a manual subscription.
            for request in self.cache.requests(self.owner):
                if request.path == path and request.operation == operation:
                    request.payload.update(scan_manual=True, automatic=False)
        if node.state in ("queued", "running"):
            if priority and job:
                self.service.promote(job.owner)
            if no_timeout and job:
                # Lift the running scan's limit instead of starting another helper.
                self.service.set_timeout(job.owner, math.inf)
                if node.retry_since is None:
                    node.retry_since = time.monotonic()
                self.changed(node)
            if force and (operation, path) not in self.cache.jobs:
                self.cache.cancel(self.owner, operation, path)
            elif self.cache.has_request(self.owner, operation, path) or job is None:
                return True
        node.error = ""
        node.scan_skipped = False
        node.listed = 0
        node.retry_since = time.monotonic() if no_timeout else None
        payload = {"cache": self._cache_options, "metadata_only": metadata_only,
                   "scan_manual": force and not automatic, "automatic": automatic or metadata_only and not force,
                   "listing_only": listing_only}
        if not self.cache.submit(self.owner, self.generation, path, operation, payload,
                                 priority=priority, force=force, timeout=math.inf if no_timeout else None):
            node.state, node.error = "error", "Scan queue full — Retry"
            node.retry_since = None
            self.changed(node)
            return False
        return True

    def _request_details(self, node: FolderNode, *, manual: bool) -> None:
        """Browse step 2 in the background: signature, dates and subfolder details."""
        if self.cache.offline:
            return  # Working offline: the saved results are all there is.
        if self.refreshing and not manual:
            self._refresh_details.add(node.path)
            return
        key = self.cache.key(node.path)
        snapshot = self.cache.snapshots.get(key)
        # A load of a folder without subfolders lists and fingerprints everything a
        # details scan would, and saves the summary. Subfolder dates need step 2.
        loading = ("load", key) in self.cache.jobs and not node.children
        if (snapshot and snapshot.status.get("details") or loading
                or self.cache.has_request(self.owner, "details", key)):
            return
        payload = {"cache": self._cache_options, "scan_manual": manual}
        self.cache.submit(self.owner, self.generation, node.path, "details", payload)

    def _restore_summary(self, node: FolderNode, status: dict[str, Any]) -> None:
        node.scanned_at = metadata_date(status.get("scanned_at"))
        node.saved_modified = metadata_date(status.get("modified"))
        self._observe_modified(node, status.get("modified"), node.scanned_at)
        scanned_at = status.get("scanned_at", time.time())
        node.checked_at = time.monotonic() - max(0, time.time() - scanned_at)
        node.report = StatusReport(node.path, status["status"], status["count"], [],
                                   list(status.get("raw", [])), list(status.get("txy", [])),
                                   datetime.fromtimestamp(scanned_at))
        node.raw_count = status.get("raw_count", len(status.get("raw", [])))
        node.txy_count = status.get("txy_count", len(status.get("txy", [])))
        node.signature = status.get("signature", "")
        node.empty = status.get("empty")
        node.has_dirs = status.get("has_dirs", node.has_dirs)
        node.cached_report = True

    def _on_event(self, request: IORequest, event: dict[str, Any]) -> None:
        if (self.closed or request.owner != self.owner or request.generation != self.generation
                or request.operation not in SCANS):
            return
        node = self.nodes.get(request.path)
        kind = event["kind"]
        if (request.operation == "list" and kind in ("done", "error", "cancelled")
                and request.payload.get("refresh_sequence") == self._refresh_sequence):
            if request.path in self._refresh_paths:
                self._refresh_paths.discard(request.path)
                self._refresh_changed()
        if node is None:
            self._scan_seen.pop(request, None)
            return
        if kind == "queued":
            if request not in self._scan_seen and request.operation != "details":
                self._tree_requests[node.path] = request
            self._scan_seen[request] = set()
        elif kind == "started" and request not in self._scan_seen:
            # Joined another tab's running job: it is now this row's activity.
            if request.operation != "details":
                self._tree_requests[node.path] = request
            self._scan_seen[request] = None
        seen = self._scan_seen.get(request)
        if kind in ("done", "error", "cancelled"):
            self._scan_seen.pop(request, None)
        owns_tree = self._tree_requests.get(node.path) is request
        if kind == "offline":
            # Working offline: a check that would read the folder wasn't run; the row keeps what it shows.
            node.error = ""
            self.changed(node)
            return
        if kind == "cancelled" and (request.payload.get("refresh_cancelled") or request.payload.get("offline")):
            # Refresh discards optional automatic work without presenting a failure; so does Work
            # Online a saved listing or offline answer not delivered yet (its folder is listed anew).
            if owns_tree:
                self._release_row(node)
            node.error = ""
            self.changed(node)
            return
        if request.operation == "details":
            # Browse step 2 runs in the background: it fills in the listing but is
            # not the row's activity, and its completion does not prune children.
            if kind in ("queued", "started", "scan_mode", "heartbeat", "cancelled", "done"):
                if kind == "done":
                    self.changed(node)
                return
            if kind == "error":
                if node.state not in ("queued", "running"):
                    node.state, node.error = "error", event.get("message", "Folder details failed — Retry")
                self.changed(node)
                return
        if kind == "scan_mode":
            node.scan_skipped = event["mode"] == "skipped"
        if kind in ("done", "error", "cancelled"):
            node.retry_since = None
        if kind == "heartbeat":
            node.listed = int(event.get("entries", node.listed))
        elif kind in ("queued", "started"):
            if owns_tree:
                state = "queued" if kind == "queued" else "running"
                if node.state != state:
                    node.state, node.state_since = state, time.time()
        elif kind == "scan_cached":
            if node.report is None:
                self._restore_summary(node, event["status"])
                self._update_ancestors(node)
        elif kind == "subtree_cached":
            node.subtree_saved = event["subtree"]
            self._update_ancestors(node)
        elif kind == "entries":
            if seen is not None:
                seen.update(entry["path"] for entry in event["entries"])
            if not owns_tree and request.operation != "details":
                return  # A newer listing/check owns the folder names in this view.
            if request.payload.get("refresh_sequence") and any(
                    entry.get("saved_read") for entry in event["entries"]):
                self._refresh_details.add(node.path)  # Re-observe dates for the replacement share.
            new: list[FolderNode] = []
            for entry in event["entries"]:
                path = entry["path"]
                child = self.nodes.get(path)
                if child is None:
                    # A names-only listing has no dates; the details scan adds them.
                    child = FolderNode(path, node, len(node.children) + len(new))
                    if "modified" in entry:
                        self._observe_modified(child, entry["modified"], entry.get("modified_observed_at"))
                    cached = self.cache.snapshot(path)
                    if cached:
                        status = cached.status
                        child.report = StatusReport(path, status["status"], status["count"], [],
                                                    list(status["raw"]), list(status["txy"]),
                                                    datetime.fromtimestamp(time.time() - max(0, time.monotonic() - cached.checked_at)))
                        child.signature = status.get("signature", "")
                        child.checked_at = cached.checked_at
                        child.scanned_at = metadata_date(status.get("scanned_at"))
                        child.saved_modified = metadata_date(status.get("modified"))
                        child.empty = status.get("empty")
                        child.has_dirs = status.get("has_dirs")
                        child.raw_count, child.txy_count = len(status["raw"]), len(status["txy"])
                        child.loaded = not cached.entries
                    elif summary := entry.get("scan_status") or self.cache.scan_summaries.get(path):
                        self._restore_summary(child, summary)
                    child.subtree_saved = entry.get("subtree") or None
                    self._derive(child)
                    new.append(child)
                    self.nodes[path] = child
                else:
                    if entry.get("subtree"):
                        child.subtree_saved = entry["subtree"]
                    if "modified" in entry:
                        self._observe_modified(child, entry["modified"], entry.get("modified_observed_at"))
                    summary = entry.get("scan_status") or self.cache.scan_summaries.get(path)
                    if child.report is None and summary:
                        self._restore_summary(child, summary)
                    self._derive(child)
                    self.changed(child)
            if new:
                self.beginInsertRows(self.path_index(node.path), len(node.children), len(node.children) + len(new) - 1)
                node.children.extend(new)
                self.endInsertRows()
                if self.refreshing and request.payload.get("listing_only"):
                    self._refresh_details.add(node.path)  # Dates for the new subfolders.
            self._update_ancestors(node)
        elif kind == "status":
            if request.payload.get("listing_only"):
                # A completed listing can replace this folder's saved result;
                # an unavailable cache or failed listing leaves RAM as it was.
                saved_root = event.get("saved_root")
                if (request.payload.get("refresh_sequence") and isinstance(saved_root, dict)
                        and saved_root.get("saved_read")):
                    self._refresh_details.add(node.path)
                    if saved_root.get("scan_status"):
                        self._restore_summary(node, saved_root["scan_status"])
                    node.subtree_saved = saved_root.get("subtree") or None
                    self._update_ancestors(node)
                node.empty = event.get("empty", node.empty)
                node.has_dirs = event.get("has_dirs", node.has_dirs)
                # A saved listing (working offline) says when it was made; a listing online clears that.
                node.offline_listed_at = event.get("listed_at") if event.get("offline") else None
                node.offline_unlisted = bool(event.get("offline")) and not event.get("listed")
                self.changed(node)
                return
            self._apply_status(node, event)
            if not event.get("metadata_only"):
                self.statusReady.emit(node.path)
        elif kind == "done":
            if node.scan_skipped or event.get("scan_skipped"):
                if owns_tree:
                    self._release_row(node)
                elif node.path not in self._tree_requests:
                    node.state = "idle"
                self.changed(node)
                return
            if owns_tree:
                node.loaded = True
                self._release_row(node)
            # Preserve stable nodes/selection during refresh; remove vanished
            # branches after the complete scan, never on a failed partial scan.
            # A request that joined a running job missed earlier names.
            if owns_tree and seen is not None:
                for row in range(len(node.children) - 1, -1, -1):
                    child = node.children[row]
                    if child.path not in seen:
                        self.beginRemoveRows(self.path_index(node.path), row, row)
                        removed = node.children.pop(row)
                        self._forget(removed)
                        self.endRemoveRows()
            for row, child in enumerate(node.children):
                child.row = row
            self._update_ancestors(node)
            if not request.payload.get("listing_only"):
                self.directoryLoaded.emit(node.path)
            if request.operation == "list" and not request.payload.get("listing_only"):
                self._request_details(node, manual=bool(request.payload.get("scan_manual")))
        elif kind in ("error", "cancelled"):
            node.state = "error" if kind == "error" else "cancelled"
            node.error = event.get("message", "Cancelled — Retry")
        self.changed(node)

    def _apply_status(self, node: FolderNode, event: dict[str, Any]) -> None:
        """A check's status of the folder (a listing's, a scan's or a load's) on its row."""
        node.cached_report = False
        node.offline_listed_at, node.offline_unlisted = None, False
        node.saved_modified = metadata_date(event.get("modified"))
        node.raw_count, node.txy_count = len(event["raw"]), len(event["txy"])
        extras = list(node.report.extra_icons) if node.report else []
        node.checked_at = event.get("checked_at", time.monotonic())
        node.report = StatusReport(node.path, event["status"], event["count"], extras,
                                   list(event["raw"]), list(event["txy"]),
                                   datetime.fromtimestamp(time.time() - max(0, time.monotonic() - node.checked_at)))
        node.scanned_at = metadata_date(event.get("scanned_at"))
        if "modified" in event:
            self._observe_modified(node, event["modified"], node.scanned_at)
        # Unknown ("") after a names-only listing until details or a load supply it.
        node.signature = event.get("signature", "")
        node.empty = event.get("empty")
        node.has_dirs = event.get("has_dirs", node.has_dirs)
        self._update_ancestors(node)

    def adopt_load_status(self, path: str, status: dict[str, Any]) -> bool:
        """A load's listing and fingerprint of a folder without subfolders (its ``scan_summary``)
        on the row, instead of listing the folder again: it is that folder's full status. Whether
        it was used (a folder with subfolders is listed for their names)."""
        node = self.nodes.get(path)
        if self.closed or node is None or status.get("has_dirs") is not False or not status.get("details"):
            return False
        self._apply_status(node, status)
        node.loaded = True  # (No subfolders to list.)
        self.changed(node)
        return True

    def _release_row(self, node: FolderNode) -> None:
        """The row's request ended: the newest of this tab's other active requests
        for the folder (e.g. a check still running after Refresh's listing) takes
        the row, else it is idle."""
        active = self.cache.requests(self.owner)
        # A request FolderCache replaced (e.g. resubmitted after a cache clear)
        # never finishes; it must not take the row back.
        for stale in [r for r in self._scan_seen if r.path == node.path and r not in active]:
            del self._scan_seen[stale]
        previous = next((r for r in reversed(self._scan_seen)
                         if r.path == node.path and r.operation != "details"
                         and not r.cancelled.is_set()), None)
        if previous is None:
            self._tree_requests.pop(node.path, None)
            node.state = "idle"
            return
        self._tree_requests[node.path] = previous
        job = self.cache.jobs.get((previous.operation, node.path))
        # Details (browse step 2) fill in names and dates but are not the row's activity.
        node.state = ("idle" if previous.operation == "details"
                      else "running" if job and job.state == "started" else "queued")

    def _shared_snapshot_changed(self, path: str) -> None:
        """Another tab's listing or check finished, or a load changed the folder's snapshot. A
        snapshot in RAM shows here without I/O, also while this tab refreshes (``apply_snapshot``);
        one a load found outdated, or none (cleared), asks for a check, which Refresh holds back."""
        if path in self.nodes and not any(self.cache.has_request(self.owner, operation, path) for operation in SCANS):
            if self.apply_snapshot(path):
                return
            snapshot = self.cache.snapshot(path)
            self.request_scan(path, force=bool(snapshot and snapshot.checked_at == 0
                                               and not self.cache.scan_history(path)["blocked"]), automatic=True)

    def apply_snapshot(self, path: str) -> bool:
        """Show the folder's snapshot in RAM on its row, as its listing or status check would, with
        no source I/O (``FolderCache.replay_snapshot``). Whether there was one to show."""
        node = self.nodes.get(path)
        if self.closed or node is None:
            return False
        listing_only = path in self.cache.listing_notifications
        metadata_only = not listing_only and path in self.cache.metadata_notifications
        if not self.cache.replay_snapshot(self.owner, self.generation, path,
                                          metadata_only=metadata_only, listing_only=listing_only):
            return False
        node.error = ""
        node.scan_skipped = False
        return True

    def _offline_changed(self, offline: bool) -> None:
        """Work Offline on: listings and checks it cancelled leave their rows as they were (no
        "Cancelled"); a top folder not listed yet shows its saved listing. Off: Refresh follows."""
        if self.closed or not offline:
            return
        for node in self.nodes.values():
            if node.state == "cancelled":
                node.state, node.error = "idle", ""
                self.changed(node)
        if self.root is not None and not self.root.loaded:
            self.request_scan(self.root.path, priority=True)

    def _cache_removed(self, paths: list[str] | None, kinds: list[str]) -> None:
        """Saved results removed from the disk cache stop showing; what this tab checked
        itself stays. Cache badges follow ``diskCacheChanged``."""
        if self.closed:
            return
        nodes = list(self.nodes.values()) if paths is None else [self.nodes[p] for p in paths if p in self.nodes]
        touched: list[FolderNode] = []
        for node in nodes:
            changed = False
            if "summaries" in kinds and node.cached_report:
                logging.debug("Saved status of %s dropped: removed from the disk cache", node.path)
                node.report, node.signature, node.cached_report = None, "", False
                node.raw_count = node.txy_count = 0
                node.scanned_at, node.checked_at = None, 0
                changed = True
            if "subtrees" in kinds and node.subtree_saved is not None:
                node.subtree_saved = None
                changed = True
            if changed:
                touched.append(node)
        with self.one_activity():
            self._rederive(touched)

    def _rederive(self, touched: list[FolderNode]) -> None:
        """``touched`` changed: re-derive each, its parent, and further ancestors while that changes what they
        show (as ``_update_ancestors`` for one), deepest first, so each folder is derived once however many of
        its subfolders changed (GT-5: once per child was O(n²), 17.5 s at 8,000 subfolders)."""
        depths: dict[int, int] = {}

        def depth(node: FolderNode) -> int:
            if id(node) not in depths:
                depths[id(node)] = 0 if node.parent is None else depth(node.parent) + 1
            return depths[id(node)]
        own = {id(node) for node in touched}
        queued = set(own)
        heap = [(-depth(node), index, node) for index, node in enumerate(touched)]
        heapq.heapify(heap)
        count = len(heap)
        while heap:
            _, _, node = heapq.heappop(heap)
            derived = self._derive(node)
            if derived or id(node) in own:
                self.changed(node)
            parent = node.parent
            if parent is not None and id(parent) not in queued and (derived or id(node) in own):
                queued.add(id(parent))
                heapq.heappush(heap, (-depth(parent), count, parent))
                count += 1

    @contextlib.contextmanager
    def one_activity(self) -> Iterator[None]:
        """``activityChanged`` once at the end for all the rows changed inside, not once a row: each rebuilds the
        tab's summary (GT-5, GT-12)."""
        self._holding_activity += 1
        try:
            yield
        finally:
            self._holding_activity -= 1
            if not self._holding_activity and self._activity_held:
                self._activity_held = False
                self.activityChanged.emit()

    def _saved_refreshed(self, path: str) -> None:
        """A toolbar relisting will supply this path's saved status anew."""
        node = self.nodes.get(path)
        if self.closed or node is None:
            return
        node.report = None
        node.signature = ""
        node.cached_report = False
        node.scanned_at = node.saved_modified = node.modified = node.modified_observed_at = None
        node.checked_at = 0
        node.raw_count = node.txy_count = 0
        node.empty = node.has_dirs = None
        node.subtree = ""
        node.subtree_older = node.subtree_live = False
        node.subtree_info = node.subtree_saved = None
        self.changed(node)

    def _shared_subtree_changed(self, path: str) -> None:
        """Another tab saved a derived status; it shows here unless derived here now."""
        node = self.nodes.get(path)
        if not self.closed and node is not None and not node.subtree_live:
            self._update_ancestors(node)

    def _result_counts_changed(self, paths: list[str] | None) -> None:
        """Folders' saved analysis results changed (or reuse was turned on or off): their badges."""
        if self.closed:
            return
        for node in (list(self.nodes.values()) if paths is None else
                     [self.nodes[path] for path in paths if path in self.nodes]):
            self.changed(node)

    def _shared_dataset_changed(self, path: str) -> None:
        node = self.nodes.get(path)
        if node:
            # A load completes a names-only listing's signature (FolderCache adopts it).
            snapshot = self.cache.snapshots.get(self.cache.key(path))
            if not node.signature and snapshot and snapshot.status.get("signature"):
                node.signature = snapshot.status["signature"]
            # A load's listing (e.g. the check of a cache-first selection) shows
            # whether an unlisted folder now has subfolders.
            summary = self.cache.scan_summaries.get(path)
            if not node.loaded and summary and "has_dirs" in summary:
                node.has_dirs = summary["has_dirs"]
            self.changed(node)

    def _forget(self, node: FolderNode) -> None:
        self.nodes.pop(node.path, None)
        self._tree_requests.pop(node.path, None)
        for child in node.children:
            self._forget(child)

    def _visible_rows(self) -> Iterator[tuple[QModelIndex, str]]:
        # Only visit branches expanded in this view; hasChildren() never probes.
        if self.root is None:
            return
        yield self.path_index(self.root.path), self.root.path
        pending = [iter(self.root.children)]
        while pending:
            node = next(pending[-1], None)
            if node is None:
                pending.pop()
                continue
            index = self.path_index(node.path)
            yield index, node.path
            if self.view is not None and self.view.isExpanded(index):
                pending.append(iter(node.children))

    def get_visible_rows(self) -> list[tuple[QModelIndex, str]]:
        return list(self._visible_rows())

    def viewport_paths(self) -> list[str]:
        if self.view is None:
            return []
        viewport = self.view.viewport()
        if viewport is None:
            return []
        index = self.view.indexAt(QPoint(3, 1))
        paths: list[str] = []
        for _ in range(512):
            if not index.isValid() or self.view.visualRect(index).top() >= viewport.height():
                break
            paths.append(self.filePath(index))
            index = self.view.indexBelow(index)
        return paths

    def rescan(self, user_requested_scan: bool = False) -> None:
        if self.root:
            self.cache.refresh_folder_icons([self.root.path, *self.viewport_paths()])
            self.request_scan(self.root.path, priority=True, force=True)
        self._refresh_sequence += 1
        sequence, generation = self._refresh_sequence, self.generation
        rows = iter(self.viewport_paths())

        def batch() -> None:
            if self.closed or sequence != self._refresh_sequence or generation != self.generation:
                return
            for _ in range(128):
                row = next(rows, None)
                if row is None:
                    return
                self.request_scan(row, force=True)
            QTimer.singleShot(0, batch)

        QTimer.singleShot(0, batch)

    @property
    def refreshing(self) -> bool:
        return self._refresh_submitting or bool(self._refresh_paths)

    def refresh_pending(self, path: str) -> bool:
        return path in self._refresh_paths

    def _reset_refresh(self) -> None:
        self._refresh_sequence += 1
        self._refresh_paths.clear()
        self._refresh_details.clear()
        self._refresh_submitting = False
        self.refreshStateChanged.emit()

    def _refresh_changed(self) -> None:
        if not self.refreshing and self._refresh_details:
            # After the finishing listing's own event (it may still prune children).
            QTimer.singleShot(0, self._request_refresh_details)
        self.refreshStateChanged.emit()

    def _request_refresh_details(self) -> None:
        """Details deferred by Refresh re-observe dates after saved results change."""
        if self.closed or self.refreshing:
            return
        paths, self._refresh_details = self._refresh_details, set()
        for path in paths:
            node = self.nodes.get(path)
            if node is not None and node.state != "error":
                self._request_details(node, manual=False)

    def refresh(self) -> None:
        """Relist shown branches; re-observe dates in the background when saved results change."""
        if self.closed or self.root is None:
            return
        root_path = self.root.path
        visible = self.viewport_paths()
        self.cache.refresh_folder_icons([root_path, *visible])
        paths = {root_path: None}
        for path in visible:
            node = self.nodes.get(path)
            while node is not None and node is not self.root:
                if self.view is not None and self.view.isExpanded(self.path_index(node.path)):
                    paths[node.path] = None
                node = node.parent
        self._refresh_sequence += 1
        sequence, generation = self._refresh_sequence, self.generation
        self._refresh_submitting = True
        for request in self.cache.cancel_automatic_scans(self.owner):
            if request.operation == "details":
                self._refresh_details.add(request.path)
                if node := self.nodes.get(request.path):
                    self._release_row(node)  # Prune a replaced request that cannot finish.
        self._refresh_paths = set(paths)
        self.refreshStateChanged.emit()
        rows = list(paths)
        position = 0

        def batch() -> None:
            nonlocal position
            if self.closed or self.service.closed or sequence != self._refresh_sequence or generation != self.generation:
                return
            for _ in range(16):
                if position >= len(rows):
                    self._refresh_submitting = False
                    self._refresh_changed()
                    return
                if len(self.service.pending) >= 16:
                    QTimer.singleShot(50, batch)
                    return
                path = rows[position]
                position += 1
                if path not in self.nodes or not self.request_scan(
                        path, priority=path == root_path, force=True, listing_only=True):
                    self._refresh_paths.discard(path)
                else:
                    for request in self.cache.requests(self.owner):
                        if request.path == path and request.operation == "list":
                            request.payload["refresh_sequence"] = sequence
            QTimer.singleShot(0, batch)

        batch()

    def stop_all_scans(self) -> None:
        self._reset_refresh()
        for operation in SCANS:
            self.cache.cancel(self.owner, operation)

    def close_cleanup(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._reset_refresh()
        self._scan_seen.clear()
        self._tree_requests.clear()
        self.generation += 1
        self.cache.cancel(self.owner)
        self.cache.resultReady.disconnect(self._on_event)
        self.cache.snapshotChanged.disconnect(self._shared_snapshot_changed)
        self.cache.datasetChanged.disconnect(self._shared_dataset_changed)
        self.cache.diskCacheChanged.disconnect(self._shared_dataset_changed)
        self.cache.folderIconChanged.disconnect(self._folder_icon_changed)
        self.cache.subtreeChanged.disconnect(self._shared_subtree_changed)
        self.cache.savedRefreshed.disconnect(self._saved_refreshed)
        self.cache.cacheRemoved.disconnect(self._cache_removed)
        self.cache.dataRootsChanged.disconnect(self._data_root_changed)
        self.cache.resultCountsChanged.disconnect(self._result_counts_changed)
        self.cache.rootDuplicatesChanged.disconnect(self._root_duplicates_changed)
        self.cache.offlineChanged.disconnect(self._offline_changed)

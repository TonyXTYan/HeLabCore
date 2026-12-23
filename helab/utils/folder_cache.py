"""Session memory reuse above isolated I/O; no filesystem or disk-cache reads."""
from __future__ import annotations

from collections import Counter, OrderedDict
import base64
from dataclasses import dataclass, field
import logging
import math
import os
import time
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence
from uuid import uuid4
import weakref

import numpy as np
import numpy.typing as npt
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon, QPixmap

from helab.analysis.constant_layers import clean_layer, folder_layer
from helab.utils.ram_buffers import Buffers, dataset_buffers
from helab.utils import app_log, file_kinds, gui_delivery, large_folder, store_v4, txy_sources
from helab.utils.ram_limits import DEFAULT_LIMITS, RamLimits
from helab.utils.cache_store import APPROVAL_SHARE, KINDS, store_root
from helab.utils.store_v4 import DIRNAME as STORE_V4_DIRNAME
from helab.utils.constants import (
    DEFAULT_CHECK_LEVEL, DEFAULT_DISK_BUDGET, DEFAULT_LIVE_AUTOSAVE, DEFAULT_LIVE_INTERVAL, DEFAULT_RAM_STEPS,
    DISK_CACHE_ENABLED, cache_dir, cache_dir_enabled, cache_dir_refused, ram_step_bytes,
)
from helab.utils.folder_info import CLEAR_OFFLINE
from helab.utils.io_service import IORequest, IOService
from helab.utils.load_clock import LoadClock
from helab.utils.order_clock import stamp, wall_stamp
from helab.utils.time_format import clock as clock_text
from helab.utils.scan_history import ScanHistory, empty_history, parse_history, apply_outcome

if TYPE_CHECKING:
    from helab.convert.profile import DetectorProfile


# Folder checks that list a folder: browse step 1 (names only), browse step 2
# (``details``, the full scan in the background) and a basic scan.
SCANS = ("list", "details", "scan")
# A load's or cached read's answers that end it for its subscribers, its helper stopping there (``io_ops.loading``,
# ``live``, ``save_held``): its job leaves the job list with them (``FolderCache._answered``), as with a ``loaded``.
ANSWERS = ("shots_missing", "too_large")
# The saved fields a listing entry carries for each kind of disk cache record.
ENTRY_KEYS = {"datasets": ("disk_cached", "cache_info"), "summaries": ("scan_status",),
              "histories": ("scan_history",), "subtrees": ("subtree",), "results": ("results",)}
# The current tab's work that runs in the foreground I/O lane.
# (``root_create``: the user's Enable disk cache here…, one small write, runs like a listing.)
FOREGROUND_OPERATIONS = ("list", "resolve", "load", "root_create", "root_reassign", "root_remove", "marker_save")
# The user's marker writes: in the foreground whoever asked (a tab, Settings or a window).
MARKER_OPERATIONS = ("root_create", "root_reassign", "root_remove", "marker_save")


@dataclass
class HeldWrite:
    """A write naming its store, held while an identity probe is out (``FolderCache.store_answer``):
    submitted once the folder has answered, ended as not saved if it couldn't, dropped by
    ``FolderCache.cancel`` of its owner and by shutdown."""
    owner: str
    path: str
    operation: str
    payload: dict[str, Any]
    blob: bytes | None = None

    def request(self) -> IORequest:
        """Its stand-in request, to end it with an event as a helper would."""
        return IORequest(self.owner, 0, self.path, self.operation, self.payload, 0.0)


@dataclass
class FolderSnapshot:
    entries: tuple[dict[str, Any], ...]
    status: dict[str, Any]
    checked_at: float
    listed_at: float = 0.0


@dataclass(eq=False)
class Dataset:
    path: str
    signature: str
    data: dict[int, npt.NDArray[np.float64]]
    metadata: dict[str, Any]
    epoch: int


@dataclass
class CacheStatus:
    info: dict[str, Any] = field(default_factory=dict)
    error: str = ""


def job_key(operation: str, path: str, live: bool = False, choice: str | None = None) -> tuple[str, str]:
    """Where ``FolderCache.jobs`` files a job: one derivation, for filing and forgetting it."""
    return ("live" if live else operation if choice is None else f"{operation}:{choice}"), path


@dataclass
class SharedJob:
    owner: str
    path: str
    operation: str
    epoch: int
    payload: dict[str, Any]
    subscribers: dict[tuple[str, int], IORequest] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)
    status: dict[str, Any] | None = None
    data: dict[int, npt.NDArray[np.float64]] = field(default_factory=dict)
    state: str = "queued"
    progress: dict[str, Any] | None = None
    load_status: dict[str, Any] | None = None
    attempt: int = 1
    fingerprints: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    # Shot times (raw files' mtimes, ns) sent with the shots so far (``raw_mtime``).
    raw_times: dict[int, int] = field(default_factory=dict)
    problematic: set[int] = field(default_factory=set)
    base: Dataset | None = None
    scan_mode: str = "scan"
    history_saved: bool = False
    cache_warning: str = ""
    # The helper found no disk cache for this folder by design (no data root, unsupported mount).
    cache_off: bool = False
    # The scan helper's save guard, handed to the follow-up history write.
    save_guard: dict[str, Any] | None = None
    completed_scan: FolderSnapshot | None = None
    created: float = field(default_factory=stamp)
    paused: bool = False
    # Shared, so a tab joining a running load shows its real elapsed time.
    clock: LoadClock = field(default_factory=LoadClock)
    # The TXY file a load is reading now ("" between files), for the I/O tooltip.
    current_file: str = ""
    # A Live check (``io_ops.live.live_check``): keyed apart from ordinary loads of the folder, so
    # neither joins the other (their results differ).
    live: bool = False
    # A Live save's summary older than the folder's snapshot (a newer listing ran meanwhile): not
    # adopted, and its data is kept without the signature check, not counted as checked.
    behind_listing: bool = False
    # A load of a plot's own TXY choice (``FolderCache.payload_key_choice``): keyed apart from the tab's.
    choice: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return job_key(self.operation, self.path, self.live, self.choice)

    def saves(self) -> bool:
        """Whether a subscriber asked for a save (``FolderCache.save``), whatever the job's own payload."""
        return bool(self.payload.get("save")) or any(r.payload.get("save") for r in self.subscribers.values())


# Set from the saved setting at startup (``set_disk_budget``); sent with every request, with
# when it was set: the store keeps the latest, so a load that started before the user lowered
# the budget saves within the new one (``CacheStore._active_budget``).
_disk_budget = DEFAULT_DISK_BUDGET
_disk_budget_set_at = 0.0


def set_disk_budget(budget: int) -> None:
    global _disk_budget, _disk_budget_set_at
    # (Later than any budget the app sent before, a change that failed too: ``restore_budget``.)
    _disk_budget, _disk_budget_set_at = int(budget), wall_stamp()


# Caching v2's global cache policy (store-v4, Q45.1): read from its setting on first use, set by Settings ›
# Cache; sent with every store-v4 request ("policy"), a folder's own choice winning in the store.
_cache_policy: str | None = None


def cache_policy() -> str:
    global _cache_policy
    if _cache_policy is None:
        from helab.utils.settings_defaults import CACHE_POLICY_SETTING, read_setting
        from helab.utils.settings_store import app_settings
        _cache_policy = str(read_setting(app_settings(), CACHE_POLICY_SETTING, typed=True) or "")
    return _cache_policy if _cache_policy in store_v4.POLICIES else store_v4.DEFAULT_POLICY


def set_cache_policy(policy: str) -> None:
    global _cache_policy
    _cache_policy = policy


# Work Offline (cache-only browsing, ``FolderCache.set_offline``): sent with every request's cache
# options, so helpers key a folder on an unmounted share or volume through its mount hint.
_offline = False


# The owner of a folder's raw fill (caching v2), with its path: one per folder (``schedule_raw_fill``).
RAW_FILL_OWNER = "raw_fill:"


def store_options() -> dict[str, Any]:
    """What a helper needs to open the disk cache, and its budget in bytes; {} when the
    cache is off for this session. The GUI process never opens the store."""
    if not (DISK_CACHE_ENABLED and cache_dir_enabled()):
        return {}
    root = store_root(cache_dir())
    return {"directory": root, "budget": _disk_budget, "budget_set_at": _disk_budget_set_at,
            **({"offline": True} if _offline else {}),
            **({"policy": cache_policy()} if os.path.basename(root) == STORE_V4_DIRNAME else {})}


class FolderCache(QObject):
    MAX_SELF_REPORTED = 1024  # (``_self_reported``: requests that never ended are dropped oldest first.)
    resultReady = pyqtSignal(object, object)
    snapshotChanged = pyqtSignal(str)
    datasetChanged = pyqtSignal(str)
    diskCacheChanged = pyqtSignal(str)
    scanHistoryChanged = pyqtSignal(str)
    folderIconChanged = pyqtSignal(str)
    # A folder's flags (S10: Don't cache, Don't auto-load) changed.
    folderPrefsChanged = pyqtSignal(str)
    # A folder set to keep no raw pulses still has some (S4~1): (the tab's owner, path, bytes, only copies).
    rawRemovalOffered = pyqtSignal(str, str, int, int)
    # A flag couldn't be saved (path, why, the owner that set it); memory shows the saved state again.
    folderPrefsFailed = pyqtSignal(str, str, str)
    # Constants the analyses use changed: a folder's own (its path; its subfolders inherit them),
    # or the lab's ("").
    constantsChanged = pyqtSignal(str)
    # (path, message, owner): a folder's constants couldn't be saved; the saved ones show again.
    folderConstantsFailed = pyqtSignal(str, str, str)
    subtreeChanged = pyqtSignal(str)
    savedRefreshed = pyqtSignal(str)
    mountWarningChanged = pyqtSignal(str)
    # A removal from the disk cache: paths (None: every path) and the kinds removed.
    cacheRemoved = pyqtSignal(object, object)
    # Pending saves (waiting for Make room / Save update) were added or answered.
    pendingSavesChanged = pyqtSignal()
    # A saved analysis result that waited for the user (R2) was saved (True) or not (False): its
    # pending_id, and saved, its row's result_id ("" if not); not saved, why (``PENDING_*``).
    resultPendingAnswered = pyqtSignal(str, bool, str, str)
    # Make room evicted saved results: their result_ids (a newer copy of one of those keys has another).
    resultsEvicted = pyqtSignal(object)
    # Folders' saved analysis results (the row badge) changed: their keys, or None (every folder, or
    # reuse turned on or off).
    resultCountsChanged = pyqtSignal(object)
    # A cache_admin job's result: action, event (inventory, admin_result, swept, error).
    cacheAdminResult = pyqtSignal(str, object)
    # A cache_admin job ended: its owner, action, and "" or why it failed.
    cacheAdminDone = pyqtSignal(str, str, str)
    # A Clear looked in the folders first and may take the only copy of some runs: its owner and the
    # ``clear_question`` event. Nothing was removed; whoever asks the user answers with ``answer_clear``.
    clearAsked = pyqtSignal(str, object)
    # What became of the runs one ``repoint`` was asked to move (its owner, the ``repointed`` event).
    repointed = pyqtSignal(str, object)
    # Folder info's read (``folder_info``): its owner and the ``folder_info`` event; a read that fails ends with
    # ``cacheAdminDone`` naming why, and no event here.
    folderInfoRead = pyqtSignal(str, object)
    # Automatic loads of folders without cached data paused (True) or resumed (False).
    autoLoadPauseChanged = pyqtSignal(bool)
    # Usage crossed 80% of the budget (or rose another 10% after Ignore): ask the user once.
    diskNearlyFull = pyqtSignal()
    # The folders whose cached data doesn't match them (``mismatched``), their answers, or the
    # hold of loads and scans changed.
    mismatchesChanged = pyqtSignal()
    # A folder was found mismatched (again): the list window shows it.
    mismatchFound = pyqtSignal(str)
    # The session's count of mismatched folders reached 2, 4, 8…: loads and scans are held.
    mismatchWarning = pyqtSignal(int)
    # Data-root verification checked the local volume hints (``verified_volumes``): a cached
    # read that waited for its volume can run now.
    volumesVerified = pyqtSignal()
    # A folder became (or stopped being) a data root, or was found to have none (RAM only).
    dataRootsChanged = pyqtSignal(str)
    # The locations waiting for Same folder or Copy changed; one was found (the window opens).
    rootDuplicatesChanged = pyqtSignal()
    rootDuplicateFound = pyqtSignal(str)
    # A Same folder or Copy answer took effect: these folders are listed again by tabs showing them.
    rootDecided = pyqtSignal(list)
    # A finished load's disk cache save ended: the folder, and "saved", "pending" (waiting for the
    # user's answer), "superseded" (a later save covers it) or "failed".
    saveEnded = pyqtSignal(str, str)
    # A folder's files dated ahead of this computer's clock (path, seconds): once per share or volume
    # (the helper's ``location``) per session (``clock_skew_seen``).
    clockSkew = pyqtSignal(str, float)
    # A raw file of this folder was overwritten in place since store-v4 cached it (Q22.5, Q28.6).
    rawOverwritten = pyqtSignal(str)
    # What store-v4 last said about store-v3 beside it (``legacy``): its question, Settings › Cache's row.
    legacyChanged = pyqtSignal()
    keptStoresChanged = pyqtSignal()  # (``kept_stores``)
    # The saves the quit window waits for changed (``quit_saves``).
    quitSavesChanged = pyqtSignal()
    # Work Offline turned on (True) or off (False): ``set_offline``.
    offlineChanged = pyqtSignal(bool)
    # The presets (``presets``) or what is known about them (``presets_note``) changed.
    presetsChanged = pyqtSignal()
    MAX_FOLDER_ICONS = 4096
    # Seconds before a sweep the queue rejected is tried again.
    SWEEP_RETRY = 5.0
    # Data-root marker checks (``roots_verify``) start at most this often. A backstop only: they are
    # asked for by listings that report a mount table not yet asked about (``_verify_roots``).
    VERIFY_MIN_SECONDS = 5.0
    MAX_SUBTREES = 4096
    SUBTREE_SAVE_DELAY_MS = 500
    FRESH_SECONDS: float = 10.0
    MAX_SNAPSHOTS: int = 256
    MAX_ENTRIES: int = 100_000
    # Saved analysis results' requests remembered for stale answers (each a few bytes).
    MAX_RESULT_OPS = 1024
    # Folders remembered as mismatched (``mismatched``): small entries, ~2-4 MB at most.
    MAX_MISMATCHED: int = 8192
    # From this many mismatched folders, the user may skip them for the session.
    SKIP_MISMATCHED_FROM = 8
    # After Ignore, the 80% dialog comes back when usage rises by this share of the budget.
    IGNORE_STEP = 0.1

    def __init__(self, service: IOService) -> None:
        super().__init__(service)
        # Helpers queued before a cache move open the cache where it is when they start.
        service.cache_options = store_options
        # The app's cache mover (S9, ``helab.views.CacheMover.cache_mover``): kept here so a move
        # outlives the Settings dialog that started it.
        self.cache_mover: QObject | None = None
        # The app's folder copies (``helab.views.folder_copies.folder_copies``), kept here likewise.
        self.folder_copies: QObject | None = None
        # Settings → General's check of cached data, sent with every load (``io_ops.loading.load``).
        self.check_level = DEFAULT_CHECK_LEVEL
        # Live: seconds from the end of one check to the next (Settings → General), and how many
        # new shots wait in RAM before the folder is saved (Settings → Cache).
        self.live_interval = DEFAULT_LIVE_INTERVAL
        self.live_autosave_shots = DEFAULT_LIVE_AUTOSAVE
        # Owners that report their tasks' ends to the Activity history themselves (a tab's GUI conversions,
        # ``ExplorerConverter``: the conversion is the entry, AW-15), and the helpers' requests (producer owners)
        # working for one: IOService doesn't report those (``reports_end_itself``). Bounded, oldest dropped.
        self.self_reporting: set[str] = set()
        self._self_reported: OrderedDict[str, None] = OrderedDict()
        # Saves (loads with ``save`` in their payload) waiting for the folder's running save to
        # end, so saves of one folder never overlap: folder → (owner, payload).
        self._deferred_saves: dict[str, tuple[str, dict[str, Any]]] = {}
        self._deferred_since: dict[str, float] = {}  # (Beside ``_deferred_saves``: set and popped with it.)
        # Quitting waits for saves (``cancel_for_quit``): no other folder work starts meanwhile.
        self.quitting = False
        # Converted TXY's last uses loads didn't write (``txy_unmarked``): (root, folder) → when,
        # written as HeLab quits (``flush_txy_marks``, Q30.3); the flush's owner while it runs, and its start.
        self.txy_unmarked: dict[tuple[str, str], float] = {}
        self._mark_flush = ""
        self._mark_flush_started = 0.0
        # And in the background about every MARK_FLUSH_INTERVAL while any are owed (``_marks_due``, A30.4):
        # that helper's owner and the marks it took (owed until written); none once quitting has taken over.
        self._mark_background = ""
        self._mark_sent: dict[tuple[str, str], float] = {}
        self._marks_quit = False
        # Each folder's flags, as the store or this session last said: {"no_cache", "no_auto_load", "set_at"}.
        self.prefs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # What the store last confirmed for each folder (listings, saves): shown again if a choice fails.
        self._confirmed_prefs: dict[str, dict[str, Any]] = {}
        # Each folder's converter flags as the store last said ({"write_beside", "set_at"}; TXY
        # converter stage 4): only folders asked about (``read_convert_prefs``) or set this session.
        self.convert_prefs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Each folder's stage 2 choices as the store last said (store-v4: ``folder_choices``, Q45.1, Q45.2):
        # {"policy", "source", "tag", …}; the source and tag override the tab's for that folder.
        self.folder_choices: dict[str, dict[str, Any]] = {}
        # Live auto-convert (TXY converter stage 4): the folders whose Live converts new raw shots
        # this session (Q9.6: reset each session, except the folders set to start at launch), and
        # each folder's last conversion's lists (``convert_summary``), sent back with the next one
        # (``convert``).
        self.auto_convert: set[str] = set()
        self.convert_lists: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Why each of a folder's unconvertible raw files can't be converted (``shot_unconvertible``,
        # sent once: later conversions skip the file), kept while it stays unconvertible.
        self.convert_reasons: OrderedDict[str, dict[str, str]] = OrderedDict()
        # Those among them that couldn't be read (``read_failed``), and when (wall time): skipped while unchanged
        # by the conversions that began after, tried again by those that began before (``convert``'s
        # ``retry_unreadable_since``: a new Live session, Convert this folder…).
        self.convert_unreadable: OrderedDict[str, dict[str, float]] = OrderedDict()
        # Flag saves in flight: job owner → (path, the choice's set_at, who set it).
        self._pref_writes: dict[str, tuple[str, float, str]] = {}
        # Folder choices being saved (``set_folder_choice``): job owner → folder (a root's change keeps those).
        self._choice_writes: dict[str, str] = {}
        # And the tab that set each (S4~1: its offer to remove raw pulses goes to that tab): job → owner.
        self._choice_owners: dict[str, str] = {}
        # Constants (F0b): the lab's (Settings → Lab parameters, set by the main window), and each
        # folder's own, as the store or this session last said: {"values": {key: float}, "set_at"}.
        # Folders with no disk cache keep theirs for the session only (``constants_session_only``).
        self.lab_constants: dict[str, float] = {}
        self.folder_constant_records: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._confirmed_constants: dict[str, dict[str, Any]] = {}
        self._constant_writes: dict[str, tuple[str, float, str]] = {}
        # Folders a helper found no disk cache for when saving their constants: session only, why.
        self.constants_unsaved: dict[str, str] = {}
        # Folders whose values this session holds in RAM only (no disk cache when they were set):
        # sent to a helper once the folder has one (a root found or decided, volumes verified).
        self._session_constants: set[str] = set()
        # Those whose automatic save (``_constants_roots_moved``) failed: why; tried again at the
        # next root change, and still RAM only meanwhile.
        self._constants_save_failed: dict[str, str] = {}
        # Presets (helab/views/plots/presets.py), as the store or this session last said, deleted
        # ones too: (kind, scope, name) → {"record": JSON text or None, "set_at"}; the newest
        # ``set_at`` wins. Read and written by helpers (``read_presets``, ``set_presets``).
        self.presets: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.presets_read = False  # The current store sent its rows: its names are known.
        self.presets_error = ""  # Why the store's presets couldn't be read last ("" if they were).
        # Rows not in the store yet: why ("" while a helper writes them); tried again by the next read.
        self.presets_unsaved: dict[tuple[str, str, str], str] = {}
        # Preset jobs in flight: owner → the changes it writes, by their ``set_at`` (none: a read).
        self._preset_jobs: dict[str, dict[tuple[str, str, str], float]] = {}
        self._presets_again = False  # Read again once the read in flight ends.
        # Changes made before the current store's names were known: checked against them, then written.
        self._presets_unknown: set[tuple[str, str, str]] = set()
        # Those the store turned out to hold already: kept as saved, the user told (``PRESET_FOUND``).
        self.presets_conflicts: dict[tuple[str, str, str], str] = {}
        # The disk cache store whose answers count (``store_answer``): its ``store_id`` ("": none has
        # answered yet). While an identity probe is out (its owner), no answer counts and writes
        # wait (``_probe_held``); stores other than the one in use named meanwhile are probed again after.
        self._store = ""
        self._probe_owner = ""
        self._probe_seen: set[str] = set()
        self._probe_held: list[HeldWrite] = []
        # Why the cache folder's store is unknown ("" once a probe has answered): the last probe
        # failed. What waited is then stale, owed preset changes are said not saved, and nothing
        # reads again by itself; the next answer naming a store, or a deliberate read, asks again.
        self._store_unknown = ""
        self._closing = False  # Shutting down: a probe ending now launches nothing.
        # Answers waiting for the probe (and their jobs' later events, in order), replayed once the
        # folder has answered; ``_replaying`` while they are.
        self._probe_waiting: list[tuple[IORequest, dict[str, Any]]] = []
        self._probe_waiting_owners: set[str] = set()
        self._replaying = False
        self._presets_stale: set[str] = set()  # Jobs a replaced store answered: their changes go to the current one.
        # Failures noted while other preset jobs run, said once none is (``_presets_settle``): why
        # each change couldn't be written, and why the store's names couldn't be read.
        self._presets_failed: dict[tuple[str, str, str], str] = {}
        self._presets_unread = ""
        self.service = service
        self.snapshots: OrderedDict[str, FolderSnapshot] = OrderedDict()
        # (path, signature + its TXY choice's suffix, epoch): the tab's choice's key is the signature, so
        # every lookup by a folder's signature finds the tab's dataset; another choice's (a plot's,
        # Q6.6, Q18.2) is never taken for it (``dataset_key``).
        self.datasets: OrderedDict[tuple[str, str, int], Dataset] = OrderedDict()
        self.pins: dict[str, Dataset] = {}
        # TXY sources (Q6.6): the profile HeLab's TXY must be made with (None until read from the
        # settings, ``convert_profile``), and each folder's HeLab folders as its last Live check
        # found them (sent back as ``helab_since``).
        self._convert_profile: DetectorProfile | None = None
        self._tab_source: str | None = None  # The ``txy_source`` setting, read when first needed.
        # User profiles by tag (Q53.2: a list may name one), read from the profile folder when first needed.
        # Memory only (TP-2): read on a request's path (``with_txy``, once) or handed over by Settings' Save
        # (``set_user_profiles``), never while rendering.
        self._user_profiles: dict[str, dict[str, Any]] = {}
        self._user_profile_objects: dict[str, DetectorProfile] = {}  # (The same, as profiles.)
        self._user_profiles_read = False
        # Folders whose Auto-convert converts with their one-entry TXY list's profile, taken from Live's offer
        # (Q~2.2; this session only).
        self.convert_with: dict[str, DetectorProfile] = {}
        self._live_helab: dict[str, dict[str, Any]] = {}
        # The RAM budget for datasets no tab shows (Settings → Cache; ``set_ram_budget``).
        self.max_data_bytes = DEFAULT_RAM_STEPS * ram_step_bytes()
        # What else counts against it: the open plots' data (``helab.analysis.budget.RamBudget``),
        # each with ``ram_buffers()``. Arrays they share with a dataset held here count once.
        self.ram_users: weakref.WeakSet[Any] = weakref.WeakSet()
        self.total_ram = large_folder.total_ram()
        # Every RAM limit (Settings → Cache › RAM limits; ``set_ram_limits``): the plots' shares of the budget,
        # the large-folder thresholds and the analysis stop.
        self.ram_limits: RamLimits = DEFAULT_LIMITS
        # The disk cache's live bytes, as the newest helper measurement reported them.
        self.disk_usage: int | None = None
        # Which store and write count it was measured at (``CacheStore.Usage``).
        self._usage_seq: tuple[str, int] | None = None
        self.auto_load_paused = False
        # The 80% dialog was shown for this crossing; after Ignore, the usage it waits for.
        self._full_warned = False
        self._full_ignored_until: float | None = None
        self.jobs: dict[tuple[str, str], SharedJob] = {}
        self._producers: dict[str, SharedJob] = {}
        self._deliveries: list[IORequest] = []
        self._epochs: dict[str, int] = {}
        self._defaults: OrderedDict[tuple[str, ...], str] = OrderedDict()
        self._disk_cached_paths: OrderedDict[str, None] = OrderedDict()
        # Datasets from before an explicit disk-cache clear are never reused.
        self._base_floor: dict[str, int] = {}
        # Load helpers still updating the disk cache after delivering data.
        self._finishing: dict[str, str] = {}
        self._disk_cache_writers: set[str] = set()
        self._finishing_epochs: dict[str, int] = {}
        # When each finishing load started: a removal since then voids its cache events.
        self._finishing_created: dict[str, float] = {}
        # Whether a finishing write is Live's new shots (its load had ``save_memory``), for the quit window.
        self._finishing_live: dict[str, bool] = {}
        # A folder check run beside its cached read (``cache_base``) that finished first: its
        # events wait (by producer owner) until that read's dataset is in memory to complete it.
        self._awaiting_cached: dict[str, list[dict[str, Any]]] = {}
        # Folders that no longer have shots cached or loaded from them (a load's ``shots_missing``,
        # a scan's ``cache_mismatch``): their data in RAM was dropped and their cached data isn't
        # shown, until a load completes. Session-only; each entry is what was found
        # (``missing``, ``missing_count``, ``known_count``, ``listed_count``), when
        # (``found_at``), by what (``source``: load or scan), and the user's ``answer``
        # ("", "load" or "dont_load").
        self.mismatched: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Folders found mismatched this session (each counted when it joins ``mismatched``):
        # at 2, 4, 8… loads and scans are held (``IOService.mismatch_hold``) until the user answers.
        self.mismatch_count = 0
        # The user chose to skip mismatched folders for the session: no more holds or windows.
        self.skip_mismatched = False
        # Folders whose next load reads them as they are now, although shots are missing
        # (Load as it is now): sent as ``allow_missing`` and never with a RAM base.
        self.allow_missing: set[str] = set()
        self._awaiting_producers: dict[str, IORequest] = {}
        self._cache_states: OrderedDict[str, CacheStatus] = OrderedDict()
        # When each folder's disk cache was last cleared; older scans saw stale entries.
        self._cleared_at: OrderedDict[str, float] = OrderedDict()
        self.scan_summaries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.metadata_notifications: set[str] = set()
        self.listing_notifications: set[str] = set()
        self.scan_histories: OrderedDict[str, ScanHistory] = OrderedDict()
        self.scan_history_errors: dict[str, str] = {}
        # A listing or scan that couldn't read the disk cache: its saved flags are unknown.
        self.cache_read_errors: OrderedDict[str, str] = OrderedDict()
        # One unsupported-network notice per mount for this session.
        self.mount_warnings: dict[str, tuple[str, str]] = {}
        # Data roots seen this session (folder → uuid, label): their folders and subfolders use
        # the disk cache. Folders a helper found without one (RAM only), with the reason.
        self.data_roots: dict[str, tuple[str, str]] = {}
        self.unrooted: OrderedDict[str, str] = OrderedDict()
        # Locations whose .helab-root is also at another location, awaiting Same folder or Copy
        # (D4), by location key; each with its "answer" this session ("", "later" or "snoozed").
        self.root_duplicates: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Native icons (including unsuccessful lookups) are session-only and bounded.
        self.folder_icons: OrderedDict[str, QIcon] = OrderedDict()
        self._history_writes: dict[str, str] = {}
        # Statuses derived from subfolders, newest per folder; status "" marks a removal.
        # Saved by one batched helper write at a time, after a short delay.
        self.subtrees: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._subtree_pending: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._subtree_writer = ""
        self._subtree_options: dict[str, Any] = {}
        self._cleanup = ""
        self._root_verify_owner = ""
        self._volume_verify_owner = ""
        # Roots found, decided or verified: session-only constants may be saved now, and the
        # folders whose inheritance stops at a root (``constants_root``) changed.
        self.dataRootsChanged.connect(self._constants_roots_moved)
        self.rootDecided.connect(self._constants_roots_decided)
        self.rootDuplicatesChanged.connect(lambda: self._constants_roots_moved(""))
        self.volumesVerified.connect(lambda: self._constants_roots_moved(""))
        # The local mounts (path, device) whose volume IDs this session's last verification
        # checked: the only hints a cached read trusts, besides the system volume's.
        self._verified_volumes: tuple[tuple[str, str], ...] = ()
        self._roots_mounts: tuple[tuple[str, str], ...] | None = None
        self._mounts_observed: tuple[tuple[str, str], ...] | None = None
        # The mounts listings had reported when verification was last asked for: listed again
        # while it waits, the same mounts don't ask again.
        self._verify_asked: tuple[tuple[str, str], ...] | None = None
        # The last volume check's IDs (path, device, ID), handed to the marker check when it starts
        # (``_before_start``) so it doesn't check the volumes again.
        self._volume_ids: tuple[tuple[str, str, str], ...] = ()
        # Asked for again while a check runs: one more after it (each at most once).
        self._volumes_again = False
        self._markers_again = False
        # The marker check waits for the volume check asked for with it.
        self._markers_wanted = False
        self._markers_started = -math.inf
        self._markers_timer = QTimer(self)
        self._markers_timer.setSingleShot(True)
        self._markers_timer.timeout.connect(self._verify_markers)
        # cache_admin jobs by owner: their action.
        self._admin: dict[str, str] = {}
        # Clears waiting for the user's answer (``clearAsked``), by owner: the action and its parameters. Their owner
        # stays in ``_admin`` until it is answered: for who asked for it, it runs on.
        self._clears: dict[str, tuple[str, dict[str, Any]]] = {}
        # What a folder's status said before its "Clear loaded data cache" was sent, if that ends up asking.
        self._before_clear: dict[str, tuple[CacheStatus, bool]] = {}
        self._clear_asks: dict[str, dict[str, Any]] = {}
        # What the Clears just ended kept, while ``cacheAdminDone`` tells of them (``clear_kept``).
        self._clear_kept: dict[str, tuple[int, int]] = {}
        # Folders whose cached data goes once their Don't cache is saved, and when that was chosen, by the save's job.
        self._pref_clears: dict[str, tuple[str, float]] = {}
        # Saved analysis results' reads and saves in flight (R2), by their owner: the folder and when it
        # was asked (monotonic), so an answer a removal made stale since is never taken as current.
        # Kept after its helper ends (the newest ``MAX_RESULT_OPS``): an event delivered late is still checked.
        self._result_ops: OrderedDict[str, tuple[str, float, str]] = OrderedDict()
        # Result saves and Make room adoptions of results in flight, by owner: their folder. Quitting
        # waits for them (``quit_saves``) until their helpers end.
        self._result_writes: dict[str, str] = {}
        # Each folder's saved analysis results as last measured in the store (count, files' bytes and
        # the store's [store_id, writes] then, None after a removal), from listings, saves and Make
        # room: the row badge and Folder details read them, memory only. The newest MAX_ENTRIES.
        self.result_counts: OrderedDict[str, tuple[int, int, tuple[str, int] | None]] = OrderedDict()
        # Settings → Cache › Reuse saved analysis results: the badge shows only while it is on.
        from helab.utils.settings_defaults import RESULT_REUSE_SETTING, read_setting
        from helab.utils.settings_store import app_settings
        self.result_reuse = bool(read_setting(app_settings(), RESULT_REUSE_SETTING, typed=True))
        # Saved results Make room evicted, by result_id: the newest ``MAX_RESULT_OPS``. Only reads and
        # marks of those very rows are affected, not their folders' nor a newer copy of their keys.
        self._evicted: OrderedDict[str, None] = OrderedDict()
        # When cache_admin jobs and history writes started: removals since then void their results.
        self._started: dict[str, float] = {}
        # When each kind was last removed from the disk cache, for every path or per path;
        # results read before then are stale.
        self._removed_all: dict[str, float] = {}
        self._removed_paths: OrderedDict[tuple[str, str], float] = OrderedDict()
        # Saves waiting for the user's answer, by folder: the cache_full / cache_approval event.
        self.pending_saves: dict[str, dict[str, Any]] = {}
        # Analysis results that didn't fit the disk budget, waiting for Make room or Discard (R2), by
        # pending_id (several per folder): asked by CacheDialogs with the dataset saves.
        self.pending_results: dict[str, dict[str, Any]] = {}
        # When an event added each (monotonic): an inventory asked for before keeps it.
        self._pending_result_added: OrderedDict[str, float] = OrderedDict()
        # What late events must not undo: pending ids answered, superseded or expired; each
        # folder's newest job_seq whose save outcome arrived; when events last changed a folder's
        # pending save (an inventory requested before then doesn't override it).
        self._pending_gone: OrderedDict[str, None] = OrderedDict()
        self._save_seq: dict[str, int] = {}
        self._pending_changed: dict[str, float] = {}
        # When the newest inventory applied was requested; an older one arriving later is stale.
        # When the newest inventory applied was asked for, by store: never compared across stores.
        self._inventory_started: dict[str, float] = {}
        # One timer for the store's next cleanup deadline (wall clock).
        self._sweep_deadline: float | None = None
        # ``sync_budget``: the job telling the store the app's disk budget, retried until it has.
        self._budget_owner = ""
        self._budget_timer = QTimer(self)
        self._budget_timer.setSingleShot(True)
        self._budget_timer.timeout.connect(self.sync_budget)
        self._restore_timer = QTimer(self)
        self._restore_timer.setSingleShot(True)
        self._restore_timer.timeout.connect(self.restore_pending)
        self._sweep_timer = QTimer(self)
        self._sweep_timer.setSingleShot(True)
        self._sweep_timer.timeout.connect(self._sweep_due)
        self._subtree_timer = QTimer(self)
        self._subtree_timer.setSingleShot(True)
        self._subtree_timer.timeout.connect(self._save_subtrees)
        self._marks_timer = QTimer(self)
        self._marks_timer.setSingleShot(True)
        self._marks_timer.timeout.connect(self._marks_due)
        # Subscriber owners of the current tab (its model, and in queue mode its
        # background loads); their listings and loads use the foreground lane.
        self.foreground_owners: set[str] = set()
        # Shares and volumes whose clock this session found ahead of ours (``clockSkew``).
        self.clock_skew_seen: set[str] = set()
        # Caching v2's raw fills (store-v4 only): the owners running (one per folder, ``RAW_FILL_OWNER``
        # + its path) and the folders to fill again once theirs ends; raw files overwritten in place
        # since they were cached, this session, by folder and shot (Q28.6).
        self._raw_fills: set[str] = set()
        self._raw_fill_again: set[str] = set()
        self.raw_overwrites: dict[str, dict[int, dict[str, Any]]] = {}
        # store-v3 beside store-v4 (``CacheStore.measure_legacy``: present, choice, bytes, counted), as the
        # last inventory or answer said; None in store-v3 or before any.
        self.legacy: dict[str, Any] | None = None
        self.kept_stores: list[dict[str, Any]] = []
        service.is_foreground = self._is_foreground
        service.owners_of = self._owners_of
        service.before_start = self._before_start
        service.resultReady.connect(self._on_event)

    def _is_foreground(self, request: IORequest) -> bool:
        job = self._producers.get(request.owner)
        return (job is not None and job.operation in FOREGROUND_OPERATIONS
                and (job.operation in MARKER_OPERATIONS
                     or any(r.owner in self.foreground_owners for r in job.subscribers.values())))

    def _owners_of(self, request: IORequest) -> list[str]:
        """Whom a helper works for: its shared job's subscribers (tabs), for the I/O trace."""
        job = self._producers.get(request.owner)
        return sorted({r.owner for r in job.subscribers.values()}) if job is not None else [request.owner]

    def set_foreground(self, owners: set[str]) -> None:
        """Make these subscribers' work the foreground; the previous tab's becomes background."""
        if owners != self.foreground_owners:
            self.foreground_owners = set(owners)
            self.service.reschedule()

    @staticmethod
    def key(path: str) -> str:
        # Lexical normalization only: realpath/stat can block on remote mounts.
        return os.path.abspath(os.path.expanduser(path))

    def snapshot(self, path: str) -> FolderSnapshot | None:
        key = self.key(path)
        snapshot = self.snapshots.get(key)
        if snapshot:
            self.snapshots.move_to_end(key)
        return snapshot

    def remember_scan(self, path: str, status: dict[str, Any]) -> None:
        previous = self.scan_summaries.get(path)
        if previous and previous.get("scanned_at", 0) > status.get("scanned_at", 0):
            return
        self.scan_summaries[path] = dict(status)
        self.scan_summaries.move_to_end(path)
        while len(self.scan_summaries) > self.MAX_SNAPSHOTS:
            self.scan_summaries.popitem(last=False)

    def refresh_saved(self, paths: Iterable[str]) -> None:
        """Let a toolbar relisting replace these paths' RAM status with its saved records."""
        keys = {self.key(path) for path in paths}
        for path in keys:
            self.scan_summaries.pop(path, None)
            self.scan_histories.pop(path, None)
            self.scan_history_errors.pop(path, None)
            self.subtrees.pop(path, None)
            self._subtree_pending.pop(path, None)
            self.snapshots.pop(path, None)
        for dataset in (*self.datasets.values(), *self.pins.values()):
            if dataset.path in keys:
                dataset.metadata["checked_at"] = float("-inf")
        for path in keys:
            self.savedRefreshed.emit(path)

    def mount_warning(self, path: str) -> tuple[str, str] | None:
        matches = [(mount, warning) for mount, warning in self.mount_warnings.items()
                   if path == mount or path.startswith(mount.rstrip("/\\") + os.sep)]
        return max(matches, key=lambda item: len(item[0]))[1] if matches else None

    def root_of(self, path: str) -> tuple[str, str, str] | None:
        """The nearest data root seen this session at or above ``path``: (folder, uuid, label)."""
        matches = [(root, info) for root, info in self.data_roots.items()
                   if path == root or path.startswith(root.rstrip("/\\") + os.sep)]
        if not matches:
            return None
        root, (identifier, label) = max(matches, key=lambda item: len(item[0]))
        return root, identifier, label

    def mount_of(self, path: str) -> str | None:
        """The mount point holding ``path``, from the mount table listings last reported (memory)."""
        mounts = [mount for mount, _ in self._mounts_observed or ()
                  if path == mount or path.startswith(mount.rstrip("/\\") + os.sep)]
        return max(mounts, key=len) if mounts else None

    def no_root(self, path: str) -> str | None:
        """Why this folder uses RAM only (no data root, or one not yet confirmed), if a helper said so."""
        return self.unrooted.get(path)

    def _root_seen(self, path: str, identifier: str, label: str) -> None:
        cleared = [folder for folder in self.unrooted
                   if folder == path or folder.startswith(path.rstrip("/\\") + os.sep)]
        for folder in cleared:
            del self.unrooted[folder]
        known = self.data_roots.get(path)
        if known is not None and known[0] != identifier:
            self._root_constants_gone(path)  # Another root at this folder now (any event saying so).
            self._root_prefs_gone(path)
            self._root_results_gone(path)
        if known != (identifier, label) or cleared:
            self.data_roots[path] = (identifier, label)
            self.dataRootsChanged.emit(path)

    def _root_reported(self, root: dict[str, Any]) -> None:
        folder, identifier = str(root["path"]), str(root["uuid"])
        known = self.data_roots.get(folder)
        # (No label when the location's row couldn't be matched: keep the one known.)
        label = str(root["label"]) or (known[1] if known and known[0] == identifier else "")
        self._root_seen(folder, identifier, label)

    def _root_duplicate(self, event: dict[str, Any]) -> None:
        """Once per location per session the window opens; after Later, again at its next sighting;
        after Remind me next session, not again this session."""
        location = str(event["location"])
        entry = self.root_duplicates.get(location)
        answer = entry["answer"] if entry is not None else ""
        found = entry is None or answer == "later"
        self.root_duplicates[location] = {**event, "found_at": time.time(),
                                          "answer": "" if found else answer}
        self.rootDuplicatesChanged.emit()
        if found:
            self.rootDuplicateFound.emit(location)

    def _duplicate_settled(self, *locations: str) -> None:
        if any([self.root_duplicates.pop(location, None) is not None for location in locations]):
            self.rootDuplicatesChanged.emit()

    def pending_root(self, path: str) -> dict[str, Any] | None:
        """The nearest location awaiting Same folder or Copy at or above ``path`` (its folder uses RAM only)."""
        matches = [entry for entry in self.root_duplicates.values()
                   if path == entry["path"] or path.startswith(str(entry["path"]).rstrip("/\\") + os.sep)]
        return max(matches, key=lambda entry: len(entry["path"])) if matches else None

    def answer_root_duplicate(self, location: str, answer: str) -> None:
        """Later or Remind me next session (``snoozed``): the location stays RAM only meanwhile."""
        if (entry := self.root_duplicates.get(location)) is not None and entry["answer"] != answer:
            entry["answer"] = answer
            self.rootDuplicatesChanged.emit()

    def same_root(self, location: str) -> str:
        """Same folder: the pending location uses its root's cached data (a local-lane job's owner)."""
        entry = self.root_duplicates.get(location)
        return self.cache_admin("root_same", location=location, uuid=entry["uuid"]) if entry else ""

    def remove_root(self, owner: str, path: str, identifier: str, location: str) -> bool:
        """Delete .helab-root…: the marker in ``path`` goes if it still holds ``identifier``, and its
        location is forgotten; open tabs list the folder again (``rootDecided``)."""
        options = store_options()
        return bool(options) and self.submit(owner, 0, path, "root_remove",
                                             {"cache": options, "uuid": identifier, "location": location},
                                             priority=True)

    def reassign_root(self, owner: str, generation: int, location: str, keep: str) -> bool:
        """It's a copy…: the location not kept gets a new .helab-root. ``keep`` is the location
        keeping the cached data: the pending one, or one of the root's known locations."""
        entry = self.root_duplicates.get(location)
        options = store_options()
        if entry is None or not options:
            return False
        if keep == location:  # The pending copy keeps the data: the known folder is rewritten.
            target = next((str(other["path"]) for other in entry.get("others", []) if other.get("path")), "")
        else:
            target = str(entry["path"])
        if not target:
            return False
        return self.submit(owner, generation, target, "root_reassign",
                           {"cache": options, "old_uuid": entry["uuid"], "keep": keep, "duplicate": location},
                           priority=True)

    def _root_gone(self, path: str) -> None:
        if path in self.data_roots:
            self._root_constants_gone(path)
            self._root_prefs_gone(path)
            self._root_results_gone(path)
        if self.data_roots.pop(path, None) is not None:
            self.dataRootsChanged.emit(path)

    def _remember_unrooted(self, path: str, detail: str) -> None:
        if self.unrooted.get(path) != detail:
            self.unrooted[path] = detail
            self.unrooted.move_to_end(path)
            while len(self.unrooted) > self.MAX_FOLDER_ICONS:
                self.unrooted.popitem(last=False)
            self.dataRootsChanged.emit(path)

    def _remember_mount_warning(self, event: dict[str, Any]) -> None:
        for mount in event.get("mounts", []):
            path = str(mount["path"])
            if mount["type"] == "no data root":
                self._remember_unrooted(path, str(mount["detail"]))
                continue
            if path in self.mount_warnings:
                continue
            kind = str(mount["type"])
            label = {"nfs": "NFS", "nfs4": "NFS", "afpfs": "AFP", "webdav": "WebDAV",
                     "davfs": "WebDAV"}.get(kind.lower(), kind.upper())
            short = ("Disk cache off: this SMB drive's share couldn't be identified"
                     if kind == "unidentified SMB" else
                     f"Disk cache off: only SMB network drives are supported (this is {label})")
            detail = f"{short}\n{mount['detail']}\nMount: {path}. Browsing and source checks still work."
            self.mount_warnings[path] = (short, detail)
            self.mountWarningChanged.emit(path)

    def _clear_mount_warning(self, path: str) -> None:
        if self.unrooted.pop(path, None) is not None:
            self.dataRootsChanged.emit(path)
        for mount in list(self.mount_warnings):
            if path == mount or path.startswith(mount.rstrip("/\\") + os.sep):
                del self.mount_warnings[mount]
                self.mountWarningChanged.emit(mount)

    def subtree(self, path: str, saved: object = None) -> dict[str, Any] | None:
        """The newest derived status for the folder: this session's or ``saved`` (from a listing)."""
        current = self.subtrees.get(path)
        if isinstance(saved, dict) and saved and (current is None or saved["derived_at"] > current["derived_at"]):
            current = saved
        return current if current and current["status"] else None

    def remember_subtree(self, path: str, record: dict[str, Any], *, notify: bool = True) -> None:
        previous = self.subtrees.get(path)
        if previous and previous["derived_at"] > record["derived_at"]:
            return
        self.subtrees[path] = dict(record)
        self.subtrees.move_to_end(path)
        while len(self.subtrees) > self.MAX_SUBTREES:
            self.subtrees.popitem(last=False)
        if notify:
            self.subtreeChanged.emit(path)

    def save_subtree(self, path: str, record: dict[str, Any], cache_options: dict[str, Any]) -> None:
        """Share a newly derived status with other tabs and save it for later sessions (not while
        working offline: derived from saved results, it would date old information as new)."""
        self.remember_subtree(path, record, notify=False)
        # Notified later: the deriving tab must not re-enter its own derivation.
        QTimer.singleShot(0, lambda: None if self.service.closed else self.subtreeChanged.emit(path))
        if not cache_options or self.offline:
            return  # The disk cache is off, or working offline: shared in memory only.
        self._subtree_pending[path] = {"path": path, **record}
        self._subtree_pending.move_to_end(path)
        self._subtree_options = cache_options
        if not self._subtree_writer and not self._subtree_timer.isActive():
            self._subtree_timer.start(self.SUBTREE_SAVE_DELAY_MS)

    def _save_subtrees(self) -> None:
        if self._subtree_writer or not self._subtree_pending or self.service.closed:
            return
        records = [self._subtree_pending.popitem(last=False)[1]
                   for _ in range(min(256, len(self._subtree_pending)))]
        owner = uuid4().hex
        if self.service.submit(owner, 0, records[0]["path"], "subtree_save",
                               {"cache": self._subtree_options, "records": records,
                                "verified_volumes": self.verified_volumes()}):
            self._subtree_writer = owner
            return
        for record in records:  # Queue full: try again later, newer derivations first.
            self._subtree_pending.setdefault(record["path"], record)
        self._subtree_timer.start(5000)

    def scan_history(self, path: str) -> ScanHistory:
        return self.scan_histories.get(self.key(path), empty_history())

    def remember_history(self, path: str, value: object) -> None:
        path = self.key(path)
        current = self.scan_histories.get(path)
        if value is None and current is None:
            return
        history = parse_history(value) if value is not None else current
        if history is None:
            return
        if current is not None and current["revision"] > history["revision"]:
            return
        self.scan_histories[path] = history
        self.scan_histories.move_to_end(path)
        while len(self.scan_histories) > 4096:
            removed, _ = self.scan_histories.popitem(last=False)
            self.scan_history_errors.pop(removed, None)
        self.scanHistoryChanged.emit(path)

    def _record_scan_outcome(self, job: SharedJob, event: dict[str, Any], *, success: bool = False) -> None:
        if self._removed_since(job, "histories", job.path):
            return  # The history was cleared after this scan started; its outcome stays out.
        history = self.scan_history(job.path)
        outcome = {"operation_id": job.owner, "revision": job.payload["scan_revision"],
            "kind": "success" if success else "timeout" if event.get("timeout") else "io_error",
            "at": job.status.get("scanned_at", time.time()) if success and job.status else time.time(),
            "attempts": event.get("attempt", job.attempt),
            "reason": event.get("message", "Folder status check failed").removesuffix(" — Retry")}
        self.remember_history(job.path, apply_outcome(history, outcome))
        # Successful helpers persist their result before done. Compatibility
        # producers only need a write when recovering an existing failure.
        # Without a disk cache (off, or off by design for this folder) it stays in RAM: nothing failed.
        options = job.payload.get("cache")
        if job.history_saved or not options or job.cache_off or success and not history["failures"]:
            return
        owner = uuid4().hex
        self._history_writes[owner] = job.path
        self._started[owner] = stamp()
        payload: dict[str, Any] = {"cache": options, "outcome": outcome,
                                   "verified_volumes": self.verified_volumes()}
        if job.save_guard is not None:
            payload["guard"] = job.save_guard
        if not self.service.submit(owner, 0, job.path, "scan_history", payload, priority=True):
            self._history_writes.pop(owner, None)
            self.scan_history_errors[job.path] = "Scan history save queue full; suppression is session-only."
            logging.warning("Scan history %s: %s", job.path, self.scan_history_errors[job.path])
            self.scanHistoryChanged.emit(job.path)

    def dataset(self, path: str, signature: str, choice: str | None = None) -> Dataset | None:
        """The folder's dataset of this signature: the tab's (``choice`` None), else a plot's of that TXY
        choice (``dataset_choice``)."""
        key = (self.key(path), signature + self.choice_suffix(choice), self._epochs.get(self.key(path), 0))
        entry = self.datasets.get(key)
        if entry:
            self.datasets.move_to_end(key)
        return entry

    # TXY sources (Q6.6, Q18.2, ``helab.utils.txy_sources``): every load asks for a source and a profile
    # tag, its **choice** (``txy_sources.choice_text``): tabs and Live the setting's source with the
    # conversion profile's tag (``tab_choice``); a plot may ask for another, RAM only. FolderCache adds what
    # the helper needs to find HeLab's TXY (``with_txy``), and marks a load that asked for no choice as the
    # tab's (``tab`` in its ``txy``, kept in its dataset's record). The tab's datasets are keyed by their
    # signature, whatever choice they were loaded with, so a change in Settings applies when a folder loads
    # again: the data a tab shows stays the tab's meanwhile. A plot's dataset is kept apart: its own job and
    # key (its choice), never a base for, or answer to, the tab's load. A tab load asking for another choice
    # than the tab's running load waits for it, then runs as its own (``submit``).

    # Priority lists (Q53.2): the setting, a folder's row and a plot's choice are lists (``txy_sources``), which
    # may name ``Conversion`` (the conversion profile); ``resolved`` makes a list a load's options, a mode's
    # exactly as before.

    def tab_list(self) -> txy_sources.Entries:
        """The TXY list tabs and Live load (the ``txy_source`` setting, Q18.2, Q53.2), as saved."""
        if self._tab_source is None:
            from helab.utils.constants import read_txy_source
            from helab.utils.settings_store import app_settings
            self._tab_source = read_txy_source(app_settings())
        return txy_sources.parse_list(self._tab_source) or txy_sources.list_of(txy_sources.DEFAULT_SOURCE)

    def set_tab_source(self, source: str) -> None:
        """The tabs' and Live's TXY list changed (Settings → TXY converter; a mode or a list's text): new loads
        use it."""
        entries = txy_sources.parse_list(source) or txy_sources.list_of(txy_sources.DEFAULT_SOURCE)
        self._tab_source = txy_sources.setting_text(entries)

    def conversion_options(self) -> dict[str, Any]:
        """The conversion profile as a load's options (``Conversion``'s entry)."""
        profile = self.convert_profile()
        return {"profile_hash": profile.content_hash(), "profile_tag": self.convert_profile_tag(),
                "profile": {"name": profile.name, "version": profile.version, "calibrated": profile.calibrated}}

    def resolved(self, entries: Sequence[str]) -> dict[str, Any]:
        """A list as a load's options (``txy_sources.with_list``): ``source`` (a mode, or a list's text),
        the mode's profile, a list's ``entries``."""
        return txy_sources.with_list(self.conversion_options(), entries, self._profile_for_tag)

    def tab_source(self) -> str:
        """The TXY source tabs and Live load: the setting's list, resolved (a mode, or a list's text)."""
        return str(self.resolved(self.tab_list())["source"])

    def tab_choice(self) -> str:
        found = self.resolved(self.tab_list())
        return txy_sources.choice_text(str(found["source"]), str(found.get("profile_tag") or ""))

    @staticmethod
    def choice_suffix(choice: str | None) -> str:
        """A dataset key's suffix: none for the tab's (None), else the plot's choice."""
        return "" if choice is None else f"|txy={choice}"

    @staticmethod
    def dataset_source(dataset: Dataset) -> str:
        return txy_sources.source_of(dataset.metadata)

    def dataset_choice(self, dataset: Dataset) -> str:
        """A dataset's TXY choice. One that names none (made before Q6.6, or by a test) is MATLAB's alone,
        which every priority source reads alike: counted as the tab's."""
        if not isinstance(dataset.metadata.get(txy_sources.TXY_FIELD), Mapping):
            return self.tab_choice()
        return txy_sources.choice_text(self.dataset_source(dataset), txy_sources.tag_of(dataset.metadata))

    def is_tab_dataset(self, dataset: Dataset) -> bool:
        """Loaded for a tab (its record says so), whatever choice the tab had then; a record that doesn't say
        (made before Q18.2, or by a test) is the tab's when its choice is the tab's now."""
        record = dataset.metadata.get(txy_sources.TXY_FIELD)
        if isinstance(record, Mapping) and "tab" in record:
            return bool(record["tab"])
        return self.dataset_choice(dataset) == self.tab_choice()

    def dataset_key(self, dataset: Dataset) -> tuple[str, str, int]:
        return dataset.path, dataset.signature + self.choice_suffix(self._key_choice(dataset)), dataset.epoch

    def _key_choice(self, dataset: Dataset) -> str | None:
        """The choice a dataset is found by: None for the tab's, else its own."""
        return None if self.is_tab_dataset(dataset) else self.dataset_choice(dataset)

    def convert_profile(self) -> DetectorProfile:
        """The profile HeLab converts with (Settings → TXY converter): tabs and Live load HeLab's TXY of
        its tag."""
        if self._convert_profile is None:
            from helab.utils.constants import read_convert_profile
            from helab.utils.settings_store import app_settings
            self._convert_profile = read_convert_profile(app_settings())
        return self._convert_profile

    def convert_profile_hash(self) -> str:
        return self.convert_profile().content_hash()

    def convert_profile_tag(self) -> str:
        """The tag in the conversion profile's TXY names (Q18.4, ``profile.file_tag``)."""
        from helab.convert.profile import file_tag
        return file_tag(self.convert_profile())

    def set_convert_profile(self, profile: DetectorProfile) -> None:
        """The profile HeLab converts with changed (Settings → TXY converter): loads from now on read its TXY
        (a tab's data shown now stays until its folder loads again)."""
        self._convert_profile = profile

    def with_txy(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """A load's payload with its ``txy`` options complete: the source (the tab's unless given), the
        profile (hash, tag, and name, version and calibrated: the conversion profile unless given), HeLab's
        folders' bases and the folder's root key (``io_ops.helab_txy``)."""
        from helab.analysis.dataset_view import root_key
        from helab.utils.constants import DIR_TEMPS
        given = payload.get(txy_sources.TXY_FIELD)
        txy = dict(given) if isinstance(given, Mapping) else {}
        options = store_options()
        self.read_user_profiles()  # (A request, not rendering: the first one reads the profile folder, TP-2.)
        root = self.root_of(path)
        # A plot's own list (Q53.2: ``list``, its entries as saved, ``Conversion`` among them).
        listed = txy.pop("list", None)
        # Asked for no choice: the tab's (its dataset is the tab's, ``is_tab_dataset``).
        txy.setdefault("tab", listed is None and not txy.get("source") and not txy.get("profile_hash"))
        if not txy.get("profile_hash"):
            txy.update(self.conversion_options())
        txy["conversion"] = self.conversion_options()  # (``Conversion``'s profile, whatever the list resolved to.)
        # Q~2: a list of several entries falls back to the levels above it (a plot's: the folder's own list, then
        # Settings'; a folder's own: Settings'), then to any TXY in the folder (the helper's last stages).
        own_folder = self.folder_own_list(path)
        if listed is not None:
            entries = txy_sources.valid_list(listed)
            txy = txy_sources.with_list(txy, entries or self.tab_list(), self._profile_for_tag)
            above = [*(own_folder or ()), *self.tab_list()]
        elif txy["tab"]:
            # The folder's own TXY list (store-v4, Q45.2, Q53.2), else Settings', for the tab's loads, Live and
            # cached reads.
            txy = txy_sources.with_list(txy, self.folder_list(path), self._profile_for_tag)
            above = list(self.tab_list()) if own_folder is not None else []
        else:
            above = []
        if above:
            txy["fallback"] = txy_sources.items_of(txy, list(dict.fromkeys(above)), self._profile_for_tag)
        txy["known"] = self.known_profiles()
        if "profile_def" not in txy and (profile := self.convert_profile()).content_hash() == str(txy["profile_hash"]):
            # The conversion profile whole (A47.1): a user profile then converts from raw too (stage 3; the
            # built-ins the helper knows itself; another user profile's TXY is read from its text).
            txy["profile_def"] = profile.to_dict()
        if "on_read" not in txy and "policy" in options:
            # store-v4 (its options carry the policy): Live converts raw files on read too (stage 3, S3~4, R~1).
            txy["on_read"] = True
        if "backend" not in txy:
            # The converter backend a shot made from the raw layer runs on (A47.6): Settings', as conversions use.
            from helab.utils import constants
            from helab.utils.settings_store import app_settings
            txy["backend"] = constants.read_convert_backend(app_settings())
        txy.update({"source": txy_sources.source_text(txy.get("source")) or self.tab_source(),
                    "profile_hash": str(txy["profile_hash"]), "profile_tag": str(txy.get("profile_tag") or ""),
                    "cache_base": os.path.dirname(os.path.abspath(options["directory"])) if options else "",
                    "cache_directory": str(options.get("directory") or ""),
                    "temps": DIR_TEMPS, "key": root_key(root[0], root[1], path) if root else self._helab_key(path)})
        if not txy["key"] and (self._live_helab.get(self.key(path)) or {}).get("key_asked"):
            txy["key_asked"] = True  # A Live check asked the store this session and found no root: not again.
        return {**payload, txy_sources.TXY_FIELD: txy}

    def _helab_key(self, path: str) -> str:
        """The root key a helper found HeLab's folders by when this session knows no root of ``path``: from
        its data's ``txy`` record or its last Live check ("": none; Live then asks the store)."""
        key = self.key(path)
        for metadata in ((entry.metadata.get(txy_sources.TXY_FIELD) or {}) for entry in self.datasets.values()
                         if entry.path == key):
            if isinstance(metadata, Mapping) and metadata.get("key"):
                return str(metadata["key"])
        return str((self._live_helab.get(key) or {}).get("key") or "")

    def folder_own_list(self, path: str) -> txy_sources.Entries | None:
        """A folder's own TXY list (Q45.2, Q53.2), None when it follows Settings'. Memory only."""
        choices = self.folder_choices.get(path) or {}
        return txy_sources.parse_list(choices.get("source"), str(choices.get("tag") or ""))

    def known_profiles(self) -> dict[str, dict[str, Any]]:
        """The conversion profile and the user's by tag (``profile_hash``, ``profile``), for a load's last
        fallback stage to name HeLab's TXY beside the raw files (Q~2; the built-ins the helper knows)."""
        found = {tag: {"profile_hash": item["profile_hash"], "profile": item["profile"]}
                 for tag, item in self._user_profiles.items()}
        conversion = self.conversion_options()
        found[str(conversion["profile_tag"])] = {"profile_hash": conversion["profile_hash"],
                                                 "profile": conversion["profile"]}
        return found

    def folder_list(self, path: str) -> txy_sources.Entries:
        """The TXY list a tab load of ``path`` reads, as saved: the folder's own (Q45.2, Q53.2), else Settings'.
        Memory only."""
        choices = self.folder_choices.get(path) or {}
        return txy_sources.parse_list(choices.get("source"), str(choices.get("tag") or "")) or self.tab_list()

    def folder_source(self, path: str) -> str:
        """The TXY source a load of ``path`` reads (a mode, or a list's text): the folder's own (Q45.2), else the
        tabs'. Memory only."""
        return str(self.resolved(self.folder_list(path))["source"])

    def converts_on_read(self, path: str) -> bool:
        """Whether a load of ``path`` converts its raw files on read (caching v2 stage 3, S3~5): store-v4 (the
        switch on), a TXY source that reads HeLab's (the folder's own, else the tabs'), and the folder cached.
        Memory only."""
        if "policy" not in store_options():
            return False
        return txy_sources.wants_helab(self.folder_source(path)) and not self.folder_prefs(path).get("no_cache")

    def on_read_shots(self, path: str, raw: int, txy: int) -> int:
        """How many of a folder's shots a load converts from their raw files, when it converts on read; else 0.
        Memory only. As the load decides (S3R-2; Q50.1): the raw files without a current HeLab TXY, given the
        source. Those MATLAB's TXY lacks (``raw - txy``), unless the source converts over MATLAB's
        (``txy_sources.converts_over_matlab``: HeLab only; HeLab priority only with Q50.1's flag): then every raw
        file. Once the folder's data is loaded, its load's own count (a HeLab TXY in HeLab's TXY folder, which only
        a load looks for, is read instead)."""
        if not raw or not self.converts_on_read(path):
            return 0
        dataset = self.latest_dataset(path)
        counts = dataset.metadata.get("load_counts") if dataset is not None else None
        if isinstance(counts, Mapping) and isinstance(counts.get("txy_helab"), int):
            return int(counts.get("helab_on_read") or 0)  # (A load of a HeLab source counted them.)
        return raw if txy_sources.converts_over_matlab(self.folder_source(path)) else max(0, raw - txy)

    def remember_choices(self, path: str, choices: object) -> None:
        """Keep a folder's stage 2 choices (``folder_choices``, store-v4: a load's, a listing's, A47.2, or the
        admin's). Each part (the policy; the TXY source with its tag) keeps its later one by its own set time, so a
        listing read before a change was saved never brings back the choice it replaced."""
        if not isinstance(choices, dict):
            return
        saved = self.folder_choices.get(path)
        merged: dict[str, Any] = dict(saved or {"policy": "", "source": "", "tag": ""})
        for fields, stamp in ((("policy",), "policy_set_at"), (("source", "tag"), "source_set_at")):
            if saved is None or float(choices.get(stamp, 0)) >= float(saved.get(stamp, 0)):
                merged.update({field: choices[field] for field in (*fields, stamp) if field in choices})
        if merged != saved:
            self.folder_choices[path] = merged
            self.folderPrefsChanged.emit(path)  # (Only on a change: a listing names each child's every time.)

    def set_folder_list(self, path: str, entries: Sequence[str] | None, owner: str = "") -> str:
        """Set a folder's own TXY list (Q53.2; None follows Settings'), saved in its old form when it is a mode
        (``txy_sources.folder_row``). The job's owner, "" if it couldn't be queued."""
        source, tag = txy_sources.folder_row(entries) if entries else ("", "")
        self.convert_with.pop(self.key(path), None)  # (Live's offer was for the list it replaces, TP-7.)
        return self.set_folder_choice(path, source=source, tag=tag, owner=owner)

    def set_folder_choice(self, path: str, *, policy: str | None = None, source: str | None = None,
                          tag: str | None = None, owner: str = "") -> str:
        """Set a folder's own cache policy or TXY source and tag (store-v4, Q45.1, Q45.2; "" follows the global
        one): kept now (the tab's next load and Live follow it), then saved; the store's answer
        (``folder_choices``) wins. The job's owner, "" if it couldn't be queued."""
        set_at = time.time()
        choices: dict[str, Any] = dict(self.folder_choices.get(path) or {"policy": "", "source": "", "tag": ""})
        if policy is not None:
            choices.update(policy=policy, policy_set_at=set_at)
        if source is not None:
            choices.update(source=source, tag=(tag or "") if source else "", source_set_at=set_at)
        self.folder_choices[path] = choices
        self.folderPrefsChanged.emit(path)
        params: dict[str, Any] = {"path": path, "set_at": set_at}
        if policy is not None:
            params["policy"] = policy
        if source is not None:
            params.update(source=source, tag=tag or "")
        job = self.cache_admin("folder_choice", **params)
        if job:
            self._choice_writes[job] = path
            if owner:
                self._choice_owners[job] = owner
        return job

    def _profile_for_tag(self, tag: str) -> dict[str, Any] | None:
        """A list entry's tag as a load's profile options: the conversion profile's, else a built-in's, else a
        user profile's (Q53.2). Memory only (TP-2): tooltips resolve lists with it."""
        from helab.convert.profile import BUILTIN_PROFILES, file_tag
        for profile in (self.convert_profile(), *BUILTIN_PROFILES.values()):
            if file_tag(profile) == tag:
                return {"profile_hash": profile.content_hash(), "profile_tag": tag,
                        "profile": {"name": profile.name, "version": profile.version, "calibrated": profile.calibrated}}
        return self._user_profiles.get(tag)

    def set_user_profiles(self, profiles: Iterable[DetectorProfile]) -> None:
        """The user's profiles as Settings › TXY converter holds them (its Save; no read here)."""
        from helab.convert.profile import file_tag
        self._user_profile_objects = {file_tag(profile): profile for profile in profiles}
        self._user_profiles = {tag: {"profile_hash": profile.content_hash(), "profile_tag": tag,
                                     "profile": {"name": profile.name, "version": profile.version,
                                                 "calibrated": profile.calibrated}}
                               for tag, profile in self._user_profile_objects.items()}
        self._user_profiles_read = True

    def read_user_profiles(self) -> None:
        """Read the user's profile folder (the app folder's, not a source folder) the first time a request needs
        them (``with_txy``); never from rendering (TP-2)."""
        if self._user_profiles_read:
            return
        from helab.convert.user_profiles import ProfileLibrary
        from helab.utils.constants import profiles_folder
        try:
            library = ProfileLibrary(profiles_folder()).profiles()
        except OSError:
            library = {}
        self.set_user_profiles(library.values())

    def payload_source(self, payload: Mapping[str, Any]) -> str:
        txy = payload.get(txy_sources.TXY_FIELD)
        return txy_sources.source_text(txy.get("source") if isinstance(txy, Mapping) else None) or self.tab_source()

    def payload_key_choice(self, payload: Mapping[str, Any]) -> str | None:
        """The choice a load's dataset and job are found by: None for the tab's, else its own."""
        txy = payload.get(txy_sources.TXY_FIELD)
        tab = txy.get("tab", True) if isinstance(txy, Mapping) else True
        return None if tab else self.payload_choice(payload)

    def payload_choice(self, payload: Mapping[str, Any]) -> str:
        """The TXY choice a load asks for (``with_txy`` completed it; else the tab's)."""
        txy = payload.get(txy_sources.TXY_FIELD)
        tag = txy.get("profile_tag") if isinstance(txy, Mapping) else None
        return txy_sources.choice_text(self.payload_source(payload),
                                       tag if isinstance(tag, str) and tag else self.convert_profile_tag())

    def _with_choice(self, payload: Mapping[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        """A ``loaded`` event's ``txy`` record with the source and profile tag its request asked for where it
        names none (a helper of before Q6.6 or Q18.4, or a test's: MATLAB's alone), so the dataset is of the
        choice it was loaded for."""
        given = event.get(txy_sources.TXY_FIELD)
        record: dict[str, Any] = dict(given) if isinstance(given, Mapping) else {"origins": {}}
        if txy_sources.source_text(record.get("source")) is None:
            record["source"] = self.payload_source(payload)
        asked = payload.get(txy_sources.TXY_FIELD)
        asked = asked if isinstance(asked, Mapping) else {}
        if not record.get("profile_tag"):
            record["profile_tag"] = str(asked.get("profile_tag") or self.convert_profile_tag())
        record["tab"] = bool(asked.get("tab", True))  # (Whether the tab asked: ``is_tab_dataset``.)
        return {**event, txy_sources.TXY_FIELD: record}

    def current_dataset(self, path: str) -> Dataset | None:
        path = self.key(path)
        snapshot = self.snapshots.get(path)
        # A names-only listing has no signature yet; show the latest dataset meanwhile.
        if snapshot and snapshot.status.get("signature"):
            return self.dataset(path, snapshot.status["signature"])
        return next((entry for key, entry in reversed(self.datasets.items())
                     if key[0] == path and entry.epoch == self._epochs.get(path, 0) and self.is_tab_dataset(entry)),
                    None)

    def latest_dataset(self, path: str, choice: str | None = None) -> Dataset | None:
        """This folder's most recent dataset in memory (the tab's, or a plot's of ``choice``), whether or
        not it matches the folder now."""
        path = self.key(path)
        return next((entry for key, entry in reversed(self.datasets.items())
                     if key[0] == path and entry.epoch == self._epochs.get(path, 0)
                     and self._key_choice(entry) == choice), None)

    def _base(self, path: str, prefer: str = "", choice: str | None = None,
              exact: str | None = None) -> Dataset | None:
        # A dataset an open tab still shows survives signature changes, so a
        # refresh only needs the shots that are new or changed since then.
        # ``prefer``: the signature of the data the caller shows (Live), if still held.
        # Only a dataset of the same TXY choice (Q6.6, Q18.2): the tab's or the plot's (``choice``), and,
        # with ``exact``, loaded with that very choice: a tab's data of the choice it had before Settings
        # changed it is no base for a load of the new one, whose held kinds of TXY it would carry over
        # (Avocet's review, round 2).
        floor = self._base_floor.get(path, 0)
        candidates = [entry for entry in (*self.pins.values(), *self.datasets.values())
                      if entry.path == path and entry.epoch >= floor and "fingerprint" in entry.metadata
                      and self._key_choice(entry) == choice
                      and (exact is None or self.dataset_choice(entry) == exact)]
        newest = max((entry.epoch for entry in candidates), default=None)
        preferred = next((entry for entry in candidates if prefer and entry.signature == prefer
                          and entry.epoch == newest), None)
        return preferred or max(candidates, key=lambda entry: entry.epoch, default=None)

    @staticmethod
    def verified(dataset: Dataset) -> bool:
        """False for data read from the disk cache that has not been checked against its folder."""
        return bool(dataset.metadata.get("verified", True))

    def holds(self, dataset: Dataset) -> bool:
        """Whether this dataset is still kept (not cleared, replaced or evicted)."""
        return any(entry is dataset for entry in self.datasets.values())

    def counts_as_checked(self, dataset: Dataset, signature: str = "") -> bool:
        """Whether this data needs no check of its folder now: the one rule for the tab's label
        and for answering a load from memory. Within ``FRESH_SECONDS`` (``checked_recently``),
        either this session's scan of the folder found the same files (as thorough as any check
        level: it fingerprinted every TXY file), or the data was checked (``verified``) and
        matches ``signature``, the folder's signature as the caller knows it. Data read from the
        disk cache counts only by such a scan."""
        snapshot = self.snapshots.get(dataset.path)
        scanned = snapshot is not None and snapshot.status.get("signature") == dataset.signature
        return self.checked_recently(dataset) and (
            scanned or (self.verified(dataset) and bool(signature) and signature == dataset.signature))

    def checked_recently(self, dataset: Dataset) -> bool:
        """Whether this data was checked against its folder in the last ``FRESH_SECONDS``: by
        the load that made it, or by a scan of the folder that found the same files."""
        checked = float(dataset.metadata.get("checked_at", -math.inf))
        snapshot = self.snapshots.get(dataset.path)
        if snapshot is not None and snapshot.status.get("signature") == dataset.signature:
            checked = max(checked, snapshot.checked_at)
        return stamp() - checked < self.FRESH_SECONDS

    def disk_cached(self, path: str) -> bool:
        return path in self._disk_cached_paths

    def disk_cache_saving(self, path: str) -> bool:
        return any(self._finishing.get(owner) == path and self._finishing_epochs.get(owner) ==
                   self._epochs.get(path, 0) for owner in self._disk_cache_writers)

    def writing_disk_cache(self, owner: str) -> bool:
        """Whether a finished load's helper (by producer owner) is still writing the disk cache."""
        return owner in self._disk_cache_writers

    def disk_cache_known(self, path: str) -> bool:
        snapshot = self.snapshots.get(path)
        dataset = self.current_dataset(path)
        return (path in self._cache_states or self.disk_cached(path) or bool(snapshot and "disk_cached" in snapshot.status)
                or bool(dataset and "disk_cached" in dataset.metadata))

    def cache_status(self, path: str) -> CacheStatus:
        """Last helper observation, with no disk reads during GUI rendering."""
        return self._cache_states.get(path, CacheStatus())

    def _observe_cache(self, path: str, event: dict[str, Any]) -> None:
        state = self._cache_states.setdefault(path, CacheStatus())
        info = event.get("cache_info", {})
        # A scan that started before a save can report the previous date.
        if info and info.get("saved_at", 0) >= state.info.get("saved_at", 0):
            state.info = dict(info)
        if not event.get("disk_cached") and not self.disk_cache_saving(path):
            state.info = {}
        self._cache_states.move_to_end(path)
        while len(self._cache_states) > self.MAX_ENTRIES:
            self._cache_states.popitem(last=False)
        self._set_disk_cached(path, bool(event.get("disk_cached")))

    def _set_disk_cached(self, path: str, cached: bool, *, notify: bool = False) -> None:
        previous = self.disk_cached(path)
        if cached:
            self._disk_cached_paths[path] = None
            self._disk_cached_paths.move_to_end(path)
            while len(self._disk_cached_paths) > self.MAX_ENTRIES:
                evicted, _ = self._disk_cached_paths.popitem(last=False)
                self.diskCacheChanged.emit(evicted)
        else:
            self._disk_cached_paths.pop(path, None)
        if previous != self.disk_cached(path) or notify:
            self.diskCacheChanged.emit(path)

    def has_request(self, owner: str, operation: str, path: str) -> bool:
        return any(r.owner == owner and r.operation == operation and r.path == path
                   for r in self.requests(owner))

    def requests(self, owner: str) -> list[IORequest]:
        return [r for job in self.jobs.values() for r in job.subscribers.values() if r.owner == owner] + [
            r for r in self._deliveries if r.owner == owner and not r.cancelled.is_set()]

    def remember_folder_icon(self, path: str, png: str = "") -> None:
        pixmap = QPixmap()
        try:
            pixmap.loadFromData(base64.b64decode(png, validate=True), "PNG")
        except ValueError:
            pass
        # Transport 32 physical pixels for the view's 16-pixel icon at 2x scale.
        pixmap.setDevicePixelRatio(2)
        self.folder_icons[path] = QIcon(pixmap)
        self.folder_icons.move_to_end(path)
        while len(self.folder_icons) > self.MAX_FOLDER_ICONS:
            self.folder_icons.popitem(last=False)
        self.folderIconChanged.emit(path)

    def refresh_folder_icons(self, paths: list[str]) -> None:
        targets = set(paths)
        for job in list(self.jobs.values()):
            if job.operation == "icons" and targets.intersection(job.payload["paths"]):
                self._cancel_job(job)
        for path in paths:
            if self.folder_icons.pop(path, None) is not None:
                self.folderIconChanged.emit(path)

    def retain(self, owner: str, dataset: Dataset) -> None:
        self.pins[owner] = dataset
        self._evict()

    def empty_dataset(self, path: str) -> Dataset:
        """No shots yet: Live started before the folder's first shot. Not kept here; the tab that
        shows it pins it (``retain``), which makes it the base of the folder's Live checks, so
        the first check lists the folder and every TXY file it finds is new."""
        metadata = {"fingerprint": [], "problematic": [], "files": 0, "rows": 0, "bytes": 0,
                    "loaded_at": time.time(), "checked_at": stamp(), "verified": True,
                    # The tab's TXY choice, as its Live checks' data will name it.
                    txy_sources.TXY_FIELD: {"source": self.tab_source(), "origins": {},
                                            "profile_tag": txy_sources.choice_tag(self.tab_source(), str(
                                                self.resolved(self.tab_list()).get("profile_tag") or "")),
                                            "tab": True}}
        return Dataset(path, "", {}, metadata, self._epochs.get(path, 0))

    def release(self, owner: str) -> None:
        self.pins.pop(owner, None)
        self._evict()

    # Caching v2's raw fills (store-v4; ``io_ops.raw_fill``)

    def schedule_raw_fill(self, path: str) -> None:
        """Queue ``path``'s raw fill on the background lane, once its data was saved to the disk cache
        (Q19.10, Q22.1): only in store-v4, never offline, quitting, or for a Don't cache folder; one per
        folder (``IOService`` drops a second; one running is filled again when it ends)."""
        options = store_options()
        if (not options or options.get("offline") or self.quitting or self.service.closed
                or os.path.basename(os.path.normpath(str(options["directory"]))) != STORE_V4_DIRNAME
                or self.folder_prefs(path).get("no_cache")):
            return
        owner = RAW_FILL_OWNER + path
        if owner in self._raw_fills:
            self._raw_fill_again.add(path)
            return
        if self.service.submit(owner, 0, path, "raw_fill", {"cache": options},
                               timeout=self.service.NO_PROGRESS_TIMEOUT):
            self._raw_fills.add(owner)

    def _on_raw_fill_event(self, producer: IORequest, event: dict[str, Any]) -> None:
        kind, path = event["kind"], producer.path
        if kind == "raw_overwritten":
            self._raw_overwritten(path, event)
        elif kind == "raw_fill_done":
            self._note_usage(event.get("usage"), event.get("usage_seq"))
            if "next_deadline" in event:
                self._schedule_sweep(event["next_deadline"])
            if event["more"]:
                self._raw_fill_again.add(path)  # (It yielded: the rest at the back of the lane.)
            if event["reason"] and event["reason"] not in ("store_v3",):
                logging.info("Raw pulse caching %s: %s", path, event["reason"])
        elif kind == "error":
            logging.warning("Raw pulse caching %s: %s", path, event.get("message", ""))
        if kind in ("done", "error", "cancelled"):
            self._raw_fills.discard(producer.owner)
            if path in self._raw_fill_again and kind == "done":
                self._raw_fill_again.discard(path)
                QTimer.singleShot(0, lambda: self.schedule_raw_fill(path))
            else:
                self._raw_fill_again.discard(path)

    def _note_legacy(self, legacy: object) -> None:
        """store-v3's state as store-v4 said it (``legacyChanged``: the question, Settings › Cache)."""
        found = dict(legacy) if isinstance(legacy, dict) else None
        if found != self.legacy:
            self.legacy = found
            self.legacyChanged.emit()

    def _note_kept(self, kept: object) -> None:
        """The stores set aside whole because their records were lost (``store_aside``): said once each."""
        found = [dict(store) for store in kept] if isinstance(kept, list) else self.kept_stores
        if found != self.kept_stores:
            self.kept_stores = found
            self.keptStoresChanged.emit()

    def _raw_overwritten(self, path: str, event: Mapping[str, Any]) -> None:
        """Q28.6: a raw file overwritten in place since store-v4 cached it (it only happens when the TDC is
        misconfigured, Q22.5): said once per shot per session, by a notification, a log warning and its
        folder's Folder details line (``raw_overwrites``). Live goes on."""
        shot = int(event["shot"])
        seen = self.raw_overwrites.setdefault(path, {})
        if shot in seen:
            return
        seen[shot] = {"raw_name": str(event["raw_name"]), "old": list(event["old"]), "new": list(event["new"]),
                      "at": time.time()}
        message = (f"Raw file {event['raw_name']} in {os.path.basename(os.path.normpath(path)) or path} was overwritten "
                   "since HeLab cached it: it is read again. The TDC may be misconfigured.")
        logging.warning("%s (%s)", message, path)
        from helab.utils import events
        events.notify(events.RAW_OVERWRITTEN, message, title="HeLab: raw file overwritten",
                      key=(events.RAW_OVERWRITTEN, path, shot), desktop=True, path=path, shot=shot)
        self.rawOverwritten.emit(path)

    def folder_prefs(self, path: str) -> dict[str, Any]:
        """A folder's flags (never its parent's or subfolders'): no_cache, no_auto_load."""
        saved = self.prefs.get(path) or {}
        return {"no_cache": bool(saved.get("no_cache")), "no_auto_load": bool(saved.get("no_auto_load"))}

    def remember_prefs(self, path: str, prefs: object, *, known: bool = True, confirmed: bool = True) -> None:
        """Keep a folder's flags; a later choice (``set_at``) wins. ``known=False`` (a listing that
        found none) only fills in a folder this session knows nothing about. ``confirmed``: what
        the store said (not this session's unsaved choice)."""
        if not isinstance(prefs, dict):
            return
        if confirmed and prefs:
            saved = self._confirmed_prefs.get(path)
            if saved is None or float(saved.get("set_at", 0)) <= float(prefs.get("set_at", 0)):
                self._confirmed_prefs[path] = dict(prefs)
        current = self.prefs.get(path)
        if not prefs:
            if current is not None and not known:
                return
            prefs = {"no_cache": False, "no_auto_load": False, "set_at": 0.0}
        elif current is not None and float(current.get("set_at", 0)) > float(prefs.get("set_at", 0)):
            return
        before = self.folder_prefs(path)
        self.prefs[path] = dict(prefs)
        self.prefs.move_to_end(path)
        while len(self.prefs) > self.MAX_ENTRIES:
            self.prefs.popitem(last=False)
        if self.folder_prefs(path) != before:
            self.folderPrefsChanged.emit(path)

    def write_beside(self, path: str) -> bool:
        """Whether HeLab's TXY for ``path`` go beside its raw files (Q9.7), as the store last said
        (off until a ``convert_prefs`` answer says otherwise). The converter's helper checks the
        store again before writing there."""
        return bool((self.convert_prefs.get(path) or {}).get("write_beside"))

    def read_convert_prefs(self, path: str) -> str:
        """Ask the store for a folder's converter flags (answered by ``convert_prefs`` through
        ``cacheAdminResult``, and ``folderPrefsChanged`` if they changed); the job's owner, or ""."""
        return self.cache_admin("convert_prefs", path=path, verified_volumes=self.verified_volumes())

    def set_write_beside(self, path: str, on: bool) -> str:
        """The user's choice to write ``path``'s TXY beside its raw files: saved by a helper, then
        shown (``folderPrefsChanged``); the job's owner, or "" (the disk cache off: a folder needs a
        data root for it, so there is no session-only choice)."""
        if self.quitting:
            return ""
        return self.cache_admin("convert_prefs", path=path, write_beside=on, set_at=time.time(),
                                verified_volumes=self.verified_volumes())

    def _remember_convert_prefs(self, path: str, prefs: object) -> None:
        if not isinstance(prefs, dict):
            return
        current = self.convert_prefs.get(path)
        if current is not None and float(current.get("set_at", 0)) > float(prefs.get("set_at", 0)):
            return
        before = self.write_beside(path)
        self.convert_prefs[path] = dict(prefs)
        self.convert_prefs.move_to_end(path)
        while len(self.convert_prefs) > self.MAX_ENTRIES:
            self.convert_prefs.popitem(last=False)
        if self.write_beside(path) != before:
            self.folderPrefsChanged.emit(path)

    def auto_convert_profile(self, path: str) -> DetectorProfile:
        """The profile Live's Auto-convert converts ``path`` with: the one its Live line's offer set this session
        (``convert_with``, Q~2.2), else Settings' conversion profile. Memory only."""
        return self.taken_convert_with(path) or self.convert_profile()

    def taken_convert_with(self, path: str) -> DetectorProfile | None:
        """Live's offer as taken for ``path`` this session, while the folder's list is still that one profile
        (TP-7: a list changed since drops it). Memory only."""
        from helab.convert.profile import file_tag
        key = self.key(path)
        chosen = self.convert_with.get(key)
        if chosen is None:
            return None
        if txy_sources.resolve(self.folder_list(path), self.convert_profile_tag()) != (file_tag(chosen),):
            del self.convert_with[key]
            return None
        return chosen

    def auto_convert_offer(self, path: str) -> DetectorProfile | None:
        """The profile Live's line offers to convert ``path`` with (Q~2.2): its TXY list's one entry, when that
        is a HeLab profile Auto-convert doesn't convert with now and HeLab knows it; else None. A list of
        several entries falls back to the conversion profile's TXY (Q~2.1), so it offers nothing."""
        entries = txy_sources.resolve(self.folder_list(path), self.convert_profile_tag())
        if len(entries) != 1 or entries[0] == txy_sources.EXTERNAL:
            return None
        from helab.convert.profile import file_tag
        if file_tag(self.auto_convert_profile(path)) == entries[0]:
            return None
        return self.profile_by_tag(entries[0])

    def set_convert_with(self, path: str, profile: DetectorProfile | None) -> None:
        """Live's offer taken (``profile``) or undone (None): this session's Auto-convert profile for ``path``."""
        if profile is None:
            self.convert_with.pop(self.key(path), None)
        else:
            self.convert_with[self.key(path)] = profile

    def profile_by_tag(self, tag: str) -> DetectorProfile | None:
        """The conversion profile, a built-in or a user profile whose TXY carry ``tag`` (``file_tag``). Memory
        only: the user's as a load last read them (``_profile_for_tag``); a Live line renders with it."""
        from helab.convert.profile import BUILTIN_PROFILES, file_tag
        for profile in (self.convert_profile(), *BUILTIN_PROFILES.values()):
            if file_tag(profile) == tag:
                return profile
        return self._user_profile_objects.get(tag)

    def converting_with(self, path: str, profile: DetectorProfile | None = None) -> str:
        """The name of the profile a conversion of ``path`` running now converts with ("" for none); with
        ``profile``, only when it isn't that very profile (its whole definition, as ``convert`` compares: TP-11).
        One conversion per folder (a second asker joins it), so another profile's waits for it (TP-5). Memory only."""
        job = self.jobs.get(job_key("convert", self.key(path)))
        running = job.payload.get("profile") if job is not None else None
        if not isinstance(running, Mapping) or profile is not None and running == profile.to_dict():
            return ""
        return str(running.get("name") or "?")

    def convert(self, owner: str, path: str, *, destination: str | None = None, beside: bool | None = None,
                profile_used: DetectorProfile | None = None, retry_unreadable_since: float | None = None) -> bool:
        """Convert ``path``'s settled raw files to HeLab's TXY (``io_ops.convert``; the helper's
        background lane, pausable, refused while working offline: answered ``offline``). Sends
        the folder's last conversion's lists back (``seen``, ``done``, ``kept``, ``skip``; ``seen``
        is ``[]`` for its first this session, which only records), so done shots aren't checked
        again and a file is taken as finished only after two conversions saw it unchanged. One
        conversion per folder at a time (a second asker joins it). Whether it was accepted.
        ``destination`` (``cache`` or ``temp``) overrides the setting and ``beside`` the folder's flag as this
        memory knows it, for this conversion (A39.5: Folder details' offer; Q38.1: the user's choice after a
        refused beside write); None: as set. The helper still writes beside only while the store's flag is on.
        ``profile_used``: the profile to convert with (None: Settings'; ``auto_convert_profile``'s seam).
        ``retry_unreadable_since`` (wall time; the asker's start): files found unreadable before it are tried again,
        not skipped, so a lock (a writer's, an antivirus's) never loses a shot for good; None: skipped while
        unchanged."""
        from helab.utils import constants
        from helab.utils.settings_store import app_settings
        path = self.key(path)
        settings = app_settings()
        # (Settings → TXY converter, following its Save, unless another is asked for.)
        profile = (profile_used or self.convert_profile()).to_dict()
        running = self.jobs.get(job_key("convert", path))
        if running is not None and running.payload.get("profile") != profile:
            return False  # (Another profile's conversion runs: never joined, TP-5; the asker waits or says so.)
        payload: dict[str, Any] = {"path": path, "profile": profile,
                                   "backend": constants.read_convert_backend(settings), "temps": constants.DIR_TEMPS,
                                   "cache": store_options(),
                                   # (The setting, cache or temp: ``destination``, since every helper's
                                   # ``output`` is its private folder, set by IOService.)
                                   "destination": destination or constants.read_convert_output(settings),
                                   "beside": self.write_beside(path) if beside is None else beside,
                                   "seen": []}
        lists = self.convert_lists.get(path)
        if lists is not None:
            if lists["profile"] == profile:
                payload["seen"] = lists["waiting"]
                payload["done"], payload["kept"] = lists["current"], lists["kept"]
                # Unconvertible under these settings only: a shot refused for its TXY's path length, or
                # failed under a backend, is tried again once the user changes where TXY go or the backend
                # (convert-2: the refusal's advice can be acted on this session).
                if lists.get("where") == self._convert_where(payload):
                    unreadable = self.convert_unreadable.get(path, {})
                    payload["skip"] = [entry for entry in lists["unconvertible"] if retry_unreadable_since is None
                                       or unreadable.get(str(entry[0]), math.inf) >= retry_unreadable_since]
            else:
                # Another profile's current and unconvertible shots, and why a file looked unfinished (its
                # trigger channel), aren't this one's: checked again. When each waiting file was seen, with its
                # size and date, still holds (the two looks, the damaged clock): its reason goes.
                payload["seen"] = [[*entry[:3], "", "", *entry[5:6]] for entry in lists["waiting"]]
        return self.submit(owner, 0, path, "convert", payload)

    @staticmethod
    def _convert_where(payload: Mapping[str, Any]) -> dict[str, Any]:
        """What besides the profile decides whether a shot converts: the backend and where its TXY go."""
        cache = payload.get("cache")
        return {"backend": payload.get("backend"), "destination": payload.get("destination"),
                "beside": bool(payload.get("beside")), "temps": payload.get("temps"),
                "cache": cache.get("directory") if isinstance(cache, Mapping) else None}

    def _remember_convert(self, job: SharedJob, event: dict[str, Any]) -> None:
        """A conversion's lists, for the folder's next one (``convert``)."""
        lists: dict[str, Any] = {key: [list(entry) for entry in event.get(key) or ()]
                                 for key in ("current", "waiting", "unconvertible", "kept")}
        lists["profile"] = job.payload.get("profile")
        lists["where"] = self._convert_where(job.payload)
        self.convert_lists[job.path] = lists
        self.convert_lists.move_to_end(job.path)
        while len(self.convert_lists) > self.MAX_SNAPSHOTS:
            self.convert_lists.popitem(last=False)
        names = {str(entry[0]) for entry in lists["unconvertible"]}
        reasons = {name: why for name, why in self.convert_reasons.pop(job.path, {}).items() if name in names}
        if reasons:
            self.convert_reasons[job.path] = reasons
            while len(self.convert_reasons) > self.MAX_SNAPSHOTS:
                self.convert_reasons.popitem(last=False)
        unreadable = {name: at for name, at in self.convert_unreadable.pop(job.path, {}).items() if name in names}
        if unreadable:
            self.convert_unreadable[job.path] = unreadable
            while len(self.convert_unreadable) > self.MAX_SNAPSHOTS:
                self.convert_unreadable.popitem(last=False)

    def set_folder_prefs(self, path: str, *, no_cache: bool, no_auto_load: bool, remove_cached: bool = False,
                         owner: str = "") -> bool:
        """The user's choice for one folder: shown at once, then saved by a helper; ``remove_cached``: once
        it is saved, the folder's cached data goes as a Clear does (looked for in the folder first). If
        saving fails, the saved state is shown again and ``folderPrefsFailed`` says why. Session-only when
        the disk cache is off. Refused while quitting, like the constants."""
        if self.quitting:
            self.folderPrefsFailed.emit(path, QUITTING, owner)
            return False
        set_at = time.time()
        self.remember_prefs(path, {"no_cache": no_cache, "no_auto_load": no_auto_load, "set_at": set_at},
                            confirmed=False)
        if not store_options():
            return True
        job = self.cache_admin("prefs", path=path, no_cache=no_cache, no_auto_load=no_auto_load,
                               set_at=set_at)
        if not job:
            self._prefs_not_saved(path, set_at, "HeLab's work queue is full", owner)
            return False
        self._pref_writes[job] = (path, set_at, owner)
        if remove_cached and no_cache:
            self._pref_clears[job] = path, set_at
        return True

    def _prefs_not_saved(self, path: str, set_at: float, message: str, owner: str) -> None:
        current = self.prefs.get(path)
        if current is not None and float(current.get("set_at", 0)) == set_at:
            # Still this choice (not a newer one): show what the store last confirmed again.
            saved = self._confirmed_prefs.get(path)
            if saved is None:
                del self.prefs[path]
            else:
                self.prefs[path] = dict(saved)
            self.folderPrefsChanged.emit(path)
        self.folderPrefsFailed.emit(path, message, owner)

    # Constants (F0b; helab/analysis/constant_layers.py). Memory only: runs resolve from these.

    def set_lab_constants(self, values: object) -> None:
        """The lab's values (Settings → Lab parameters), as saved; plots hear of a change."""
        cleaned = clean_layer(values)
        if cleaned != self.lab_constants:
            self.lab_constants = cleaned
            self.constantsChanged.emit("")

    def folder_constants(self, path: str) -> dict[str, float]:
        """The values this folder sets itself (never its parent's)."""
        record = self.folder_constant_records.get(path) or {}
        return clean_layer(record.get("values"))

    def constants_root(self, path: str) -> str | None:
        """The folder inheritance stops at: the data root seen at or above ``path``, else None (the top)."""
        root = self.root_of(path)
        return root[0] if root is not None else None

    def inherited_constants(self, path: str) -> dict[str, tuple[float, str]]:
        """Each constant some folder at or above ``path`` sets, with the nearest such folder: the
        folder's own values, else its parent's, and so on up to its data root (inclusive; the
        top of the drive for a folder without one). From memory only."""
        found: dict[str, tuple[float, str]] = {}
        stop = self.constants_root(path)
        folder, previous = path, ""
        while folder and folder != previous:
            for key, value in self.folder_constants(folder).items():
                found.setdefault(key, (value, folder))
            if folder == stop:
                break
            folder, previous = os.path.dirname(folder), folder
        return found

    def effective_folder_constants(self, path: str) -> dict[str, float]:
        """The folder layer a run on ``path`` uses: ``inherited_constants``' values (``folder_layer``:
        a fall time set above the folder that sets the fall distance is derived instead)."""
        return folder_layer(self.inherited_constants(path))

    def constants_session_only(self, path: str) -> str:
        """Why this folder's constants last only this session ("" if a helper saves them)."""
        if not store_options():
            return "the disk cache is off for this session"
        if self.no_root(path) is not None:
            return "no .helab-root found here or above"
        if self.pending_root(path) is not None:
            return "this .helab-root is also at another location: answer Review… first"
        if path in self._constants_save_failed:
            return f"couldn't be saved ({self._constants_save_failed[path]})"
        return self.constants_unsaved.get(path, "")

    def remember_constants(self, path: str, record: object, *, known: bool = True,
                           confirmed: bool = True) -> None:
        """Keep a folder's own constants; a later choice (``set_at``) wins. ``known=False`` (a
        listing that found none saved) only fills in a folder this session knows nothing about.
        ``confirmed``: what the store said (not this session's unsaved choice)."""
        if not isinstance(record, dict):
            return
        given: dict[str, Any] = {}
        if record:
            try:
                set_at = float(record.get("set_at") or 0.0)
            except (TypeError, ValueError):
                return
            given = {"values": clean_layer(record.get("values")), "set_at": set_at}
        if confirmed and given:
            saved = self._confirmed_constants.get(path)
            if saved is None or float(saved["set_at"]) <= given["set_at"]:
                self._confirmed_constants[path] = dict(given)
        current = self.folder_constant_records.get(path)
        if not given:
            # None set: nothing to keep (most folders; no record per listed folder). ``known``
            # (the store's answer) forgets what this session held instead.
            if current is None or not known:
                return
            before = self.folder_constants(path)
            del self.folder_constant_records[path]
            if before:
                self.constantsChanged.emit(path)
            return
        elif current is not None and float(current.get("set_at", 0)) > given["set_at"]:
            return
        before = self.folder_constants(path)
        self.folder_constant_records[path] = given
        self.folder_constant_records.move_to_end(path)
        while len(self.folder_constant_records) > self.MAX_ENTRIES:
            # Folders that set nothing go first: a value set is never forgotten while HeLab runs.
            empty = next((folder for folder, kept in self.folder_constant_records.items() if not kept["values"]), None)
            if empty is None:
                break
            del self.folder_constant_records[empty]
        if self.folder_constants(path) != before:
            self.constantsChanged.emit(path)

    def set_folder_constants(self, path: str, values: dict[str, float], *, owner: str = "") -> bool:
        """The user's constants for one folder (all it sets; a key left out goes back to inheriting):
        shown at once, then saved by a helper. If saving fails, the saved ones show again and
        ``folderConstantsFailed`` says why. Kept for the session only when the folder has no disk
        cache (``constants_session_only``). Refused while quitting (no new folder work then)."""
        if self.quitting:
            self.folderConstantsFailed.emit(path, QUITTING, owner)
            return False
        set_at = time.time()
        self.remember_constants(path, {"values": clean_layer(values), "set_at": set_at}, confirmed=False)
        self._constants_save_failed.pop(path, None)  # The user's choice is tried now.
        if self.constants_session_only(path):
            self._session_constants.add(path)
            return True
        self._session_constants.discard(path)
        job = self.cache_admin("constants", path=path, values=self.folder_constants(path), set_at=set_at,
                               verified_volumes=self.verified_volumes())
        if not job:
            self._constants_not_saved(path, set_at, "HeLab's work queue is full", owner)
            return False
        self._constant_writes[job] = (path, set_at, owner)
        return True

    def _constants_roots_decided(self, paths: list[str]) -> None:
        for path in paths:
            self._constants_roots_moved(str(path))

    def _constants_roots_moved(self, path: str) -> None:
        """A data root at ``path`` was found, changed or decided ("": any, e.g. volumes verified):
        a helper's earlier "no data root" answer at or below it is stale, plots below it may
        inherit differently (``constantsChanged``), and values this session held in RAM only
        are saved now where the folder has a disk cache (proposed: the choice was the user's)."""
        def below(folder: str) -> bool:
            return not path or folder == path or folder.startswith(path.rstrip("/\\") + os.sep)
        # Only "no data root" and "volume not verified" answers: an unsupported mount stays one
        # whatever roots are found.
        for folder in [folder for folder, reason in self.constants_unsaved.items()
                       if below(folder) and reason in (NO_ROOT_CONSTANTS, UNVERIFIED_CONSTANTS)]:
            del self.constants_unsaved[folder]
        if path:
            self.constantsChanged.emit(path)
        if self.quitting or self.service.closed:
            return  # No new folder work while quitting.
        for folder in sorted(self._session_constants):
            failed = self._constants_save_failed.pop(folder, None)  # Tried again now.
            if self.constants_session_only(folder):
                if failed is not None:
                    self._constants_save_failed[folder] = failed
                continue
            self._session_constants.discard(folder)
            record = self.folder_constant_records.get(folder) or {}
            set_at = float(record.get("set_at") or time.time())
            job = self.cache_admin("constants", path=folder, values=self.folder_constants(folder), set_at=set_at,
                                   verified_volumes=self.verified_volumes())
            if job:
                self._constant_writes[job] = (folder, set_at, AUTOMATIC_SAVE)
            else:
                self._automatic_save_failed(folder, "HeLab's work queue is full")

    def _root_constants_gone(self, path: str) -> None:
        """The data root at ``path`` changed identity or went (called before ``data_roots``
        changes): what the old root's store said about the folders it holds no longer applies,
        so the next listing's answer (none: no record) stands, whatever its ``set_at``. Folders
        inside a nested root below ``path`` keep theirs (their root is unchanged), and so do
        this session's unsaved choices (RAM only, or a write still running): the user's."""
        writing = {write[0] for write in self._constant_writes.values()}
        for folder in [folder for folder in self._confirmed_constants if self._root_holds(path, folder)]:
            del self._confirmed_constants[folder]
        for folder in [folder for folder in self.folder_constant_records if self._root_holds(path, folder)
                       and folder not in self._session_constants and folder not in writing]:
            before = self.folder_constants(folder)
            del self.folder_constant_records[folder]
            if before:
                self.constantsChanged.emit(folder)

    def _root_prefs_gone(self, path: str) -> None:
        """Beside :meth:`_root_constants_gone` (cache-1): the old root's folder flags (Don't cache, Don't
        auto-load), converter flags (``write_beside``) and store-v4 folder choices (cache policy, TXY source:
        A47-1) no longer apply to the folders it held (not those inside a nested root below), so the next
        listing's answer under the new identity stands; a flag or choice write still running (this session's
        choice) keeps its folder's."""
        writing = {write[0] for write in self._pref_writes.values()}
        changed: set[str] = set()
        for folder in [folder for folder in self.prefs if self._root_holds(path, folder) and folder not in writing]:
            before = self.folder_prefs(folder)
            del self.prefs[folder]
            self._confirmed_prefs.pop(folder, None)
            if self.folder_prefs(folder) != before:
                changed.add(folder)
        for folder in [folder for folder in self.convert_prefs if self._root_holds(path, folder)]:
            if self.write_beside(folder):
                changed.add(folder)
            del self.convert_prefs[folder]
        choosing = set(self._choice_writes.values())
        for folder in [folder for folder in self.folder_choices
                       if self._root_holds(path, folder) and folder not in choosing]:
            del self.folder_choices[folder]
            changed.add(folder)
        for folder in sorted(changed):
            self.folderPrefsChanged.emit(folder)

    def _root_results_gone(self, path: str) -> None:
        """Beside :meth:`_root_constants_gone`: the old root's saved-result counts no longer apply to
        the folders it held (not those inside a nested root below), until a listing measures them."""
        gone = [folder for folder in self.result_counts if self._root_holds(path, folder)]
        for folder in gone:
            del self.result_counts[folder]
        if gone:
            self.resultCountsChanged.emit(gone)

    def _root_holds(self, path: str, folder: str) -> bool:
        """Whether the data root at ``path`` holds ``folder``: at or below it, not inside a nested root."""
        prefix = path.rstrip("/\\") + os.sep
        if folder != path and not folder.startswith(prefix):
            return False
        nearest = self.root_of(folder)
        return nearest is None or not nearest[0].startswith(prefix)

    def _automatic_save_failed(self, folder: str, message: str) -> None:
        """An automatic save of session-only values failed: they stay in RAM (still "RAM only",
        saying why) and are tried again at the next root change; no tab asked, so it is logged."""
        logging.warning("Folder constants of %s not saved: %s; kept for this session", folder, message)
        self._session_constants.add(folder)
        self._constants_save_failed[folder] = message
        self.constantsChanged.emit(folder)

    def _constants_not_saved(self, path: str, set_at: float, message: str, owner: str) -> None:
        current = self.folder_constant_records.get(path)
        if current is not None and float(current.get("set_at", 0)) == set_at:
            # Still this choice (not a newer one): show what the store last confirmed again.
            saved = self._confirmed_constants.get(path)
            before = self.folder_constants(path)
            if saved is None:
                del self.folder_constant_records[path]
            else:
                self.folder_constant_records[path] = dict(saved)
            if self.folder_constants(path) != before:
                self.constantsChanged.emit(path)
        self.folderConstantsFailed.emit(path, message, owner)

    def _remember_constant_folders(self, folders: object, *, known: bool) -> None:
        if isinstance(folders, dict):
            for folder, record in folders.items():
                self.remember_constants(str(folder), record, known=known)

    # The disk cache store answers come from: one identity for presets and saved results.

    def store_answer(self, store: object) -> bool:
        """Whether an answer from the store ``store`` (its ``store_id``) counts. The one rule for
        every answer naming a store, presets and saved results alike (presets reads and writes,
        result reads and saves, Make room for a result, inventories, saved-result counts, the disk
        usage any helper measures), checked before anything in the answer is used: **the cache
        folder decides** which store is in use, never a clock or a counter.

        - The store in use is the first one an answer names, then whatever the cache folder holds
          when an identity probe opens it.
        - An answer naming another store disagrees: one identity probe (``cache_admin identity``,
          local lane) asks the folder which store is there. It is sent after that answer arrived,
          so it opens the folder after both stores were seen.
        - While the probe is out, nothing claims anything: every answer naming a store, whichever,
          waits for it with its job's later events (``_waits_for_folder``); measurements (counts,
          usage) count for nothing; writes wait (``_probe_held``: result saves, Make room for a
          result, presets reads and writes; quitting waits for them). So nothing reads or writes
          again until the folder has answered.
        - The probe's store is the store in use. If it isn't the one before, both features drop the
          old one's state together (``_store_changed``): presets start afresh as at startup (what it
          said goes; the new store's names are unknown until read; this session's unsaved changes
          stay and are written there; ``presetsChanged``), and saved results drop plots' "saved in
          disk cache", the folders' counts, the results waiting there and the disk usage. Then the
          answers that waited are replayed in order: the folder's store's count, the others are
          stale (a stale presets read is asked again). Then the held writes go, and the store's
          waiting results are asked for again (an inventory).
        - A store other than the probe's named while it was out is probed again once it answers: a
          replacement meanwhile only starts another probe, so it converges.
        - A probe that fails, or can't be asked, leaves the folder's store unknown (one transition,
          ``_store_not_confirmed``). Until a probe succeeds, no answer counts, the store in use's
          included: what waited is stale, held writes end not saved, owed preset changes stay in
          RAM and are said not saved ("Saved presets can't be read: …"), and nothing is asked again
          by itself, so quitting waits for none of it. The next presets or result answer naming a
          store, whichever (a deliberate read: the Presets menu, a plot's settings page, the presets
          window; a plot's lookup), asks the folder again: one probe at a time, never a chain.
          Measurements (counts, usage) never ask. Only a successful probe ends it: the store in use
          again is a recovery (what waited counts, owed changes are written), another store the
          change of store above.
        - Held writes keep their owner (``HeldWrite``): ``cancel`` of it ends one cancelled, and
          shutdown ends them all before the service cancels the probe, whose end then launches
          nothing.
        - Writes name their store, and the helper writes nothing in another: a result save the
          store its guard was taken in (``ResultGuard.store``), Make room for a result the store it
          waits in, a presets write the store whose names were read.
        - Inventories are ordered against inventories of the same store only.
        - An answer naming no store (a folder without a disk cache) says nothing of one: True. A
          cache move keeps the store (its target must be empty or new, and a rename or a verified
          copy keeps ``store_id``), so nothing changes."""
        if not isinstance(store, str) or not store:
            return True
        if self._probe_owner:
            if store != self._store:
                self._probe_seen.add(store)
            return False
        if self._store_unknown:
            return False  # (Nothing counts, the store in use's included, until a probe succeeds.)
        if self._replaying:
            return store == self._store  # (Waited for the probe, which opened the folder after it.)
        if not self._store:
            self._store = store
            self._store_changed(replaced=False)
            return True
        if store == self._store:
            return True
        logging.info("Disk cache: an answer came from store %s, not %s in use: asking the cache folder", store,
                     self._store)
        self._probe()
        return False

    def _waits_for_folder(self, producer: IORequest, event: dict[str, Any]) -> bool:
        """An answer naming a store other than the one in use, or any answer naming a store while
        an identity probe is out, waits for the folder's answer (``store_answer``), and so do its
        job's later events, in order. True: it waits."""
        if producer.owner == self._probe_owner or self._replaying:
            return False
        store = event["inventory"].get("store_id") if event["kind"] == "inventory" else event.get("store")
        store = store if isinstance(store, str) else ""
        if not self._probe_owner:
            if not (store and ((self._store and store != self._store) or self._store_unknown)):
                return False
            logging.info("Disk cache: an answer came from store %s (%s in use%s): asking the cache folder", store,
                         self._store, ", unconfirmed" if self._store_unknown else "")
            self._probe()
            if not self._probe_owner:
                return False  # (Couldn't ask: judged now, as from another store.)
        elif store and store != self._store:
            self._probe_seen.add(store)
        elif not store and producer.owner not in self._probe_waiting_owners:
            return False
        self._probe_waiting.append((producer, event))
        self._probe_waiting_owners.add(producer.owner)
        return True

    def _answered_from(self, event: Mapping[str, Any]) -> bool:
        """``store_answer`` for an event naming its store (``store``)."""
        return self.store_answer(event.get("store"))

    def _probe(self) -> None:
        """Ask the cache folder which store it holds (``store_answer``); one probe at a time."""
        if self._probe_owner or self.service.closed or self._closing:
            return
        self._probe_owner = self.cache_admin("identity")
        if self._probe_owner:
            self._probe_seen.clear()
            self.quitSavesChanged.emit()
            return
        # Not asked: as a failed probe (nothing waited and nothing is held, since none was out).
        self._store_not_confirmed("HeLab's work queue is full")
        self._presets_settle()
        self.quitSavesChanged.emit()
        self.presetsChanged.emit()

    def _probe_answered(self, store: str, why: str = "") -> None:
        """The cache folder holds ``store`` (after an unknown store: a recovery if it is the one in
        use), or (""), the probe failed (``why``): ``_store_not_confirmed``. Then the answers that
        waited are judged, and held writes go (or ended already)."""
        self._probe_owner = ""
        recovered = bool(store) and bool(self._store_unknown)
        seen, self._probe_seen = self._probe_seen, set()
        if self._closing or self.service.closed:
            # Shutting down: nothing waits for an answer any more, and nothing is launched.
            self._probe_waiting.clear()
            self._probe_waiting_owners.clear()
            self._drop_held(None, {"kind": "cancelled"})
            return
        if not store:
            self._store_not_confirmed(why or "no answer")
        else:
            self._store_unknown = ""  # (The same store: a recovery; owed changes are written below.)
        if store and store != self._store:
            old, self._store = self._store, store
            logging.info("Disk cache: the cache folder holds store %s now (was %s): its saved results and "
                         "presets are read afresh", store, old or "none")
            self._store_changed(replaced=bool(old))
        # The answers that waited: those of the folder's store count, the others are stale (the
        # folder was opened after they arrived), in the order they came.
        waiting, self._probe_waiting = self._probe_waiting, []
        self._probe_waiting_owners.clear()
        self._replaying = True
        try:
            for producer, event in waiting:
                self._on_event(producer, event)
        finally:
            self._replaying = False
        if store:
            held, self._probe_held = self._probe_held, []
            for write in held:
                if not self.service.submit(write.owner, 0, write.path, write.operation, write.payload,
                                           priority=True, blob=write.blob):
                    self.service.resultReady.emit(write.request(), {"kind": "error",
                                                                    "message": "HeLab's work queue is full"})
            # The store's waiting results and usage: answers dropped while the probe was out may
            # have named some.
            self.restore_pending()
        if recovered:
            # The folder's store is known again: its note goes (a real error reading presets stays).
            if self.presets_error.startswith(STORE_NOT_CONFIRMED):
                self.presets_error = ""
            if self._presets_unread.startswith(STORE_NOT_CONFIRMED):
                self._presets_unread = ""
            if any(not self._preset_carried(key) for key in self.presets_unsaved):
                self._presets_again = True  # Changes owed while the store was unknown: written now.
        if self._presets_again:
            self._presets_again = False
            if store:
                self._read_presets()
        self._presets_settle()
        self.quitSavesChanged.emit()
        self.presetsChanged.emit()
        if store and any(other != self._store for other in seen):
            self._probe()

    def _store_not_confirmed(self, why: str) -> None:
        """The one failure transition (a probe failed, or couldn't be asked): the cache folder's store
        is unknown. Until a probe succeeds no answer counts, the store in use's included; held writes
        end not saved; presets are as when the store can't be read: owed changes stay in RAM and are
        said not saved (written by the next read that reaches the store), and nothing is asked again
        by itself."""
        self._store_unknown = why
        message = f"{STORE_NOT_CONFIRMED} ({why})"
        logging.warning("Disk cache: which store the cache folder holds couldn't be confirmed (%s): no answer is "
                        "taken and nothing is saved until it is asked again", why)
        self._drop_held(None, {"kind": "error", "message": message})
        self.presets_error = message
        if not self.presets_read:
            self._presets_unread = message
        for key, owed in self.presets_unsaved.items():
            if owed in ("", PRESETS_WAIT_READ) and not self._preset_carried(key):
                self._presets_failed[key] = f"couldn't be saved ({message})"

    def _store_changed(self, replaced: bool) -> None:
        """Another store is in use (``store_answer``): presets start afresh; if it ``replaced`` one,
        that store's saved results, waiting results and usage are gone from here too."""
        known = self.presets_read
        self._presets_fresh_start()
        if known:
            self.presetsChanged.emit()  # Its names are unknown now: views say so, and read when they open.
        if replaced:
            self._results_store_replaced(self._store)
            self._usage_seq, self.disk_usage = None, None
            self.update_auto_load_pause()
            self._inventory_started.clear()

    def _hold_or_submit(self, owner: str, path: str, operation: str, payload: dict[str, Any], *,
                        blob: bytes | None = None) -> bool:
        """Submit a write naming its store, or hold it while an identity probe is out (True: it will
        be submitted, or end as a helper's would: not saved, or cancelled)."""
        if not self._probe_owner:
            return self.service.submit(owner, 0, path, operation, payload, priority=True, blob=blob)
        self._probe_held.append(HeldWrite(owner, path, operation, payload, blob))
        return True

    def _drop_held(self, owner: str | None, end: dict[str, Any], operation: str | None = None,
                   path: str | None = None) -> None:
        """End held writes (of ``owner``, ``operation`` and ``path``; None: all) with ``end``, as
        their helper would have."""
        dropped = [write for write in self._probe_held if (owner is None or write.owner == owner)
                   and (operation is None or write.operation == operation) and (path is None or write.path == path)]
        self._probe_held = [write for write in self._probe_held if write not in dropped]
        for write in dropped:
            self.service.resultReady.emit(write.request(), end)

    # Presets (helab/views/plots/presets.py): the store's ``presets`` table, through helpers only.
    # Read at startup and whenever they could have changed (the Presets menu, a plot's settings
    # page or the presets window opening); the user's changes show at once and a helper writes
    # them. RAM only while the disk cache is off or its saved folder refused, saved once it's there.
    #
    # One rule keeps ``presets_unsaved`` right whatever order helpers answer in:
    # - RAM follows one store, the one in use (``store_answer``, shared with saved results: the cache
    #   folder decides). An answer from another store changes nothing. Another store becoming the
    #   one in use is a fresh start (``_presets_fresh_start``): what the last one said goes, its
    #   names are unknown until it sends its rows (``presets_read``), and this session's unsaved
    #   changes stay, to be checked against them. While an identity probe is out, reads and writes
    #   wait for it (``_presets_again``), so nothing re-reads a store the folder may not hold.
    # - A change is written only once the current store's names are known, and only to that store:
    #   each write names it, and a helper finding another store writes nothing. Until then it waits
    #   (PRESETS_WAIT_READ); a name the store turns out to hold is never replaced unasked
    #   (``presets_conflicts``).
    # - A change stays unsaved until the current store holds it or a later choice of that preset
    #   (its row with the change's ``set_at`` or a later one), whichever job's answer says so.
    # - When a job ends, a change it carried that is still unsaved, and no other job carries, is
    #   written again (to the current store) if the job's answer came from a replaced store, and a
    #   read asked for meanwhile is queued: before anyone hears of the job's end.
    # - A change is said not saved in one place only (``_presets_settle``): once the last preset job
    #   has ended and no read is asked for, a change still owed can't be saved now (why: the
    #   failure noted for it, or the read that failed). Until then it stays as it was.
    # So while a change is owed, quitting waits (``presets_saving``) until no preset job is in
    # flight and no read is asked for: no answer, in any order, can show it nothing to wait for
    # while work that would save it remains.

    def presets_session_only(self) -> str:
        """Why presets last only this session ("" if a helper saves them)."""
        if not store_options():
            return "the disk cache is off for this session"
        if cache_dir_refused():
            return "the saved cache folder isn't used this session"
        return ""

    def presets_known(self) -> bool:
        """Every saved preset's name is known here: the current store sent its rows, or there is
        none (RAM only). Until then, no list of presets is "all of them"."""
        return self.presets_read or bool(self.presets_session_only())

    def presets_note(self) -> str:
        """What the presets known here may lack: "" once the store's have been read."""
        session = self.presets_session_only()
        if session:
            return f"RAM only: {session}"
        if self.presets_error:
            return f"⚠ Saved presets can't be read: {self.presets_error}"
        return "" if self.presets_read else "Reading saved presets…"

    def preset_records(self, kind: str, scope: str | None = None) -> dict[tuple[str, str], str]:
        """The presets of ``kind`` (of ``scope`` only, if given) that aren't deleted: (scope, name) →
        their JSON record."""
        return {(key[1], key[2]): str(row["record"]) for key, row in self.presets.items()
                if key[0] == kind and (scope is None or key[1] == scope) and row["record"] is not None}

    def preset_unsaved(self, kind: str, scope: str, name: str) -> str:
        """Why this preset isn't in the store ("" if it is, or a helper is writing it)."""
        return self.presets_unsaved.get((kind, scope, name), "")

    def presets_saving(self) -> bool:
        """A change is owed (being written, or waiting for the store's names) while a preset job is
        in flight or a read is asked for: ``quit_saves`` waits for it. (An owed change is decided
        only once neither is left, ``_presets_settle``; a plain read with nothing owed isn't waited for.)"""
        return (bool(self._preset_jobs) or self._presets_again) and any(
            why in ("", PRESETS_WAIT_READ) for why in self.presets_unsaved.values())

    def read_presets(self) -> None:
        """Ask a helper for the store's presets (``presetsChanged`` when it answers), with the
        changes not saved yet once the store's names are known. One read at a time: asked
        meanwhile, it reads again after. Not while quitting."""
        if not self.quitting:
            self._read_presets()

    def _read_presets(self) -> None:
        if self.presets_session_only() or self.service.closed:
            return
        if self._probe_owner:
            self._presets_again = True  # After the cache folder has said which store it holds.
            return
        if any(not keys for keys in self._preset_jobs.values()):
            self._presets_again = True
            return
        if self.presets_read:
            self._write_presets([key for key in self.presets_unsaved if not self._preset_carried(key)])
        else:
            self.presets_unsaved.update(dict.fromkeys(self._presets_unknown, PRESETS_WAIT_READ))
            self._write_presets([])

    def set_presets(self, rows: Iterable[tuple[str, str, str, str | None]]) -> str:
        """The user's change to presets: (kind, scope, name, JSON record, or None to delete), all
        written together. Shown at once, then saved by a helper; "" or why it lasts only this
        session for now. Before the store's names are known, it waits for them (a name the store
        holds then is kept, and said: ``presets_conflicts``). Refused while quitting."""
        if self.quitting:
            return QUITTING
        now = time.time()
        keys: list[tuple[str, str, str]] = []
        for kind, scope, name, record in rows:
            key = (kind, scope, name)
            current = self.presets.get(key)
            # Newer than what this HeLab shows, even if another HeLab's clock is ahead.
            set_at = max(now, float(current["set_at"]) + 0.001) if current is not None else now
            self.presets[key] = {"record": record, "set_at": set_at}
            self.presets_conflicts.pop(key, None)
            keys.append(key)
        why = self.presets_session_only()
        if not self.presets_read:
            self._presets_unknown.update(keys)
        if why:
            self.presets_unsaved.update(dict.fromkeys(keys, why))
        elif not self.presets_read:
            self.presets_unsaved.update(dict.fromkeys(keys, PRESETS_WAIT_READ))
            self._read_presets()
            why = self.presets_unsaved.get(keys[0], "") if keys else ""
            self.quitSavesChanged.emit()
        elif not self._write_presets(keys):
            why = self.presets_unsaved.get(keys[0], "") if keys else ""
        self.presetsChanged.emit()
        return why

    def _write_presets(self, keys: list[tuple[str, str, str]]) -> bool:
        """Write these changes to the current store (its names known), then read it; none: a read."""
        keys = [key for key in keys if key in self.presets]
        if self._probe_owner:
            # Owed, written after the cache folder has said which store it holds (``_read_presets``).
            self.presets_unsaved.update(dict.fromkeys(keys, ""))
            self._presets_again = True
            if keys:
                self.quitSavesChanged.emit()
            return True
        rows = [{"kind": key[0], "scope": key[1], "name": key[2], **self.presets[key]} for key in keys]
        owner = self.cache_admin("presets", rows=rows, store=self._store)
        if not owner:
            full = "couldn't be saved (HeLab's work queue is full)"
            self.presets_unsaved.update(dict.fromkeys(keys, ""))  # Owed, and decided with the rest.
            self._presets_failed.update(dict.fromkeys(keys, full))
            if not self.presets_read:
                self._presets_failed.update(dict.fromkeys(self._presets_unknown, full))
            self._presets_settle()
            return False
        self.presets_unsaved.update(dict.fromkeys(keys, ""))
        for key in keys:
            self._presets_failed.pop(key, None)
        self._preset_jobs[owner] = {key: float(self.presets[key]["set_at"]) for key in keys}
        if keys:
            self.quitSavesChanged.emit()
        return True

    def _preset_carried(self, key: tuple[str, str, str]) -> bool:
        """A job in flight writes this preset's change as RAM holds it."""
        set_at = float(self.presets[key]["set_at"]) if key in self.presets else None
        return any(keys.get(key) == set_at for keys in self._preset_jobs.values())

    def _remember_preset(self, row: Mapping[str, Any]) -> tuple[str, str, str]:
        """A row the current store holds: shown unless RAM holds a later change, which it settles
        otherwise (the store has that change, or a later choice: another HeLab's)."""
        key = (str(row["kind"]), str(row["scope"]), str(row["name"]))
        record, set_at = row.get("record"), float(row["set_at"])
        current = self.presets.get(key)
        if current is None or float(current["set_at"]) <= set_at:
            self.presets[key] = {"record": None if record is None else str(record), "set_at": set_at}
            self.presets_unsaved.pop(key, None)
        return key

    def _presets_fresh_start(self) -> None:
        """Another store is in use (``store_answer``): as at a fresh start. Nothing the last one said
        holds, whatever its times, and this one's names aren't known until it sends its rows; this
        session's unsaved changes stay, to be checked against them and written."""
        for key in [key for key in self.presets if key not in self.presets_unsaved]:
            del self.presets[key]
        self.presets_conflicts.clear()
        self.presets_read = False
        self._presets_unknown.update(self.presets_unsaved)

    def _on_presets(self, producer: IORequest, event: Mapping[str, Any], in_use: bool) -> None:
        if not in_use:
            # It says nothing about the store in use (or the cache folder is being asked which that
            # is): its changes are written again, to that one, when the job ends, and its read is
            # asked again (after the folder has answered).
            self._presets_stale.add(producer.owner)
            if not self._preset_jobs.get(producer.owner) and not self._store_unknown:
                self._presets_again = True  # (A write is written again, and so read, when it ends.)
            return
        for row in event.get("saved") or ():
            self._remember_preset(row)
        if "rows" in event:
            stored = {(str(row["kind"]), str(row["scope"]), str(row["name"])): row for row in event["rows"] or ()}
            for key in sorted(self._presets_unknown):
                # Changed before the store's names were known: a preset saved under that name stays.
                found = stored.get(key)
                if found is not None and found.get("record") is not None:
                    self.presets[key] = {"record": str(found["record"]), "set_at": float(found["set_at"])}
                    self.presets_unsaved.pop(key, None)
                    self.presets_conflicts[key] = PRESET_FOUND
            for row in stored.values():
                self._remember_preset(row)
            self.presets_read, self.presets_error, self._presets_unread = True, "", ""
            waiting = [key for key in self._presets_unknown if key in self.presets_unsaved]
            self._presets_unknown.clear()
            if waiting:
                self._write_presets(waiting)
        else:
            self.presets_error = str(event.get("error") or "the disk cache could not be read")
            logging.warning("Presets could not be read: %s", self.presets_error)
            if not self.presets_read:
                self._presets_unread = self.presets_error  # (Said at ``_presets_settle``.)
        self.quitSavesChanged.emit()
        self.presetsChanged.emit()

    def _preset_job_ended(self, producer: IORequest, kind: str, event: Mapping[str, Any]) -> None:
        carried = self._preset_jobs.pop(producer.owner)
        stale = producer.owner in self._presets_stale
        self._presets_stale.discard(producer.owner)
        left = [key for key in carried if self.presets_unsaved.get(key) == "" and not self._preset_carried(key)]
        if stale and self._store_unknown:
            # Its store isn't known to be the folder's: not saved, and not written again by itself.
            message = f"{STORE_NOT_CONFIRMED} ({self._store_unknown})"
            self._presets_failed.update(dict.fromkeys(left, f"couldn't be saved ({message})"))
        elif stale:
            if left and self.presets_read:
                self._write_presets(left)
            elif left:
                self._presets_unknown.update(left)
                self.presets_unsaved.update(dict.fromkeys(left, PRESETS_WAIT_READ))
                self._read_presets()
        elif left or kind != "done":
            message = str(event.get("message") or "cancelled") if kind != "done" else "the disk cache didn't keep it"
            self._presets_failed.update(dict.fromkeys(left, f"couldn't be saved ({message})"))
            if kind != "done":
                self.presets_error = message  # (A job that writes reads after: it read nothing either.)
                if not self.presets_read:
                    self._presets_unread = message
            logging.warning("Presets: %s", message)
        if self._presets_again and not carried:
            self._presets_again = False
            self._read_presets()
        self._presets_settle()
        self.quitSavesChanged.emit()
        self.presetsChanged.emit()

    def _presets_settle(self) -> None:
        """No preset job in flight and none asked for: a change still owed (being written, or
        waiting for the names) can't be saved now. It says why, until the next read tries again."""
        if self._preset_jobs or self._presets_again:
            return
        for key, why in list(self.presets_unsaved.items()):
            if why == "" or why == PRESETS_WAIT_READ:
                unread = self._presets_unread or "no answer"
                self.presets_unsaved[key] = self._presets_failed.get(key) or (
                    f"not saved: the saved presets can't be read ({unread})" if not self.presets_read
                    else "couldn't be saved (the disk cache didn't keep it)")
        self._presets_failed.clear()
        self._presets_unread = ""

    def load_file(self, path: str) -> str:
        """The TXY file a running load of ``path`` is reading now ("" if none), from memory."""
        job = self.jobs.get(("load", self.key(path)))
        return job.current_file if job is not None else ""

    def load_note(self, producer: IORequest) -> tuple[list[str], str]:
        """For the I/O tooltip, from memory: the owners (tabs) a running load is for, and its
        progress, current file and time, e.g. "123 of 579 files (21%) · d_txy_forc123.txt · 1:23"."""
        job = self._producers.get(producer.owner)
        if job is None or job.operation != "load":
            return [], ""
        parts: list[str] = []
        progress = job.progress or {}
        total, checked = progress.get("total_files"), progress.get("checked_files")
        if isinstance(total, int) and isinstance(checked, int):
            parts.append(f"{checked:,} of {total:,} files ({checked / total:.0%})" if total else "no files")
        if job.current_file:
            parts.append(job.current_file)
        elapsed, remaining = job.clock.elapsed(), job.clock.remaining()
        if elapsed:
            parts.append(clock_text(elapsed) + (f", ~{clock_text(remaining)} left" if remaining else ""))
        return [request.owner for request in job.subscribers.values()], " · ".join(parts)

    def large_limits(self) -> dict[str, int]:
        """The large-folder thresholds sent with every load and cached read."""
        return large_folder.limits(self.max_data_bytes, self.total_ram, self.ram_limits)

    def set_ram_limits(self, limits: RamLimits) -> None:
        """Apply new RAM limits (Settings → Cache › RAM limits): the next load and cached read are sent the new
        thresholds; the plots' budget checks again when told (``RamBudget.check``)."""
        self.ram_limits = limits

    def large_estimate(self, path: str) -> int | None:
        """What loading ``path`` from its files would take in RAM, from memory only (no I/O):
        its saved summary's TXY size (the newer of this session's and the saved one); None
        if unknown. (A load whose cached dataset is larger doesn't unpack it.)"""
        snapshot = self.snapshots.get(path)
        newest: tuple[float, int] | None = None
        for status in (self.scan_summaries.get(path), snapshot.status if snapshot else None):
            files = status.get("files") if isinstance(status, dict) else None
            txy = files.get("txy") if isinstance(files, dict) else None
            if isinstance(txy, dict) and isinstance(txy.get("bytes"), int):
                assert isinstance(status, dict)
                at = status.get("scanned_at")
                measured = (float(at) if isinstance(at, (int, float)) else 0.0, int(txy["bytes"]))
                if newest is None or measured[0] >= newest[0]:
                    newest = measured
        return None if newest is None else newest[1]

    def cached_estimate(self, path: str) -> int | None:
        """What reading ``path``'s cached dataset would take in RAM (its TXY size); None if unknown."""
        cached = self.cache_status(path).info.get("txy_bytes")
        return cached if self.disk_cached(path) and isinstance(cached, int) else None

    def set_ram_budget(self, budget: int) -> list[Dataset]:
        """Apply a new RAM budget at once; the datasets it dropped from memory."""
        self.max_data_bytes = max(0, int(budget))
        return self._evict()

    def memory_usage(self) -> tuple[int, int, int]:
        """Loaded datasets in memory: (count, bytes, bytes shown in tabs)."""
        held = self._held()
        shown = {id(entry) for entry in self.pins.values()}
        total = sum(int(entry.metadata.get("bytes", 0)) for entry in held.values())
        pinned = sum(int(entry.metadata.get("bytes", 0)) for key, entry in held.items() if key in shown)
        return len(held), total, pinned

    def _held(self) -> dict[int, Dataset]:
        """Everything held in RAM, once each: tabs may still show datasets no longer in
        ``datasets`` (e.g. invalidated), and those count too."""
        return {id(entry): entry for entry in (*self.datasets.values(), *self.pins.values())}

    def _plot_buffers(self) -> Buffers:
        merged: Buffers = {}
        for user in list(self.ram_users):
            merged.update(user.ram_buffers())
        return merged

    def held_buffers(self) -> Buffers:
        """The memory the datasets held in RAM use (their arrays' buffers)."""
        merged: Buffers = {}
        for entry in self._held().values():
            merged.update(dataset_buffers(entry))
        return merged

    def shown_buffers(self) -> Buffers:
        """The memory the datasets shown in tabs use (never dropped)."""
        merged: Buffers = {}
        for entry in {id(entry): entry for entry in self.pins.values()}.values():
            merged.update(dataset_buffers(entry))
        return merged

    def plot_bytes(self) -> int:
        """RAM the plots hold beyond the datasets held here: arrays shared with one count once."""
        plots = self._plot_buffers()
        if not plots:
            return 0
        held = self.held_buffers()
        return sum(size for key, size in plots.items() if key not in held)

    def held_sizes(self) -> list[tuple[str, int, bool]]:
        """Each dataset held in RAM: (path, bytes, shown in a tab)."""
        shown = {id(entry) for entry in self.pins.values()}
        return [(entry.path, int(entry.metadata.get("bytes", 0)), key in shown) for key, entry in self._held().items()]

    def evict_to(self, target: int) -> list[Dataset]:
        """Drop datasets no tab shows until RAM in use, the plots' included, fits ``target``
        (the plots' budget checks: before releasing plots, ``RamBudget.check``)."""
        return self._evict(target)

    def _evict(self, target: int | None = None) -> list[Dataset]:
        """Drop datasets no tab shows, least recently used first, until the rest, with what the
        plots hold beyond them, fit the RAM budget (or ``target``). A dataset whose arrays plots
        hold anyway would free nothing: it stays."""
        limit = self.max_data_bytes if target is None else target
        dropped: list[Dataset] = []
        _, total, _ = self.memory_usage()
        plots = self._plot_buffers()
        holders: Counter[int] = Counter()
        if plots and total + sum(plots.values()) <= limit:
            plots = {}  # It fits even counting every plot array apart: no need to find the shared ones.
        if plots:
            for entry in self._held().values():
                holders.update(dataset_buffers(entry).keys())
            total += sum(size for key, size in plots.items() if not holders[key])
        pinned = {id(entry) for entry in self.pins.values()}
        # A folder's cached read a check beside it waits for (``_awaiting_producers``, nothing pins it in the
        # background) stays until that check takes it as its base (``_resume_awaiting``), next (io-7).
        pinned |= {id(entry) for key, entry in self.datasets.items() if key[0] in self._awaiting_producers}
        for key, entry in list(self.datasets.items()):
            if total <= limit:
                break
            if id(entry) in pinned:
                continue
            frees = int(entry.metadata.get("bytes", 0))
            if plots:
                own = dataset_buffers(entry)
                frees -= sum(size for buffer, size in own.items() if buffer in plots and holders[buffer] == 1)
                if frees <= 0:
                    continue
                holders.subtract(own.keys())
            total -= frees
            del self.datasets[key]
            dropped.append(entry)
            self.datasetChanged.emit(entry.path)
        count = sum(len(s.entries) for s in self.snapshots.values())
        while self.snapshots and (len(self.snapshots) > self.MAX_SNAPSHOTS or count > self.MAX_ENTRIES):
            _, snapshot = self.snapshots.popitem(last=False)
            count -= len(snapshot.entries)
        return dropped

    def submit(self, owner: str, generation: int, path: str, operation: str,
               payload: dict[str, Any] | None = None, *, priority: bool = False,
               timeout: float | None = None, force: bool = False) -> bool:
        """``timeout`` is seconds without progress (default: IOService's); ``math.inf`` for none."""
        if self.service.closed:
            return False
        path = self.key(path)
        payload = payload or {}
        if self.quitting and not (operation == "load" and payload.get("save")):
            return False
        if operation in ("load", "cached"):
            # (A cached read too: in store-v4 it reads the view of the tab's TXY source, stage 2.)
            payload = self.with_txy(path, payload)
            if payload.get("live") and "helab_since" not in payload:
                # HeLab's folders as the last Live check found them: unchanged, nothing was converted since.
                payload["helab_since"] = self._live_helab.get(path)
        choice = self.payload_key_choice(payload)
        if self.has_request(owner, operation, path):
            return True
        if (self.offline and operation not in IOService.OFFLINE_OPERATIONS
                and not (operation == "load" and payload.get("save") and payload.get("before_offline"))):
            return self._offline_submit(owner, generation, path, operation, payload, priority)
        request = IORequest(owner, generation, path, operation, payload,
                            self.service.NO_PROGRESS_TIMEOUT if timeout is None else timeout)
        snapshot = self.snapshot(path) if operation in SCANS else None
        if snapshot and operation != "list" and not snapshot.status.get("details"):
            snapshot = None  # A names-only listing cannot answer a full scan.
        manual = bool(payload.get("scan_manual", force))
        blocked = self.scan_history(path)["blocked"]
        if operation in ("scan", "details") and blocked and not manual:
            # Browsing still lists a blocked folder; only full scans are skipped.
            self._deliver(request, {"kind": "scan_mode", "mode": "skipped"})
            return True
        if snapshot and not force:
            self._replay(request, snapshot, priority=priority)
            if blocked or stamp() - snapshot.checked_at < self.FRESH_SECONDS:
                return True
            # Complete cached content first, then validate it once in a helper.
            request.payload = {**payload, "revalidate": True}
            return True
        if operation == "cached" and ("invalidate", path) in self.jobs:
            return False
        if operation == "load":
            if ("invalidate", path) in self.jobs:
                return False
            entry = self.dataset(path, payload.get("signature", ""), choice)
            if entry and not self.verified(entry):
                # Cached data not checked against the folder yet: only this
                # session's own scan of the folder can confirm it.
                snapshot = self.snapshots.get(path)
                if snapshot and snapshot.status.get("signature") == entry.signature:
                    entry.metadata["verified"] = True
                else:
                    entry = None
            if entry and not self.counts_as_checked(entry, payload.get("signature", "")):
                entry = None  # Not checked lately: the load checks the folder (one stat when unchanged).
            if entry:
                self._deliver(request, {"kind": "loaded", "dataset": entry, **entry.metadata,
                                        "cached": True, "source": "memory", "cache_reason": "",
                                        "disk_cache_pending": False,
                                        "load_counts": {"reused_memory": len(entry.data), "reused_disk": 0,
                                                        "read": 0, "new": 0, "modified": 0, "removed": 0,
                                                        "new_loaded": 0, "modified_loaded": 0}})
                return True
        if operation in SCANS and ("invalidate", path) in self.jobs:
            # Invalidation completion will broadcast a fresh check to models.
            self._deliveries.append(request)
            self.resultReady.emit(request, {"kind": "queued"})

            def wait_for_clear() -> None:
                if request.cancelled.is_set() or self.service.closed:
                    return
                if ("invalidate", path) in self.jobs:
                    QTimer.singleShot(50, wait_for_clear)
                    return
                if request in self._deliveries:
                    self._deliveries.remove(request)
                self.submit(owner, generation, path, operation, payload, priority=priority, force=True)
            QTimer.singleShot(0, wait_for_clear)
            return True
        if operation == "resolve":
            candidates = tuple(payload["candidates"])
            if candidates in self._defaults:
                self._deliver(request, {"kind": "resolved", "path": self._defaults[candidates]})
                return True
        live = operation == "load" and bool(payload.get("live"))
        filed = job_key(operation, path, live, choice)
        job = self.jobs.get(filed)
        if job and operation == "load" and choice is None and self.payload_choice(job.payload) != \
                self.payload_choice(payload):
            # The tab's load of the choice it had before Settings changed it: this one waits for it to end,
            # then runs as its own (joining it would answer with the other choice's data).
            self._deliveries.append(request)
            self.resultReady.emit(request, {"kind": "queued"})

            def wait_for_job() -> None:
                if request.cancelled.is_set() or self.service.closed:
                    return
                if self.jobs.get(filed) is job:
                    QTimer.singleShot(50, wait_for_job)
                    return
                if request in self._deliveries:
                    self._deliveries.remove(request)
                self.submit(owner, generation, path, operation, payload, priority=priority, timeout=timeout)
            QTimer.singleShot(0, wait_for_job)
            return True
        if job:
            if priority and operation != "load":
                self.service.promote(job.owner)
            if timeout is not None and math.isinf(timeout):
                self.service.set_timeout(job.owner, timeout)
            job.subscribers[(owner, generation)] = request
            self._note_self_reported(owner, job.owner)
            self._catch_up(job, request)
            self.service.reschedule()
            return True
        if operation == "invalidate":
            self._cleared_at[path] = stamp()
            self._cleared_at.move_to_end(path)
            while len(self._cleared_at) > self.MAX_SNAPSHOTS:
                self._cleared_at.popitem(last=False)
            self._before_clear[path] = self._cache_states.get(path, CacheStatus()), path in self._disk_cached_paths
            self._cache_states[path] = CacheStatus()
            self._set_disk_cached(path, False)
            self._invalidate_data(path)
            self._base_floor[path] = self._epochs[path]
            snapshot = self.snapshot(path)
            if snapshot:
                snapshot.checked_at = 0
        # The data of a folder that lost shots may be another folder's: never a load's base.
        can_base = (operation == "load" and path not in self.mismatched and path not in self.allow_missing
                    and not payload.get("allow_missing"))
        prefer = str(payload.get("prefer_base") or "")
        base = self._base(path, prefer, choice, self.payload_choice(payload)) if can_base else None
        if base is None and live and can_base and self._base(path, prefer, choice) is not None:
            # Live on the tab's data of the choice before a Settings change: the new choice holds nothing yet,
            # so the folder is listed and every shot read again, as at a start before the first shot.
            payload = {**payload, "memory": [], "live_since": None, "listed_mtime": None}
            logging.info("Live on %s: the TXY choice changed in Settings, every shot read again", path)
        if base:
            payload = {**payload, "memory": [list(entry) for entry in base.metadata["fingerprint"]
                                             if entry[0] in base.data],
                       # Their times: the helper never stats an unchanged shot's raw file again.
                       "memory_raw_times": [list(entry) for entry in base.metadata.get("raw_times") or ()
                                            if entry and entry[0] in base.data],
                       # Which TXY each held shot came from (HeLab's; the rest are MATLAB's).
                       "memory_origins": {str(shot): origin for shot, origin in
                                          txy_sources.origins_of(base.metadata).items() if shot in base.data},
                       "base_signature": base.signature}
            if self.verified(base) and base.metadata.get("listed_at") and base.metadata.get("identity"):
                # The quick check of the data in RAM when no cached dataset has one (``io_ops.loading``).
                payload["memory_check"] = {key: base.metadata.get(key) for key in (
                    "listed_at", "names", "identity", "fingerprint", "problematic", "data_root",
                    "folder_mtime_ns", txy_sources.TXY_FIELD)} | {
                    "signature": base.signature,
                    # (Files that couldn't be opened count: the load tries them again.)
                    "unsettled": base.metadata.get("unsettled_files", 0) or base.metadata.get("unread_files", 0)}
        arrays: dict[int, npt.NDArray[np.float64]] | None = None
        if operation == "load" and payload.get("save_memory"):
            if base is not None and base.data:
                # Live's save: the data in RAM is saved as it is (``io_ops.save_held.save_held``), its arrays
                # handed to the helper; its files are checked, not read.
                arrays = dict(base.data)
                payload = {**payload, "held": [list(entry) for entry in base.metadata["fingerprint"]],
                           "held_txy": base.metadata.get(txy_sources.TXY_FIELD),
                           "held_problematic": list(base.metadata.get("problematic", ())),
                           "held_raw_times": list(base.metadata.get("raw_times") or ())}
            else:
                payload = {key: value for key, value in payload.items() if key != "save_memory"}
        job = SharedJob(uuid4().hex, path, operation, self._epochs.get(path, 0), payload, base=base, live=live,
                        choice=choice)
        if operation in SCANS:
            job.payload = payload = {**payload, "scan_operation_id": job.owner,
                                     "scan_revision": time.time_ns(), "scan_manual": manual}
        job.subscribers[(owner, generation)] = request
        self._note_self_reported(owner, job.owner)
        self.jobs[job.key] = job
        self._producers[job.owner] = job
        if not self.service.submit(job.owner, 0, path, operation, payload, priority=priority, timeout=timeout,
                                   arrays=arrays):
            self.jobs.pop(job.key)
            self._producers.pop(job.owner)
            return False
        return True

    @property
    def offline(self) -> bool:
        """Work Offline (cache-only browsing): no source folder is read; see ``set_offline``."""
        return self.service.offline

    def set_offline(self, on: bool) -> None:
        """Work Offline on or off (Tony, 2026-10-26: D1–D10 of the cache-only design).

        On: no source operation starts (``IOService.OFFLINE_OPERATIONS``; ``submit`` answers
        the others with an ``offline`` event, and lists a folder from its saved listing). Running
        listings, scans, icon lookups and loads are cancelled; saves already asked for, cached
        reads and other local-disk work go on. The caller turns Live off first, so its save is
        one of those. Off: volumes and data roots are verified again; the main window refreshes the tabs.
        """
        global _offline
        if on == self.offline:
            return
        _offline = on
        if on:
            # Saves the user asked for that wait for another load keep their authorization: they
            # start offline once that load ends (``submit``, ``IOService.submit``).
            for _, payload in self._deferred_saves.values():
                payload["before_offline"] = True
            for job in list(self.jobs.values()):
                stand_in = IORequest(job.owner, 0, job.path, job.operation, job.payload, 0.0)
                if not IOService.finishes_offline(stand_in) and not job.saves():
                    self._cancel_job(job)
            self._subtree_pending.clear()
        else:
            # Saved listings still being read, or replayed to tabs, and answers still to deliver end
            # now: a Refresh just after would otherwise join them and show saved names as current
            # (Vernier, review round 1). Tabs list those folders again.
            for job in [job for job in self.jobs.values() if job.payload.get("offline")]:
                self._cancel_job(job)
            for request in [r for r in self._deliveries if r.payload.get("offline")]:
                self._deliveries.remove(request)
                request.cancelled.set()
                self.resultReady.emit(request, {"kind": "cancelled", "offline": True})
        self.service.set_offline(on)
        logging.info("Work Offline %s", "on: cached data only" if on else "off")
        if not on:
            self._verify_roots()  # Volumes and markers may have changed meanwhile.
        self.offlineChanged.emit(on)

    def _offline_submit(self, owner: str, generation: int, path: str, operation: str,
                        payload: dict[str, Any], priority: bool) -> bool:
        """``submit`` while working offline: a listing reads the folder's saved listing (the local
        lane's ``saved_list``; no snapshot, no scan history: ``_on_event``), a default folder's lookup
        finds the newest data root, a local operation goes on as usual, and any other is answered
        ``offline`` at once, as accepted (never a failure)."""
        if operation in ("list", "resolve"):
            # (A tab's default folder: the data root seen most recently, ``io_ops.listings.newest_root_folder``.)
            payload = {**payload, "offline": True, "cache": store_options(), "verified_volumes": self.verified_volumes(),
                       **({"resolve": True} if operation == "resolve" else
                          {"listing_only": True, "scan_manual": False, "automatic": False})}
            request = IORequest(owner, generation, path, operation, payload, self.service.NO_PROGRESS_TIMEOUT)
            job = self.jobs.get((operation, path))
            if job is not None:
                job.subscribers[(owner, generation)] = request
                self._catch_up(job, request)
                return True
            job = SharedJob(uuid4().hex, path, operation, self._epochs.get(path, 0), payload)
            job.subscribers[(owner, generation)] = request
            self.jobs[job.key] = job
            self._producers[job.owner] = job
            if not self.service.submit(job.owner, 0, path, "saved_list", payload, priority=priority):
                self.jobs.pop(job.key)
                self._producers.pop(job.owner)
                return False
            return True
        request = IORequest(owner, generation, path, operation, {**payload, "offline": True}, 0.0)
        self._deliveries.append(request)

        def answer() -> None:
            if request in self._deliveries:
                self._deliveries.remove(request)
            if request.cancelled.is_set() or self.service.closed:
                return
            self.resultReady.emit(request, {"kind": "offline", "operation": operation})
            # A status check ends as a skipped one would (its row keeps what it shows); others cancelled.
            self.resultReady.emit(request, {"kind": "done", "scan_skipped": True, "offline": True} if operation in SCANS
                                  else {"kind": "cancelled", "offline": True})
        QTimer.singleShot(0, answer)
        return True

    def replay_snapshot(self, owner: str, generation: int, path: str, *, metadata_only: bool = False,
                        listing_only: bool = False) -> bool:
        """Apply the folder's snapshot in RAM to a tab as its listing (or, ``metadata_only``, its
        status check) would: no helper and never a revalidating check, however old the snapshot.
        Another tab's finished result reaches a refreshing tab this way. Whether there was one to
        apply: not for a snapshot a load found outdated (``checked_at`` 0), nor a names-only one
        for a status check."""
        path = self.key(path)
        operation = "scan" if metadata_only else "list"
        snapshot = self.snapshots.get(path)
        if (self.service.closed or snapshot is None or snapshot.checked_at == 0
                or metadata_only and not snapshot.status.get("details")):
            return False
        if not self.has_request(owner, operation, path):
            # ``applied``: memory only, so Refresh's cancelling of automatic work leaves it.
            self._replay(IORequest(owner, generation, path, operation, {
                "applied": True, "metadata_only": metadata_only, "listing_only": listing_only}, 0.0), snapshot)
        return True

    def _deliver(self, request: IORequest, event: dict[str, Any]) -> None:
        self._deliveries.append(request)

        def send() -> None:
            if not request.cancelled.is_set() and not self.service.closed:
                self.resultReady.emit(request, event)
                self.resultReady.emit(request, {"kind": "done", "cached": True})
            if request in self._deliveries:
                self._deliveries.remove(request)
        QTimer.singleShot(0, send)

    def _replay(self, request: IORequest, snapshot: FolderSnapshot, *, priority: bool = False) -> None:
        self._deliveries.append(request)
        position = 0
        self.resultReady.emit(request, {"kind": "queued", "cached": True})

        def batch() -> None:
            nonlocal position
            if request.cancelled.is_set() or self.service.closed:
                return
            entries = snapshot.entries[position:position + 128]
            if entries:
                self.resultReady.emit(request, {"kind": "entries", "entries": entries, "cached": True})
                position += len(entries)
                QTimer.singleShot(0, batch)
                return
            self.resultReady.emit(request, {**snapshot.status, "cached": True,
                                           "metadata_only": bool(request.payload.get("metadata_only")),
                                           "checked_at": snapshot.checked_at})
            self.resultReady.emit(request, {"kind": "done", "cached": True})
            if request in self._deliveries:
                self._deliveries.remove(request)
            if request.payload.get("revalidate") and not request.cancelled.is_set():
                # The check itself must not request another check when it completes.
                payload = {k: v for k, v in request.payload.items() if k != "revalidate"}
                payload.update(scan_manual=False, automatic=True)
                if self.scan_history(request.path)["blocked"]:
                    return
                self.submit(request.owner, request.generation, request.path, request.operation, payload,
                            priority=priority, force=True)
        QTimer.singleShot(0, batch)

    def _answered(self, job: SharedJob, event: dict[str, Any]) -> None:
        """An answer that ends a request for its subscribers (``ANSWERS``, ``live_unchanged``) ends the job for them,
        as a ``loaded`` does: off the job list now, its later events (the helper's ``done``, found through
        ``_producers``) to no one. Its ``done`` can come a drain later (each ``IOService._tick`` drains 8 ms of
        events); a request asked for meanwhile (a converted shot's next Live check, a Retry, Load anyway) would
        otherwise join this one (``has_request``) and wait for an answer already given: Live never checked again
        (the lab, 2026-11-11)."""
        if self.jobs.get(job.key) is job:
            del self.jobs[job.key]
        subscribers, job.subscribers = tuple(job.subscribers.values()), {}
        for request in subscribers:
            self.resultReady.emit(request, event)

    def _forget_job(self, job: SharedJob) -> None:
        if self.jobs.get(job.key) is job:
            del self.jobs[job.key]
        if job.operation == "invalidate":
            self._before_clear.pop(job.path, None)
        if job.operation == "load" and not job.live and job.path in self._deferred_saves:
            # A save waiting for this load: it starts once the load (and any write it does) ends.
            QTimer.singleShot(0, lambda: self._start_deferred(job.path))
        self._producers.pop(job.owner, None)
        self._awaiting_cached.pop(job.owner, None)
        if job.operation == "cached" and job.path in self._awaiting_producers:
            # A check waits for this read: completed by its dataset, or failed without it.
            QTimer.singleShot(0, lambda: self._resume_awaiting(job.path))

    def _resume_awaiting(self, path: str) -> None:
        producer = self._awaiting_producers.pop(path, None)
        if producer is None:
            return
        for event in self._awaiting_cached.pop(producer.owner, None) or ():
            self._on_event(producer, event)

    def _mismatch(self, path: str, event: dict[str, Any] | None = None, source: str = "load") -> None:
        """``path`` no longer has shots cached or loaded from it: drop its data from RAM (tabs that
        show it keep their pins until they let go), so nothing shows it again until a load completes.
        A folder new to the list counts; at 2, 4, 8… loads and scans are held for the user."""
        event = event or {}
        earlier = self.mismatched.pop(path, None)
        self.mismatched[path] = {
            "missing": [int(shot) for shot in event.get("missing", [])],
            "missing_count": int(event.get("missing_count", len(event.get("missing", [])))),
            "known_count": int(event.get("known_count", 0)), "listed_count": int(event.get("listed_count", 0)),
            "found_at": time.time(), "source": source,
            # Found again (Retry, another check): the answer stands, unless it was to load it.
            "answer": earlier["answer"] if earlier and earlier["answer"] != "load" else ""}
        while len(self.mismatched) > self.MAX_MISMATCHED:
            self.mismatched.popitem(last=False)  # The oldest.
        for key in [key for key in self.datasets if key[0] == path]:
            del self.datasets[key]
        # Fence the folder's work from before: every load, memory check, Live check, held save and
        # cached read started before now is cancelled when it reports (its ``loaded`` fails the epoch
        # check), so none brings the old data back or clears the mismatch, whatever completes before
        # it; nothing held from before is a later load's base; RAM answers queued are cancelled. Not a
        # clear: the record, its window and Review / Retry stay; a load started now clears it.
        self._epochs[path] = self._epochs.get(path, 0) + 1
        self._base_floor[path] = self._epochs[path]
        for request in list(self._deliveries):
            if request.operation in ("load", "cached") and request.path == path and not request.cancelled.is_set():
                request.cancelled.set()
                self.resultReady.emit(request, {"kind": "cancelled"})
        self.datasetChanged.emit(path)
        if earlier is None:
            self.mismatch_count += 1
            count = self.mismatch_count
            if not self.skip_mismatched and count >= 2 and count & (count - 1) == 0:
                self.service.set_mismatch_hold(True)
                logging.warning("Cached data doesn't match %d folders: loads and scans held", count)
                self.mismatchWarning.emit(count)
        self.mismatchFound.emit(path)
        self.mismatchesChanged.emit()

    def _matched(self, path: str) -> None:
        """A load of ``path`` completed: its data matches the folder again."""
        self.allow_missing.discard(path)
        if self.mismatched.pop(path, None) is not None:
            self.mismatchesChanged.emit()

    def answer_mismatches(self, paths: list[str], answer: str) -> None:
        """The user's answer for these folders: "load" (their next load reads them as they are
        now) or "dont_load" (nothing is read; they stay listed)."""
        for path in paths:
            entry = self.mismatched.get(path)
            if entry is None:
                continue
            entry["answer"] = answer
            if answer == "load":
                self.allow_missing.add(path)
            else:
                self.allow_missing.discard(path)
        self.mismatchesChanged.emit()

    def take_allow_missing(self, path: str) -> bool:
        """Whether this load of ``path`` reads it as it is now (the user's answer); used once."""
        if path in self.allow_missing:
            self.allow_missing.discard(path)
            return True
        return False

    def resume_after_mismatch(self) -> None:
        """Let held loads and scans go on."""
        self.service.set_mismatch_hold(False)
        self.mismatchesChanged.emit()

    def cancel_held_io(self) -> None:
        """Cancel every load and scan the hold holds (queued, running or held; not saves or Live
        checks), then stop holding them."""
        self.service.cancel_held()
        self.resume_after_mismatch()

    def skip_mismatches(self) -> None:
        """For the rest of the session: mismatched folders are listed but nothing else is
        shown, and loads and scans are no longer held for them."""
        self.skip_mismatched = True
        self.resume_after_mismatch()

    def _fail_job(self, job: SharedJob, message: str) -> None:
        self._forget_job(job)
        self.service.cancel(job.owner)
        for request in tuple(job.subscribers.values()):
            self.resultReady.emit(request, {"kind": "error", "message": message})

    def _resume_load(self, job: SharedJob, producer: IORequest) -> None:
        """Keep completed shots as the retry's RAM base, validated by the helper."""
        if not job.fingerprints:
            return
        data = dict(job.base.data) if job.base else {}
        fingerprints = {int(entry[0]): tuple(entry) for entry in job.base.metadata["fingerprint"]} if job.base else {}
        problematic = set(job.base.metadata.get("problematic", ())) if job.base else set()
        for shot, fingerprint in job.fingerprints.items():
            data[shot] = job.data[shot]
            fingerprints[shot] = fingerprint
            problematic.discard(shot)
        problematic.update(job.problematic)
        metadata = {"fingerprint": list(fingerprints.values()), "problematic": sorted(problematic)}
        metadata["raw_times"] = dataset_raw_times(job.base, metadata, job.raw_times)
        job.base = Dataset(job.path, "", data, metadata, job.epoch)
        memory = [list(entry) for shot, entry in fingerprints.items() if shot in data]
        producer.payload["memory"] = memory
        producer.payload["memory_raw_times"] = list(metadata["raw_times"])
        job.payload = dict(producer.payload)

    def _cleared_since(self, job: SharedJob, path: str) -> bool:
        """A scan that started before a cache clear may report the cleared entry."""
        return job.created < self._cleared_at.get(path, float("-inf")) or self._removed_since(job, "datasets", path)

    def _adopt_load_summary(self, path: str, status: dict[str, Any], *, live: bool = False) -> None:
        """A load's listing and fingerprint complete a names-only listing of the same files.

        A Live check's (``live``) found new shots just now: the snapshot takes its files and
        counts as freshly listed, so tabs show the new counts without listing the folder again."""
        self.remember_scan(path, status)
        snapshot = self.snapshots.get(path)
        if snapshot and live:
            snapshot.status = {**snapshot.status, **status,
                               "details": bool(snapshot.status.get("details")) or not status["has_dirs"]}
            snapshot.checked_at = stamp()
            self.snapshotChanged.emit(path)
        elif (snapshot and not snapshot.status.get("signature")
                and snapshot.status.get("txy") == status["txy"] and snapshot.status.get("raw") == status["raw"]):
            # Subfolder dates still need the details scan.
            snapshot.status = {**snapshot.status, **{key: status[key] for key in (
                "signature", "modified")}, "details": not status["has_dirs"]}
        elif (snapshot and snapshot.status.get("signature") != status["signature"]
              and float(status.get("scanned_at") or 0) > float(snapshot.status.get("scanned_at") or 0)):
            # The folder changed after its details scan, and this load listed it later: its
            # files are the current ones (else the finished load is dropped as out of date).
            # Subfolder entries and their dates still come from the details scan. Without
            # subfolders, that listing was the whole folder: as fresh as a check of it, so tabs
            # showing it needn't list it again.
            snapshot.status = {**snapshot.status, **status,
                               "details": bool(snapshot.status.get("details")) or not status["has_dirs"]}
            if not status["has_dirs"]:
                snapshot.checked_at = stamp()
            self.snapshotChanged.emit(path)

    def _cancel_replays(self, path: str) -> None:
        for request in list(self._deliveries):
            if request.path == path and request.operation in SCANS:
                self._deliveries.remove(request)
                request.cancelled.set()
                self.resultReady.emit(request, {"kind": "cancelled"})

    def _cancel_job(self, job: SharedJob) -> None:
        self._forget_job(job)
        self.service.cancel(job.owner)
        for request in tuple(job.subscribers.values()):
            request.cancelled.set()
            self.resultReady.emit(request, {"kind": "cancelled"})

    def _drop_superseded(self, entry: Dataset) -> None:
        """A dataset that reuses an older one's arrays (``memory_shots``: an update or a Live check)
        replaces the folder's older datasets no tab shows: they describe files the folder has moved
        past, and each would count its shared arrays again against the RAM budget."""
        shown = {id(dataset) for dataset in self.pins.values()}
        own, choice = self.dataset_key(entry), self._key_choice(entry)
        for key in [key for key, dataset in self.datasets.items()
                    if key[0] == entry.path and key[1] != own[1] and id(dataset) not in shown
                    and self._key_choice(dataset) == choice]:
            del self.datasets[key]

    def _folder_changed(self, path: str) -> None:
        """A status check found other files than the folder's snapshot: its datasets describe files
        the folder has moved past (a tab still shows its own, pinned). Unlike a clear
        (``_invalidate_data``), running loads, Live checks and cached reads go on: each checks the
        folder itself, and a ``loaded`` from before the change fails its signature check."""
        for key in [key for key in self.datasets if key[0] == path]:
            del self.datasets[key]
        self.datasetChanged.emit(path)

    def _invalidate_data(self, path: str) -> None:
        self._epochs[path] = self._epochs.get(path, 0) + 1
        # Every load of the folder: the tab's, Live's, plots' own choices (``load:<choice>``), cached reads.
        for job in [job for job in self.jobs.values() if job.path == path and job.operation in ("load", "cached")]:
            self._cancel_job(job)
        for key in [key for key in self.datasets if key[0] == path]:
            del self.datasets[key]
        for request in list(self._deliveries):
            # Waiting, or answered from RAM: told, as ``_mismatch`` tells them, so no tab waits on "queued".
            if request.operation in ("load", "cached") and request.path == path and not request.cancelled.is_set():
                self._deliveries.remove(request)
                request.cancelled.set()
                self.resultReady.emit(request, {"kind": "cancelled"})
        self.datasetChanged.emit(path)

    def cancel_automatic_scans(self, owner: str) -> list[IORequest]:
        """Drop only this tab's automatic status work; shared/manual work survives."""
        cancelled = []
        for request in tuple(self.requests(owner)):
            if (request.operation in SCANS and not request.payload.get("listing_only")
                    and not request.payload.get("scan_manual") and not request.payload.get("applied") and (
                    request.payload.get("automatic") or request.payload.get("revalidate")
                    or request.operation in ("scan", "details"))):
                request.payload["refresh_cancelled"] = True
                self.cancel(owner, request.operation, request.path)
                cancelled.append(request)
        return cancelled

    def save(self, owner: str, path: str, payload: dict[str, Any]) -> bool:
        """Save a folder's data shown in RAM to the disk cache with an ordinary load (Live's saves:
        its new shots are re-read from the folder, the rest come from the cache). Saves of one
        folder never overlap: while its previous save runs, this one waits (one per folder, the
        newest). It never joins another load of the folder that isn't a save either (that one may
        not save, or save with other choices): it waits for it to end. False if it couldn't be
        queued."""
        path = self.key(path)
        payload = {**payload, "save": True}
        if self._save_waits(path):
            if path not in self._deferred_saves:
                self._deferred_since[path] = stamp()  # (When it began waiting: the quit window.)
            self._deferred_saves[path] = (owner, payload)
            self.quitSavesChanged.emit()
            return True
        submitted = self.submit(owner, 0, path, "load", payload, priority=True)
        self.quitSavesChanged.emit()
        return submitted

    def save_deferred(self, owner: str, path: str) -> bool:
        """Whether ``owner``'s save of ``path`` waits for its turn (``save``: another load or save of the folder
        runs first). Memory only (Live's backstop)."""
        waiting = self._deferred_saves.get(self.key(path))
        return waiting is not None and waiting[0] == owner

    def _save_waits(self, path: str) -> bool:
        """A save of ``path`` waits: the folder's data is being written, or another load of it
        that isn't a save is running or queued."""
        job = self.jobs.get(("load", path))
        return self.disk_cache_saving(path) or (job is not None and not job.saves())

    def _start_deferred(self, path: str) -> None:
        if path not in self._deferred_saves or self._save_waits(path) or self.service.closed:
            return
        owner, payload = self._deferred_saves.pop(path)
        self._deferred_since.pop(path, None)
        if not self.submit(owner, 0, path, "load", payload, priority=True):
            logging.warning("Disk cache save of %s: queue full", path)
            # Its owner waits for a load's outcome: this is it.
            request = IORequest(owner, 0, path, "load", payload, self.service.NO_PROGRESS_TIMEOUT)
            self.resultReady.emit(request, {"kind": "error", "message": "Save queue full"})
        self.quitSavesChanged.emit()

    def quit_saves(self) -> list[str]:
        """Folders whose data is being saved to the disk cache, or will be: what quitting waits
        for. A finished load's background save, and a save not yet started or still reading; a
        folder's flags or constants the user chose, still being written (``folder_settings_saving``):
        quitting would end that helper, and with it the user's choice; a plot's result being saved,
        by its run or by Make room (``result_saving``); presets being written; and the converted TXY's
        last uses loads didn't write (``TXY_LAST_USED``, ``flush_txy_marks``)."""
        return list(dict.fromkeys(entry.path for entry in self.quit_entries()))

    def quit_entries(self) -> list[QuitSave]:
        """What quitting waits for, one entry per operation (``quit_saves`` lists their folders): its
        kind, folder, state and start, from memory (the quit window lists them). A conversion still
        running (auto-convert, ``helab convert``'s are another process) is waited for too: it writes
        each TXY under a temporary name first, so Quit now loses nothing but that shot."""
        held = {write.owner for write in self._probe_held}
        # (In the order the writes began: ``_finishing`` is a dict, ``_disk_cache_writers`` a set.)
        entries = [QuitSave(QUIT_LIVE if self._finishing_live.get(owner) else QUIT_SAVE, path, "writing",
                            self._finishing_created.get(owner))
                   for owner, path in self._finishing.items() if owner in self._disk_cache_writers]
        entries += [QuitSave(QUIT_LIVE if _saves_memory(job) else QUIT_SAVE, job.path, "reading", job.created)
                    for job in self.jobs.values() if job.operation == "load" and job.saves()]
        entries += [QuitSave(QUIT_LIVE if payload.get("save_memory") else QUIT_SAVE, path, "waiting",
                             self._deferred_since.get(path)) for path, (_, payload) in self._deferred_saves.items()]
        for kind, writes in ((QUIT_FLAGS, self._pref_writes), (QUIT_CONSTANTS, self._constant_writes)):
            entries += [QuitSave(kind, path, "held" if owner in held else "writing", self._started.get(owner))
                        for owner, (path, _, _) in writes.items()]
        for owner, path in self._result_writes.items():
            started = self._result_ops[owner][1] if owner in self._result_ops else self._started.get(owner)
            entries.append(QuitSave(QUIT_MAKE_ROOM if self._admin.get(owner) == "adopt_result" else QUIT_RESULT,
                                    path, "held" if owner in held else "writing", started))
        if self.presets_saving():
            starts = [self._started[owner] for owner in self._preset_jobs if owner in self._started]
            entries.append(QuitSave(QUIT_PRESETS, PRESETS_SAVING, "writing" if self._preset_jobs else "waiting",
                                    min(starts) if starts else None))
        if self._mark_flush:  # (Q30.3.)
            entries.append(QuitSave(QUIT_LAST_USED, TXY_LAST_USED, "writing", self._mark_flush_started))
        entries += [QuitSave(QUIT_CONVERT, job.path, "converting", job.created)
                    for job in self.jobs.values() if job.operation == "convert"]
        return entries

    def result_saving(self, path: str) -> bool:
        """A plot's result of the folder (or, for ``RESULTS_SAVING``, one of unknown folder) is being
        saved, by its run or by Make room (``quit_saves``). Results waiting for Make room aren't:
        they stay in the store for the next session, as datasets do."""
        return path in self._result_writes.values()

    def folder_settings_saving(self, path: str) -> bool:
        """A write of the folder's flags or constants is queued or running (``quit_saves``)."""
        return any(write[0] == path for write in (*self._pref_writes.values(), *self._constant_writes.values()))

    def flush_txy_marks(self) -> bool:
        """Quitting: write the last uses loads didn't (``txy_unmarked``) in one helper (``cache_admin``
        ``mark_used``, the index only); whether one was submitted. Nothing to write: none. It takes over
        from the background writes (``_marks_due``): one running is stopped, its marks still owed here."""
        self._marks_quit = True
        self._marks_timer.stop()
        if self._mark_background:
            # Cancelled first, so its ``cancelled`` ends it here (``_on_marks_written``), not passed on.
            self.service.cancel(self._mark_background)
            self._mark_background, self._mark_sent = "", {}
        options = store_options()
        if not self.txy_unmarked or not options or self.service.closed:
            return False
        owner = uuid4().hex
        marks = [[root, folder, at] for (root, folder), at in self.txy_unmarked.items()]
        if not self.service.submit(owner, 0, options["directory"], "cache_admin",
                                   {"cache": options, "action": "mark_used", "params": {"marks": marks}},
                                   priority=True, timeout=MARK_FLUSH_TIMEOUT):
            return False
        self.txy_unmarked.clear()
        self._mark_flush, self._mark_flush_started = owner, stamp()
        self.quitSavesChanged.emit()
        return True

    def txy_marks_flushing(self) -> bool:
        return bool(self._mark_flush)

    def _schedule_marks(self, seconds: float = 0.0) -> None:
        """Write the owed last uses in the background in ``seconds`` (``MARK_FLUSH_INTERVAL`` if 0), unless
        a write is due or running already, or quitting took them over (``flush_txy_marks``)."""
        if (self.txy_unmarked and not self._mark_background and not self._marks_quit and not self._closing
                and not self.service.closed and not self._marks_timer.isActive()):
            self._marks_timer.start(int((seconds or MARK_FLUSH_INTERVAL) * 1000))

    def _marks_due(self) -> None:
        """A30.4: the last uses loads didn't write, in one background helper about every 10 minutes while
        any are owed (``cache_admin`` ``mark_used``, local lane, the index only, ``MARK_FLUSH_TIMEOUT``
        without progress), so a crash or a forced quit loses at most that much. Not while the disk cache is
        off or working offline (the index may be in a temp folder on a share, A30.5), and not while the
        foreground works, when background loads and scans hold too: again later. A busy index's marks
        (``unwritten``) and a failed helper's stay owed; quitting writes what is still owed."""
        if (not self.txy_unmarked or self._mark_background or self._marks_quit or self.quitting
                or self._closing or self.service.closed):
            return
        options = store_options()
        if not options or self.offline:
            self._schedule_marks()
            return
        if self.service.hold_background():
            self._schedule_marks(self.SWEEP_RETRY)
            return
        owner = uuid4().hex
        sent = dict(self.txy_unmarked)
        marks = [[root, folder, at] for (root, folder), at in sent.items()]
        if not self.service.submit(owner, 0, options["directory"], "cache_admin",
                                   {"cache": options, "action": "mark_used", "params": {"marks": marks}},
                                   timeout=MARK_FLUSH_TIMEOUT):
            self._schedule_marks(self.SWEEP_RETRY)  # Queue full.
            return
        self._mark_background, self._mark_sent = owner, sent

    def _on_marks_written(self, event: dict[str, Any]) -> None:
        """The background write's events: what it wrote is no longer owed (a newer skip since still is)."""
        if event["kind"] == "admin_result":
            for root, folder, _ in event.get("unwritten") or ():
                self._mark_sent.pop((str(root), str(folder)), None)
        elif event["kind"] == "done":
            for mark, at in self._mark_sent.items():
                if self.txy_unmarked.get(mark) == at:
                    del self.txy_unmarked[mark]
        if event["kind"] in ("done", "error", "cancelled"):
            if event["kind"] == "error":
                logging.warning("Converted TXY last used: %s", event.get("message", ""))
            self._mark_background, self._mark_sent = "", {}
            self._schedule_marks()

    def quit_save_started(self, entry: str) -> float | None:
        """When a ``quit_saves`` entry's work started (``stamp()``): its earliest operation's
        (``quit_entries``); None if none says."""
        starts = [save.started for save in self.quit_entries() if save.path == entry and save.started is not None]
        return min(starts) if starts else None

    def cancel_for_quit(self) -> None:
        """Quitting: stop the reads, listings and loads nothing will show, and data-root
        verification, so saves get the I/O (a save waiting for a load it doesn't join then
        starts); none of those start again (``quitting``)."""
        self.quitting = True
        self.service.set_user_hold(False)  # (The Activity window's Pause background I/O: quitting lifts it.)
        if self._root_verify_owner:
            self.service.cancel(self._root_verify_owner)
        for job in list(self.jobs.values()):
            if job.operation in ("load", "cached", "list", "details", "scan", "icons", "resolve") and not (
                    job.operation == "load" and job.saves()):
                self._cancel_job(job)
        # Nothing but saves starts now and the hold spares them (io-1): it has nothing left to hold. Lifted
        # after the cancelling, so none of the loads and scans it held starts a helper only to be stopped.
        self.resume_after_mismatch()

    def cancel(self, owner: str, operation: str | None = None, path: str | None = None) -> None:
        # A write held for an identity probe ends cancelled, as a queued helper would.
        self._drop_held(owner, {"kind": "cancelled"}, operation, path)
        for folder, (waiting, _) in list(self._deferred_saves.items()):
            if waiting == owner and operation in (None, "load") and path in (None, folder):
                del self._deferred_saves[folder]
                self._deferred_since.pop(folder, None)
                self.quitSavesChanged.emit()
        for request in list(self._deliveries):
            if request.owner == owner and (operation is None or request.operation == operation) and (path is None or request.path == path):
                self._deliveries.remove(request)
                request.cancelled.set()
                self.resultReady.emit(request, {"kind": "cancelled"})
        for job in list(self.jobs.values()):
            for key, request in list(job.subscribers.items()):
                if request.owner == owner and (operation is None or request.operation == operation) and (path is None or request.path == path):
                    del job.subscribers[key]
                    request.cancelled.set()
                    self.resultReady.emit(request, {"kind": "cancelled"})
            if not job.subscribers:
                self._forget_job(job)
                self.service.cancel(job.owner)
            elif job.owner in self._self_reported and not any(
                    subscriber.owner in self.self_reporting for subscriber in job.subscribers.values()):
                # (The GUI conversion left a pass that goes on for another owner, Live's: no longer the
                # conversion's to report, so IOService reports its end: AW-16.)
                del self._self_reported[job.owner]

    def transfer(self, owner: str, generation: int, path: str,
                 new_owner: str, new_generation: int, operation: str = "load") -> bool:
        """Move a load (or cached read) subscription to another owner without interrupting the shared job."""
        job = self.jobs.get((operation, self.key(path)))
        old = job.subscribers.get((owner, generation)) if job else None
        if job is None or old is None:
            return False
        del job.subscribers[(owner, generation)]
        old.cancelled.set()
        replaced = job.subscribers.get((new_owner, new_generation))
        if replaced:
            replaced.cancelled.set()
        request = IORequest(new_owner, new_generation, old.path, operation, old.payload, old.timeout)
        job.subscribers[(new_owner, new_generation)] = request
        self._catch_up(job, request)
        # Leaving or joining the current tab moves the load between I/O lanes.
        self.service.reschedule()
        return True

    def _catch_up(self, job: SharedJob, request: IORequest) -> None:
        self.resultReady.emit(request, {"kind": job.state, "attempt": job.attempt})
        if job.progress is not None:
            self.resultReady.emit(request, job.progress)
        if job.load_status is not None:
            self.resultReady.emit(request, job.load_status)
        if job.paused:
            self.resultReady.emit(request, {"kind": "paused"})

    def _note_self_reported(self, subscriber: str, producer: str) -> None:
        if subscriber in self.self_reporting:
            self._self_reported[producer] = None
            while len(self._self_reported) > self.MAX_SELF_REPORTED:
                self._self_reported.popitem(last=False)

    def reports_end_itself(self, producer: str) -> bool:
        """Whether the helper's request (its producer owner) works for an owner that reports the task's end
        to the Activity history itself (``self_reporting``), so IOService doesn't (AW-15); asked once, as it
        ends."""
        return self._self_reported.pop(producer, 0) is None

    def job_of(self, owner: str) -> SharedJob | None:
        """The shared job a helper's request (``owner``) works for, if it is one (memory only; the
        Activity window)."""
        return self._producers.get(owner)

    def admin_action(self, owner: str) -> str:
        """The ``cache_admin`` action a helper's request runs ("sweep", "trim"…; "" if none)."""
        return self._admin.get(owner, "")

    def finishing_of(self, owner: str) -> tuple[str, bool] | None:
        """A finished load still writing the disk cache (its job forgotten): its folder, and whether it
        is Live's new shots; None if ``owner`` is no such load."""
        path = self._finishing.get(owner)
        return None if path is None else (path, bool(self._finishing_live.get(owner)))

    def cancel_raw_fill(self, path: str) -> None:
        """Stop a folder's ``raw_fill`` (the Activity window's Cancel): it ends as ``cancelled``
        (``_on_raw_fill_event``); the folder's next save asks for it again. ``path`` as its request names it
        (``schedule_raw_fill``'s owner is made from that string)."""
        self._raw_fill_again.discard(path)
        self.service.cancel(RAW_FILL_OWNER + path)

    def raw_filling(self, owner: str) -> bool:
        """Whether a helper's request is a folder's ``raw_fill``."""
        return owner in self._raw_fills

    def load_clock(self, path: str) -> LoadClock | None:
        """The running load's clock for this folder, if it is loading."""
        job = self.jobs.get(("load", self.key(path)))
        return job.clock if job else None

    def promote(self, path: str) -> None:
        """Run this folder's queued load before other queued loads."""
        job = self.jobs.get(("load", self.key(path)))
        if job:
            self.service.promote(job.owner)

    def shutdown(self) -> None:
        # Before the service cancels the identity probe: what it held is dropped, and its end
        # launches nothing (``_probe_answered``).
        self._closing = True
        self._drop_held(None, {"kind": "cancelled"})
        self._probe_waiting.clear()
        self._probe_waiting_owners.clear()
        self._deferred_saves.clear()
        self._deferred_since.clear()
        self._sweep_timer.stop()
        self._restore_timer.stop()
        self._budget_timer.stop()
        self._marks_timer.stop()
        for owner in {r.owner for job in self.jobs.values() for r in job.subscribers.values()} | {
            r.owner for r in self._deliveries}:
            self.cancel(owner)
        self.pins.clear()
        self.datasets.clear()
        self.snapshots.clear()
        self._defaults.clear()
        self._disk_cached_paths.clear()
        self._disk_cache_writers.clear()
        self._finishing_epochs.clear()
        self._finishing_created.clear()
        self._awaiting_cached.clear()
        self._awaiting_producers.clear()
        self.mismatched.clear()
        self.allow_missing.clear()
        self._cache_states.clear()
        self._cleared_at.clear()
        self.scan_summaries.clear()
        self.metadata_notifications.clear()
        self.listing_notifications.clear()
        self.scan_histories.clear()
        self.scan_history_errors.clear()
        self.cache_read_errors.clear()
        self.folder_icons.clear()
        self._subtree_timer.stop()
        self.subtrees.clear()
        self._subtree_pending.clear()

    def clean_up_cache(self) -> None:
        """Once per session, on the local lane: delete the old diskcache folders, and cache
        files past their grace period. Later sweeps run by deadline."""
        if self._cleanup or not store_options():
            return
        self._cleanup = self.cache_admin("sweep") or "failed"
        if self._cleanup == "failed":
            self._schedule_sweep(time.time() + self.SWEEP_RETRY)
        self.restore_pending()
        self._verify_roots()

    def _verify_roots(self) -> None:
        """Check the saved volume IDs at once on the local lane (cached reads of external volumes
        wait for that), then remembered marker locations in one background source helper, which
        reuses those IDs. Asked for at startup and by listings reporting a mount table not yet
        asked about; a check already queued sees the newest table when it starts, and one asked for
        while a check runs follows it once. Never asked again because a check saw a newer table
        than the listings reported: only a new listing observation asks."""
        options = store_options()
        if not options or self.service.closed or self.quitting:
            return
        self._verify_asked = self._mounts_observed
        if self._volume_verify_owner:
            self._volumes_again = self._volumes_again or self._started_request(self._volume_verify_owner)
        else:
            self._verify_volumes(options)
        running = self._started_request(self._root_verify_owner)
        if running:
            self._markers_again = True
        elif not self._root_verify_owner:
            self._markers_wanted = True
            if not self._volume_verify_owner:
                self._verify_markers()

    def _started_request(self, owner: str) -> bool:
        return bool(owner) and any(request.owner == owner for request in self.service.active)

    def _verify_volumes(self, options: dict[str, Any]) -> None:
        self._volume_verify_owner = uuid4().hex
        if not self.service.submit(self._volume_verify_owner, 0, options["directory"], "volumes_verify",
                                   {"cache": options}):
            self._volume_verify_owner = ""

    def _verify_markers(self) -> None:
        """Queue the marker check asked for, at most every ``VERIFY_MIN_SECONDS``."""
        options = store_options()
        if (not self._markers_wanted or self._root_verify_owner or not options or self.service.closed
                or self.quitting):
            return
        wait = self._markers_started + self.VERIFY_MIN_SECONDS - stamp()
        if wait > 0:
            if not self._markers_timer.isActive():
                self._markers_timer.start(int(wait * 1000) + 1)
            return
        # The owner is known before the job can start (``_before_start`` runs as it does).
        self._root_verify_owner = uuid4().hex
        if self.service.submit(self._root_verify_owner, 0, options["directory"], "roots_verify", {"cache": options}):
            self._markers_wanted = False
            self._markers_started = stamp()
        else:
            self._root_verify_owner = ""

    def _before_start(self, request: IORequest) -> None:
        """The marker check uses the volume IDs checked last, unless a volume check still runs (it
        checks them itself then)."""
        if request.operation == "roots_verify" and request.owner == self._root_verify_owner:
            if self._volume_verify_owner or not self._volume_ids:
                request.payload.pop("volume_ids", None)
            else:
                request.payload["volume_ids"] = [list(item) for item in self._volume_ids]

    def verified_volumes(self) -> list[list[str]]:
        """For a cached read (``verified_volumes``): a disk swapped in at the same mount path and
        device would otherwise inherit the previous disk's volume hint, and show its cached data."""
        return [list(pair) for pair in self._verified_volumes]

    def sync_budget(self) -> None:
        """Make the store record the app's disk budget (``store_options``), retrying until a job
        has: a running load saves within the store's. (Settings cancelled while the store took
        an unsaved budget sends the saved one this way, set later, so it wins.)"""
        self._budget_timer.stop()
        if not store_options() or self.service.closed:
            return
        self._budget_owner = self.cache_admin("budget")
        if not self._budget_owner:
            self._budget_timer.start(int(self.SWEEP_RETRY * 1000))

    def restore_budget(self) -> None:
        """A change of the disk budget failed or was abandoned, and the store may have recorded
        it anyway: set the budget in effect again (so it is newer) and send it until it has."""
        set_disk_budget(_disk_budget)
        self.sync_budget()

    def restore_pending(self) -> None:
        """At startup: the inventory brings back saves still waiting for an answer from an
        earlier session (they would expire unasked), and the usage for the 80% pause."""
        if store_options() and not self.service.closed and not self.cache_admin("inventory"):
            self._restore_timer.start(int(self.SWEEP_RETRY * 1000))

    def cache_admin(self, action: str, **params: Any) -> str:
        """Submit a disk cache maintenance job on the local lane; its owner, or "" if it
        couldn't be queued (or the cache is off). Results arrive as ``cacheAdminResult``.

        One that removes cached data (``looks_first``) goes to the background lane instead (``cache_clear``): it
        looks for the files in their folders first, and asks (``clearAsked``) before it takes what may be the only
        copy. Work Offline refuses it (``clear_refused`` says so)."""
        options = store_options()
        if not options or self.service.closed:
            return ""
        owner = uuid4().hex
        if looks_first(action, params):
            return owner if self._submit_clear(owner, action, params) else ""
        if action in ("inventory", "folder_info"):
            # HeLab's converted TXY are measured and cleared in the temp folder too (Q27.5).
            from helab.utils.constants import DIR_TEMPS
            params.setdefault("temps", DIR_TEMPS)
        waiting = self.pending_results.get(str(params.get("pending_id") or ""), {}) if action == "adopt_result" else {}
        if waiting.get("store"):
            params["store"] = waiting["store"]  # Make room in the store it waits in, or nothing.
        payload = {"cache": options, "action": action, "params": params}
        if not (self._hold_or_submit(owner, options["directory"], "cache_admin", payload) if action == "adopt_result"
                else self.service.submit(owner, 0, options["directory"], "cache_admin", payload, priority=True)):
            logging.warning("Disk cache %s: queue full", action)
            return ""
        self._admin[owner] = action
        self._started[owner] = stamp()
        if action == "adopt_result":
            # Make room for a waiting result: it saves the result, so quitting waits for it too.
            self._result_writes[owner] = str(waiting.get("path") or "") or RESULTS_SAVING
            self.quitSavesChanged.emit()
        return owner

    def _submit_clear(self, owner: str, action: str, params: dict[str, Any]) -> bool:
        from helab.utils.constants import DIR_TEMPS
        options = store_options()
        if not options or self.service.closed or self.offline:
            return False
        if not self.service.submit(owner, int(params.get("answered") or 0), options["directory"], "cache_clear",
                                   {"cache": options, "action": action, "params": params,
                                    "temps": DIR_TEMPS}, priority=True):  # (HeLab's converted TXY may be there.)
            logging.warning("Disk cache %s: queue full", action)
            return False
        self._clears[owner] = (action, params)
        self._admin[owner] = action
        self._started[owner] = stamp()
        return True

    @property
    def clear_refused(self) -> str:
        """Why no Clear can start now, for who asks for one ("": it can)."""
        return CLEAR_OFFLINE if self.offline else ""

    def _ask_clear(self, owner: str) -> None:
        """A Clear looked, removed nothing and ended: whoever shows its list asks the user (nobody: nothing goes)."""
        if self.receivers(self.clearAsked) and not self.quitting:
            self.clearAsked.emit(owner, self._clear_asks[owner])
        else:
            self.answer_clear(owner, None)

    def clear_asked(self, owner: str) -> bool:
        """Whether this Clear still waits for the user's answer."""
        return owner in self._clear_asks

    def answer_clear(self, owner: str, delete: Sequence[str] | None, moved: Iterable[str] = ()) -> None:
        """The user's answer to ``clearAsked``: the tokens of the runs to delete all the same (the rest of the list is
        kept, the rest of the Clear goes), or None: nothing is removed. The helper looks again and deletes a run only if
        it still is exactly what was shown. ``moved``: folders (as stored) runs of the list were pointed at meanwhile:
        their cached data stays too."""
        question = self._clear_asks.pop(owner, None)
        if question is None:
            return
        action, params = self._clears.pop(owner)
        message = "" if action == "look" else CLEAR_DECLINED
        if delete is not None:
            keep = {**{str(run["key"]): str(run["why"]) for run in question["runs"] if run["token"] not in delete},
                    **dict(question["more"]), **dict.fromkeys(moved, "moved")}
            if self._submit_clear(owner, action, {**params, "answered": int(params.get("answered") or 0) + 1,
                                                    "delete": list(delete), "keep": keep}):
                return
            message = self.clear_refused or "it couldn't be queued; nothing was removed"
        self._admin.pop(owner, None)
        self._started.pop(owner, None)
        self.cacheAdminDone.emit(owner, action, message)

    def clear_kept(self, owner: str) -> tuple[int, int]:
        """While ``cacheAdminDone`` tells of a Clear: the folders whose cached data it kept, as their files weren't
        found, and as they couldn't be looked at or changed."""
        return self._clear_kept.get(owner, (0, 0))

    def repoint(self, old: str, new: str, only: Sequence[str] | None = None, *, original: bool = False) -> str:
        """Point the cached data of the folder ``old`` (its path, or its key in the store) and of those below it (``only``:
        these alone, by key) at ``new``, where its files were moved: each run whose files there are the ones HeLab read
        (``io_ops.repoint``, a background source job, refused by Work Offline). ``original``: also a run still in its old
        folder. Its owner, or "" if it couldn't be queued; ``repointed`` says what became of each run, then it ends as
        ``cache_admin``'s jobs do."""
        from helab.utils.constants import DIR_TEMPS
        options = store_options()
        if not options or self.service.closed or self.offline:
            return ""
        owner = uuid4().hex
        if not self.service.submit(owner, 0, options["directory"], "cache_repoint", {
                "cache": options, "old": old, "new": new, "only": None if only is None else list(only),
                "original": original, "temps": DIR_TEMPS}, priority=True):
            logging.warning("Disk cache repoint: queue full")
            return ""
        self._admin[owner] = "repoint"
        self._started[owner] = stamp()
        return owner

    def _runs_moved(self, event: Mapping[str, Any]) -> None:
        """Runs' cached data is another folder's now, with its flags, constants and results: what RAM knows of either
        folder's is out of date (the next listing says)."""
        for run in event["runs"]:
            if run["outcome"] != "moved":
                continue
            self._settings_moved(run["path"], run["new"])
            for path in (self.key(run["path"]), self.key(run["new"])):
                self._root_results_gone(path)
            new = self.key(run["new"])
            self._cache_states.pop(new, None)
            self._set_disk_cached(new, True, notify=True)
            if snapshot := self.snapshots.get(new):
                snapshot.checked_at = 0
            self.snapshotChanged.emit(new)
        for old, new in event["settings"]:
            self._settings_moved(old, new)

    def _settings_moved(self, *paths: str) -> None:
        for path in map(self.key, paths):
            self._root_prefs_gone(path)
            self._root_constants_gone(path)

    def purge(self, what: str, cutoff: float, include_failures: bool = False) -> str:
        """Settings › Cache's Remove old … of cached data, TXY data, raw pulses or everything (``what``; asked
        first): the folders are looked at, so only copies stay (``io_ops.purge``, a background source job, refused
        by Work Offline). Its owner, or "" if it couldn't be queued; it ends as ``cache_admin``'s jobs do."""
        from helab.utils.constants import DIR_TEMPS
        options = store_options()
        if not options or self.service.closed or self.offline:
            return ""
        owner = uuid4().hex
        if not self.service.submit(owner, 0, options["directory"], "cache_purge", {
                "cache": options, "what": what, "cutoff": cutoff, "include_failures": include_failures,
                "temps": DIR_TEMPS},
                priority=True):
            logging.warning("Disk cache purge: queue full")
            return ""
        self._admin[owner] = "purge"
        self._started[owner] = stamp()
        return owner

    def folder_info(self, path: str) -> str:
        """Ask for Folder info's read of ``path`` (``cache_admin`` "folder_info", local lane; the store and HeLab's
        converted-TXY index, never the folder): its owner, or "" if it couldn't be queued (or the cache is off). The
        answer comes as ``folderInfoRead``; the job's end as ``cacheAdminDone``."""
        return self.cache_admin("folder_info", path=path, verified_volumes=self.verified_volumes())

    def clear_folder(self, path: str, part: str) -> str:
        """Folder info's per-folder Clears (Q~6, Q64.6 b; the user confirmed): ``part`` "raw" (the folder's cached raw
        pulses), "results" (its saved results) or "converted" (HeLab's converted TXY of it, never TXY beside the raw
        files). Each goes through the store's own removal for those paths (fenced, so a save running can't bring them
        back), keyed by the volumes verified this session as its read is, sends ``removed`` and ends with
        ``cacheAdminDone``; its owner, or "" if it couldn't be queued."""
        volumes = self.verified_volumes()
        if part == "raw":
            return self.cache_admin("clear_raw", paths=[path], verified_volumes=volumes)
        if part == "results":
            return self.cache_admin("clear_results", paths=[path], verified_volumes=volumes)
        if part == "converted":
            return self.cache_admin("clear_converted_txy", path=path, verified_volumes=volumes)
        raise ValueError(f"Unknown folder Clear: {part}")

    # Saved analysis results (result caching R2): reads and saves on the local lane, never of a
    # source folder. The plot that asked gets the helper's events through ``resultReady`` under
    # the owner it gave; the disk usage they report is noted here (results count toward the disk
    # budget, Tony 2026-10-22).

    def result_cache_off(self, path: str) -> str:
        """Why ``path`` keeps results in RAM only, as far as this session knows ("" when it may have
        a disk cache: a helper finds out). The disk cache off, no data root, a pending duplicate."""
        if not store_options():
            return "the disk cache is off"
        if self.no_root(path):
            return "no .helab-root found here or above"
        if self.pending_root(path) is not None:
            return "this .helab-root is also at another location"
        return ""

    def find_result(self, owner: str, path: str, lookup: str, family: str = "") -> bool:
        """Ask for ``path``'s result saved under ``lookup`` (else, with ``family``, an outdated one):
        ``result_found``, ``result_missing`` or ``error``, with the save guard a save of the run
        takes. False if it can't be asked (no disk cache for the folder, HeLab quitting)."""
        options = store_options()
        if not options or self.service.closed or self.quitting or self.result_cache_off(path):
            return False
        if not self.service.submit(owner, 0, self.key(path), "result_find",
                                   {"cache": options, "lookup": lookup, "family": family,
                                    "verified_volumes": self.verified_volumes()}, priority=True):
            return False
        self._result_ops[owner] = (self.key(path), stamp(), lookup)
        return True

    def save_result(self, owner: str, path: str, packed: bytes, *, lookup: str, family: str, record: Any,
                    analysis_id: str, action: str, computed_at: float, guard: Any, label: str = "") -> bool:
        """Save a run's packed result (``result_codec.pack``) under the guard its lookup gave:
        ``result_saved`` or ``result_not_saved``. False if it can't be asked."""
        options = store_options()
        if not options or self.service.closed or self.quitting or self.result_cache_off(path):
            return False
        if not self._hold_or_submit(owner, self.key(path), "result_save",
                                    {"cache": options, "lookup": lookup, "family": family, "record": record,
                                     "analysis_id": analysis_id, "action": action, "computed_at": computed_at,
                                     "guard": guard, "label": label, "verified_volumes": self.verified_volumes()},
                                    blob=packed):
            return False
        self._result_ops[owner] = (self.key(path), stamp(), lookup)
        self._result_writes[owner] = self.key(path)
        self.quitSavesChanged.emit()
        return True

    def _on_result_event(self, producer: IORequest, event: dict[str, Any]) -> None:
        if event["kind"] in ("done", "error", "cancelled") and self._result_writes.pop(producer.owner, None) is not None:
            self.quitSavesChanged.emit()  # (Its helper has ended: the save is in the store, or never will be.)
        # Its store first (``store_answer``): from another one, nothing in it counts.
        in_use = self._answered_from(event)
        if in_use:
            self._note_usage(event.get("usage"), event.get("usage_seq"))
            if "next_deadline" in event:
                # A save that replaced or refused a result retired its file; a waiting one expires.
                self._schedule_sweep(event["next_deadline"])
        path, started, _ = self._result_ops.get(producer.owner, ("", stamp(), ""))
        if not in_use and event["kind"] in ("result_found", "result_missing", "result_saved", "result_pending"):
            # From a store the cache folder may not hold: what it found or saved may not be in the
            # store in use, and its guard means nothing there.
            event = self._replaced_store_result(event)
        elif (event["kind"] in ("result_found", "result_saved", "result_pending")
                and self._removed_after(started, "results", path)):
            # A Clear cached analysis (all, the root's, a purge) since it was asked: what it found or
            # saved is gone, and its guard, taken before, would never save. Never shown as current.
            event = self._stale_result(event)
        elif event["kind"] == "result_found" and str(event.get("result_id") or "") in self._evicted:
            # Make room evicted that very row since it was read: not found, so the run computes and
            # saves anew (an eviction fences nothing: the save checks the budget like any other).
            event = {"kind": "result_missing", "evicted": True, **({"guard": event["guard"]} if "guard" in event else {})}
        elif event["kind"] == "result_saved" and str(event.get("result_id") or "") in self._evicted:
            # Saved, then evicted by Make room (as the oldest shown) before this arrived: not on disk.
            event = {"kind": "result_not_saved", "reason": "evicted", "bytes": int(event.get("bytes") or 0),
                     "budget": None, "message": "Make room removed it again"}
        elif event["kind"] == "result_pending" and str(event.get("pending_id")) in self._pending_gone:
            # Already answered when this arrives (as the startup inventory's question): never asked
            # again nor waited for, but not saved by this save.
            event = {"kind": "result_not_saved", "reason": "dropped", "bytes": int(event.get("bytes") or 0),
                     "budget": event.get("budget"), "message": "already answered"}
        if event["kind"] == "result_saved" and path and isinstance(event.get("folder_results"), dict):
            self._note_result_counts({path: event["folder_results"]})
        if event["kind"] == "result_pending" and event.get("pending_id") not in self._pending_gone:
            # Doesn't fit the disk budget: asked (Make room or Discard) with the dataset saves.
            self.pending_results[str(event["pending_id"])] = {**event, "result": True, "reason": "over_budget",
                                                              "created_at": time.time()}
            self._pending_result_added[str(event["pending_id"])] = stamp()
            self.pendingSavesChanged.emit()
        while len(self._result_ops) > self.MAX_RESULT_OPS:
            self._result_ops.popitem(last=False)
        self.resultReady.emit(producer, event)

    def analysis_cached(self, path: str) -> tuple[int, int] | None:
        """The folder's saved analysis results that reuse will use: (count, bytes), None if none,
        not known, reuse is off or the folder is set to Don't cache (the helper refuses its reuse
        then). Memory only (row rendering)."""
        if not self.result_reuse or self.result_cache_off(path) or self.folder_prefs(path)["no_cache"]:
            return None
        entry = self.result_counts.get(self.key(path))
        return (entry[0], entry[1]) if entry is not None and entry[0] > 0 else None

    def set_result_reuse(self, on: bool) -> None:
        """Settings → Cache › Reuse saved analysis results changed."""
        if on != self.result_reuse:
            self.result_reuse = on
            self.resultCountsChanged.emit(None)

    def _note_result_counts(self, counts: Mapping[str, Any], started: float | None = None) -> None:
        """Measured saved-result counts by folder (``ResultCountField`` each), kept unless a newer
        measurement of the same store is known or, asked at ``started``, a removal came since."""
        changed: list[str] = []
        for path, value in counts.items():
            if not isinstance(value, dict):
                continue
            seq: Any = value.get("seq")
            try:
                count, size = int(value["count"]), int(value["bytes"])
                order = (str(seq[0]), int(seq[1]))
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if not self.store_answer(order[0]):
                continue  # Measured in a store not in use.
            key = self.key(path)
            if started is not None and self._removed_after(started, "results", key):
                continue
            old = self.result_counts.get(key)
            if old is not None and old[2] is not None and old[2][0] == order[0] and order[1] < old[2][1]:
                continue  # Measured before the one kept.
            self.result_counts[key] = (count, size, order)
            self.result_counts.move_to_end(key)
            if old is None or old[:2] != (count, size):
                changed.append(key)
        while len(self.result_counts) > self.MAX_ENTRIES:
            self.result_counts.popitem(last=False)
        if changed:
            self.resultCountsChanged.emit(changed)

    def _results_evicted(self, evicted: list[Any]) -> None:
        """Make room removed these old saved results ([folder, lookup, result_id] each) for a waiting
        one: reads of those rows aren't current, plots showing them say RAM only. Everything else is
        untouched (no epoch moved): their folders' other results, and every save and waiting result,
        a newer copy of those keys' included (saved, it has another result_id)."""
        ids = [str(item[2]) for item in evicted if isinstance(item, (list, tuple)) and len(item) > 2]
        for result_id in ids:
            self._evicted[result_id] = None
            self._evicted.move_to_end(result_id)
        while len(self._evicted) > self.MAX_RESULT_OPS:
            self._evicted.popitem(last=False)
        self.resultsEvicted.emit(ids)

    def _results_store_replaced(self, store: str) -> None:
        """Another store replaced the one in use (now ``store``, ``store_answer``): the old one's saved
        results and the results waiting there are gone with it. Plots say RAM only (``cacheRemoved``, as a
        clear), rows drop their badge until the new store is listed."""
        counted = [path for path, entry in self.result_counts.items() if entry[2] is None or entry[2][0] != store]
        for path in counted:
            del self.result_counts[path]
        if counted:
            self.resultCountsChanged.emit(None)
        gone = {pending_id for pending_id, entry in self.pending_results.items() if entry.get("store") != store}
        for pending_id in gone:
            self.resultPendingAnswered.emit(pending_id, False, "", PENDING_STORE)
        if gone:
            self._forget_pending(gone)
            self.pendingSavesChanged.emit()
        self.cacheRemoved.emit(None, ["results"])

    def _replaced_store_result(self, event: dict[str, Any]) -> dict[str, Any]:
        """An answer to a result read or save from a store not in use (``store_answer``): nothing
        found (and no guard: a save of the run would check it against another store), or not saved."""
        if event["kind"] in ("result_found", "result_missing"):
            return {"kind": "result_missing", "stale": True}
        return {"kind": "result_not_saved", "reason": "store_replaced", "bytes": int(event.get("bytes") or 0),
                "budget": event.get("budget"), "message": "the disk cache was recreated before saving completed"}

    def _stale_result(self, event: dict[str, Any]) -> dict[str, Any]:
        """The answer to a result read or save that a removal made stale: nothing found (and no guard:
        a save of the run would be refused), or not saved."""
        if event["kind"] == "result_found":
            return {"kind": "result_missing", "stale": True}
        if event["kind"] == "result_pending" and event.get("pending_id"):
            # Its guard predates the removal, so Make room would be refused: dropped, not asked.
            self._forget_pending({str(event["pending_id"])})
            self.cache_admin("discard_result", pending_id=str(event["pending_id"]))
        return {"kind": "result_not_saved", "reason": "cleared", "bytes": int(event.get("bytes") or 0),
                "budget": event.get("budget"),
                "message": "Cached analysis was cleared before saving completed"}

    def _schedule_sweep(self, deadline: object) -> None:
        """Keep one timer for the earliest cleanup deadline any helper reported."""
        if not isinstance(deadline, (int, float)) or not math.isfinite(deadline) or self.service.closed:
            return
        if self._sweep_deadline is not None and self._sweep_timer.isActive() and self._sweep_deadline <= deadline:
            return
        self._sweep_deadline = float(deadline)
        self._sweep_timer.start(int(min(max(0.0, deadline - time.time()), 24 * 3600) * 1000) + 1000)

    def _sweep_due(self) -> None:
        self._sweep_deadline = None
        if store_options() and not self.cache_admin("sweep"):
            self._schedule_sweep(time.time() + self.SWEEP_RETRY)  # Queue full: try again shortly.

    def _note_usage(self, usage: object, seq: object) -> None:
        """A helper measured the disk cache's live usage; keep the newest measurement, by the
        store's write count when it was taken. Only the store in use's (``store_answer``: another
        store's usage counts for nothing, and a change of store forgets the old one's)."""
        if (not isinstance(usage, int) or isinstance(usage, bool) or not isinstance(seq, (list, tuple))
                or len(seq) != 2 or not isinstance(seq[0], str) or not isinstance(seq[1], int)):
            return
        store_id, writes = seq
        if not self.store_answer(store_id):
            return
        if self._usage_seq is not None and self._usage_seq[0] == store_id and writes < self._usage_seq[1]:
            return
        self._usage_seq = (store_id, writes)
        self.disk_usage = usage
        self.update_auto_load_pause()

    def disk_nearly_full(self) -> bool:
        """Usage is at least 80% of the budget (whether or not the user chose to ignore it)."""
        budget = store_options().get("budget")
        return bool(self.disk_usage is not None and budget and self.disk_usage >= APPROVAL_SHARE * budget)

    def update_auto_load_pause(self) -> None:
        """Re-decide the 80% pause after a new usage or budget. Ask once per crossing; after
        Ignore, only when usage rises another ``IGNORE_STEP`` of the budget."""
        full = self.disk_nearly_full()
        ignored = (full and self._full_ignored_until is not None and self.disk_usage is not None
                   and self.disk_usage < self._full_ignored_until)
        paused = full and not ignored
        if not full:
            self._full_warned = False
        warn = paused and not self._full_warned
        if warn:
            self._full_warned = True
        if paused != self.auto_load_paused:
            self.auto_load_paused = paused
            self.autoLoadPauseChanged.emit(paused)
        if warn:
            self.diskNearlyFull.emit()

    def ignore_disk_nearly_full(self) -> None:
        """Keep loading automatically this session, until usage rises another 10% of the budget."""
        budget = store_options().get("budget") or 0
        if self.disk_usage is not None:
            self._full_ignored_until = self.disk_usage + self.IGNORE_STEP * budget
        self._full_warned = False
        self.update_auto_load_pause()

    def removed(self, paths: list[str] | None, kinds: list[str]) -> None:
        """Forget what a disk cache removal took away: ``paths`` (None: every path) of ``kinds``.
        (Make room's eviction of saved results isn't one: ``_results_evicted``.)

        Cache flags and dates, saved summaries, histories and subfolder statuses go;
        datasets in RAM stay loaded but are no longer marked as cached. Results read
        before the removal are ignored when they arrive (see ``_removed_since``).
        """
        now = stamp()
        keys = None if paths is None else [self.key(path) for path in paths]
        for kind in kinds:
            if keys is None:
                self._removed_all[kind] = now
            else:
                for path in keys:
                    self._removed_paths[(kind, path)] = now
                    self._removed_paths.move_to_end((kind, path))
        while len(self._removed_paths) > self.MAX_ENTRIES:
            self._removed_paths.popitem(last=False)

        def selected(known: Any) -> list[str]:
            return list(known) if keys is None else [path for path in keys if path in known]
        if "results" in kinds:
            # The folders' saved results are gone; a measurement from before is ignored (by its
            # job's start: ``_fresh_entry``, ``_removed_after``), any later one taken.
            cleared = selected(self.result_counts)
            for path in cleared:
                self.result_counts[path] = (0, 0, None)
            if cleared:
                self.resultCountsChanged.emit(None if keys is None else cleared)
            # Results waiting for an answer go with the saved ones of their folders.
            gone = {pending_id for pending_id, entry in self.pending_results.items()
                    if keys is None or self.key(str(entry.get("path", ""))) in keys}
            for pending_id in gone:
                self.resultPendingAnswered.emit(pending_id, False, "", PENDING_CLEARED)
            self._forget_pending(gone)
        if "datasets" in kinds:
            # The store drops the folders' pending saves with their data.
            self._forget_pending({entry["pending_id"] for path, entry in self.pending_saves.items()
                                  if (keys is None or path in keys) and entry.get("pending_id")})
            for path in selected({*self._disk_cached_paths, *self._cache_states}):
                self._cache_states[path] = CacheStatus()
                self._set_disk_cached(path, False, notify=True)
            for entry in self.datasets.values():
                if keys is None or entry.path in keys:
                    entry.metadata.update(disk_cached=False, cache_info={})
            for path in selected(self.snapshots):
                if "disk_cached" in self.snapshots[path].status:
                    self.snapshots[path].status = {**self.snapshots[path].status, "disk_cached": False,
                                                   "cache_info": {}}
            self.pendingSavesChanged.emit()
            # Without its cached data, a mismatched folder simply loads as it is.
            resolved = selected(self.mismatched)
            for path in resolved:
                del self.mismatched[path]
            if resolved:
                self.mismatchesChanged.emit()
        if "summaries" in kinds:
            for path in selected(self.scan_summaries):
                del self.scan_summaries[path]
        if "histories" in kinds:
            for path in selected(self.scan_histories):
                del self.scan_histories[path]
                self.scan_history_errors.pop(path, None)
                self.scanHistoryChanged.emit(path)
        if "subtrees" in kinds:
            if self._subtree_writer:
                # Its batch was derived before the clear and its guard may be taken after it.
                self.service.cancel(self._subtree_writer)
            for path in selected({*self.subtrees, *self._subtree_pending}):
                self.subtrees.pop(path, None)
                self._subtree_pending.pop(path, None)
                self.subtreeChanged.emit(path)
        # Snapshots replayed to tabs later must not bring the removed fields back.
        stale = [key for kind in kinds for key in ENTRY_KEYS.get(kind, ())]
        for snapshot in self.snapshots.values():
            if any(key in entry for entry in snapshot.entries for key in stale):
                snapshot.entries = tuple(
                    {key: value for key, value in entry.items() if key not in stale}
                    if keys is None or entry["path"] in keys else entry for entry in snapshot.entries)
        self.cacheRemoved.emit(keys, list(kinds))

    def _fresh_entry(self, job: SharedJob, entry: dict[str, Any]) -> dict[str, Any]:
        """A listing entry without saved fields read before they were removed."""
        stale = [key for kind, keys in ENTRY_KEYS.items() if self._removed_since(job, kind, entry["path"])
                 for key in keys if key in entry]
        return {key: value for key, value in entry.items() if key not in stale} if stale else entry

    def _forget_pending(self, pending_ids: set[str]) -> None:
        """Drop pending saves the store no longer has (answered, superseded or expired); a late
        event naming one of them never brings it back."""
        for pending_id in pending_ids:
            self._pending_gone[pending_id] = None
            self._pending_gone.move_to_end(pending_id)
        while len(self._pending_gone) > self.MAX_ENTRIES:
            self._pending_gone.popitem(last=False)
        gone = [path for path, entry in self.pending_saves.items() if entry.get("pending_id") in pending_ids]
        for path in gone:
            del self.pending_saves[path]
            self._pending_changed[path] = stamp()
        results = [pending_id for pending_id in self.pending_results if pending_id in pending_ids]
        for pending_id in results:
            del self.pending_results[pending_id]
        for pending_id in pending_ids:
            self._pending_result_added.pop(pending_id, None)
        if gone or results:
            self.pendingSavesChanged.emit()

    def _hold_pending(self, path: str, event: dict[str, Any]) -> bool:
        """A load's save waits for the user's answer, unless the store already moved past it:
        the save was answered or superseded, or a later job's save outcome already arrived."""
        job_seq = int(event.get("job_seq", 0))
        current = self.pending_saves.get(path)
        if (event.get("pending_id") in self._pending_gone or job_seq <= self._save_seq.get(path, 0)
                or current is not None and current.get("job_seq", 0) >= job_seq):
            return False
        self._save_seq[path] = job_seq
        self.pending_saves[path] = dict(event)
        self._pending_changed[path] = stamp()
        self.pendingSavesChanged.emit()
        return True

    def _removed_since(self, job: SharedJob, kind: str, path: str) -> bool:
        """A job that started before a removal of ``kind`` may report what was removed."""
        return self._removed_after(job.created, kind, path)

    def _removed_after(self, started: float, kind: str, path: str) -> bool:
        removed = max(self._removed_all.get(kind, float("-inf")),
                      self._removed_paths.get((kind, path), float("-inf")))
        return started < removed

    def _on_admin_event(self, producer: IORequest, event: dict[str, Any]) -> None:
        action = self._admin[producer.owner]
        kind = event["kind"]
        if producer.owner == self._probe_owner and kind in ("admin_result", "error", "cancelled"):
            # The cache folder said which store it holds (``store_answer``), or couldn't.
            self._probe_answered(str(event.get("store") or "") if kind == "admin_result" else "",
                                 str(event.get("message") or kind))
        # Its store first (``store_answer``): from another one, nothing in it counts.
        in_use = self.store_answer(event["inventory"].get("store_id")) if kind == "inventory" else (
            self._answered_from(event))
        if in_use:
            if "next_deadline" in event:
                self._schedule_sweep(event["next_deadline"])
            self._note_usage(event.get("usage"), event.get("usage_seq"))
        if kind == "folder_prefs":
            self.remember_prefs(event["path"], event["prefs"])
            return
        if kind == "folder_choices":
            self.remember_choices(event["path"], event["choices"])
            return
        if kind == "clear_question":
            self._clear_asks[producer.owner] = event
            return
        if kind == "folder_info":
            self.folderInfoRead.emit(producer.owner, event)
            return
        if kind == "repointed":
            self._runs_moved(event)
            self.repointed.emit(producer.owner, event)
            return
        if kind == "convert_prefs":
            self._remember_convert_prefs(event["path"], event["prefs"])
            return
        if kind == "folder_constants":
            write = self._constant_writes.get(producer.owner)
            for folder, reason in dict(event.get("session_only") or {}).items():
                # No data root after all: kept for this session, and said so (until it has one).
                self.constants_unsaved[str(folder)] = str(reason)
                self._session_constants.add(str(folder))
                if write is not None and write[0] == folder:
                    del self._constant_writes[producer.owner]
                    self.quitSavesChanged.emit()
                self.constantsChanged.emit(str(folder))
            self._remember_constant_folders(event.get("folders"), known=True)
            return
        if kind == "presets" and producer.owner in self._preset_jobs:
            self._on_presets(producer, event, in_use)
            return
        if kind == "prefs_cleared":
            # As of the Clear's own time: a choice saved after it (arriving first) stays.
            cleared = {"no_cache": False, "no_auto_load": False, "set_at": float(event.get("set_at", 0))}
            for path in {*event["paths"], *self.prefs}:
                self.remember_prefs(path, cleared)
            for path in {*event["paths"], *self.convert_prefs}:
                self._remember_convert_prefs(path, {"write_beside": False, "set_at": cleared["set_at"]})
            return
        if kind == "removed" and isinstance(event.get("evicted"), list):
            self._results_evicted(event["evicted"])
            return
        if kind == "removed":
            self.removed(event["paths"], event["kinds"])
            return
        started = self._started.get(producer.owner, 0.0)
        # A newer inventory of the same store was already applied, or it is of a store not in use:
        # stale, for the cache and its viewers.
        inventory_store = str(event["inventory"].get("store_id") or "") if kind == "inventory" else ""
        stale = kind == "inventory" and (not in_use or started < self._inventory_started.get(
            inventory_store, float("-inf")))
        if stale:
            pass
        elif kind == "inventory":
            self._inventory_started[inventory_store] = started
            # First: the questions about its pending saves show this usage.
            self._note_usage(event["inventory"].get("usage"), event["inventory"].get("usage_seq"))
            # The store's list is the truth; keep what events added (e.g. a room plan) for the same
            # save, and leave out saves a removal since then took away.
            # Folders whose pending save an event changed after this inventory was requested keep
            # that newer state.
            snapshot = {self.key(entry["path"]): entry for entry in event["inventory"]["pending"]
                        if entry["pending_id"] not in self._pending_gone
                        and not self._removed_after(started, "datasets", self.key(entry["path"]))}
            merged: dict[str, dict[str, Any]] = {}
            for path in {*self.pending_saves, *snapshot}:
                current = self.pending_saves.get(path)
                if self._pending_changed.get(path, float("-inf")) > started:
                    if current is not None:
                        merged[path] = current
                elif path in snapshot:
                    same = current is not None and current.get("pending_id") == snapshot[path]["pending_id"]
                    merged[path] = {**(current if same and current else {}), **snapshot[path]}
                    # Its job_seq orders it against late events, as for one an event added.
                    self._save_seq[path] = max(self._save_seq.get(path, 0), int(snapshot[path].get("job_seq", 0)))
            self.pending_saves = merged
            # Waiting results (R2): the store's list, with what events added for the same one.
            # Each tagged with its store: it waits there (Make room names it; another store drops it).
            waiting = {str(entry["pending_id"]): {**entry, "store": inventory_store}
                       for entry in event["inventory"].get("pending_results") or ()
                       if entry["pending_id"] not in self._pending_gone
                       and not self._removed_after(started, "results", self.key(entry["path"]))}
            merged_results = {pending_id: {**self.pending_results.get(pending_id, {}), **entry}
                                  for pending_id, entry in waiting.items()}
            # Those an event added after this inventory was asked for stay (the store has them too).
            for pending_id, entry in self.pending_results.items():
                if pending_id not in merged_results and self._pending_result_added.get(
                        pending_id, float("-inf")) > started:
                    merged_results[pending_id] = entry
            self.pending_results = merged_results
            self.pendingSavesChanged.emit()
            self._schedule_sweep(event["inventory"].get("next_deadline"))
            self._note_legacy(event["inventory"].get("legacy"))
            self._note_kept(event["inventory"].get("kept_stores"))
        elif kind == "admin_result" and action in ("legacy_choice", "clear_legacy"):
            self._note_legacy(event.get("legacy"))
        elif kind == "admin_result" and action in ("adopt", "discard"):
            # Matched by pending_id: a late answer about an older save never touches a newer one.
            pending_id = producer.payload["params"].get("pending_id")
            held = next((path for path, entry in self.pending_saves.items()
                         if entry.get("pending_id") == pending_id), None)
            if event.get("adopted") is False and event.get("room") is not None:
                # Still waiting: it no longer fits, so the answer is Make room or Don't cache.
                if held:
                    self.pending_saves[held] = {**self.pending_saves[held], "reason": "over_budget",
                                                "room": event["room"]}
            elif pending_id:
                # Adopted, discarded, or rejected: either way the store no longer has it.
                self._forget_pending({pending_id})
                if held and not event.get("adopted"):
                    # Not cached this time, by the user's answer; the data stays in RAM.
                    self._cache_states.setdefault(held, CacheStatus()).error = ""
                    self.diskCacheChanged.emit(held)
            if event.get("adopted") and event.get("path") and not self._removed_after(
                    started, "datasets", self.key(event["path"])):
                adopted = self.key(event["path"])
                state = self._cache_states.setdefault(adopted, CacheStatus())
                state.info, state.error = dict(event.get("cache_info") or {}), ""
                self._set_disk_cached(adopted, True, notify=True)
            self.pendingSavesChanged.emit()
        elif kind == "admin_result" and action in ("adopt_result", "discard_result"):
            pending_id = str(producer.payload["params"].get("pending_id") or "")
            if event.get("adopted") is False and event.get("room") is not None and pending_id in self.pending_results:
                # Still waiting: Make room wasn't enough or changed; asked again with the new plan (a
                # plan from a store not in use changes nothing: the question stays as it was).
                if in_use:
                    self.pending_results[pending_id] = {**self.pending_results[pending_id], "room": event["room"]}
            elif pending_id:
                self._forget_pending({pending_id})
                # Saved, unless a Clear cached analysis (all, the root's, a purge) of its folder came since
                # Make room was asked, or another Make room evicted that very row (by its id; a newer
                # copy has another): its acknowledgement then names a row that is gone.
                saved_now = (bool(event.get("adopted")) and in_use
                             and str(event.get("result_id") or "") not in self._evicted
                             and not self._removed_after(started, "results", self.key(str(event.get("path") or ""))))
                if isinstance(event.get("folder_results"), dict):
                    self._note_result_counts(event["folder_results"], started)
                self.resultPendingAnswered.emit(pending_id, saved_now,
                                                str(event.get("result_id") or "") if saved_now else "",
                                                "" if saved_now else PENDING_DISCARDED
                                                if action == "discard_result" else PENDING_NOT_SAVED)
            self.pendingSavesChanged.emit()
        elif kind == "swept":
            expired: set[str] = {str(pending_id) for pending_id in event.get("expired_ids") or ()}
            for pending_id in expired & set(self.pending_results):
                self.resultPendingAnswered.emit(pending_id, False, "", PENDING_EXPIRED)
            self._forget_pending(expired)
            logging.info("Disk cache cleanup: %s", event)
            self._note_kept(event.get("kept_stores"))
        elif kind in ("error", "cancelled"):
            logging.warning("Disk cache %s: %s", action, event.get("message", "Cancelled"))
        if action == "folder_choice" and kind == "admin_result" and isinstance(raw := event.get("folder_raw"), dict) \
                and int(raw.get("shots") or 0) and (asker := self._choice_owners.get(producer.owner)):
            # S4~1: the folder now keeps no raw pulses; the tab that chose it offers to remove those it has.
            self.rawRemovalOffered.emit(asker, self._choice_writes.get(producer.owner, ""), int(raw.get("bytes") or 0),
                                        int(raw.get("only_copy") or 0))
        if kind in ("inventory", "admin_result", "swept", "error", "cancelled") and not stale:
            self.cacheAdminResult.emit(action, event)
        if kind == "admin_result" and producer.owner in self._clears:
            self._clear_kept[producer.owner] = (int(event.get("kept_gone") or 0), int(event.get("kept_away") or 0))
        if kind == "done" and producer.owner in self._clear_asks:
            self._ask_clear(producer.owner)
            return
        if kind in ("done", "error", "cancelled"):
            self._clears.pop(producer.owner, None)
            self._clear_asks.pop(producer.owner, None)
            self._admin.pop(producer.owner, None)
            self._started.pop(producer.owner, None)
            self._choice_writes.pop(producer.owner, None)
            self._choice_owners.pop(producer.owner, None)
            write = self._pref_writes.pop(producer.owner, None)
            if write is not None and kind != "done":
                self._prefs_not_saved(write[0], write[1], str(event.get("message") or "the save was cancelled"),
                                      write[2])
            constants_write = self._constant_writes.pop(producer.owner, None)
            if constants_write is not None and kind != "done":
                message = str(event.get("message") or "the save was cancelled")
                if constants_write[2] == AUTOMATIC_SAVE:
                    self._automatic_save_failed(constants_write[0], message)
                else:
                    self._constants_not_saved(*constants_write[:2], message, constants_write[2])
            if self._result_writes.pop(producer.owner, None) is not None:
                self.quitSavesChanged.emit()  # (Make room for a result has ended.)
            if write is not None or constants_write is not None:
                self.quitSavesChanged.emit()
            if producer.owner in self._preset_jobs:
                self._preset_job_ended(producer, kind, event)
            if producer.owner == self._budget_owner:
                self._budget_owner = ""
                if kind != "done":
                    self._budget_timer.start(int(self.SWEEP_RETRY * 1000))  # Not recorded: again.
            clears, chosen_at = self._pref_clears.pop(producer.owner, ("", 0.0))
            choice = self.prefs.get(clears) or {}
            # (Its flag too: Windows' clock can give two choices one time.)
            if clears and kind == "done" and not self.quitting and choice.get("no_cache") \
                    and float(choice.get("set_at", 0.0)) == chosen_at:
                # Don't cache is saved, so no load saves it again: now its cached data goes, as a Clear, while that is
                # still the choice (the store checks it again as each part goes).
                self.cache_admin("clear_folder", paths=[clears], chosen_at=chosen_at,
                                 verified_volumes=self.verified_volumes())
            self.cacheAdminDone.emit(producer.owner, action,
                                     "" if kind == "done" else str(event.get("message") or "Cancelled"))
            self._clear_kept.pop(producer.owner, None)

    def _on_root_event(self, producer: IORequest, event: dict[str, Any]) -> bool:
        """Data roots and mount tables, from whichever helper reports them; True: nothing else
        to do with the event (``mounts_seen``)."""
        if isinstance(event.get("data_root"), dict):
            # The root of the folder listed, checked or loaded, wherever its root folder is.
            self._root_reported(event["data_root"])
        if event["kind"] == "root_duplicate":
            self._root_duplicate(event)
        elif event["kind"] == "root_confirmed":
            self._duplicate_settled(str(event["location"]))
            if event.get("path"):
                self._root_seen(str(event["path"]), str(event["uuid"]), str(event.get("label", "")))
                self.rootDecided.emit([str(event["path"])])
        elif event["kind"] == "root_reassigned":
            duplicate = str(producer.payload.get("duplicate", ""))
            self._duplicate_settled(duplicate, *event.get("moved", []))
            self.rootDecided.emit([str(path) for path in dict.fromkeys((producer.path, event.get("kept") or ""))
                                   if path])
        elif event["kind"] == "root_removed":
            self.rootDecided.emit([str(event["path"])])
        elif event["kind"] in ("root_found", "root_created", "root_adopted") and event.get("location"):
            self._duplicate_settled(str(event["location"]))
        if event["kind"] in ("root_found", "root_created", "root_adopted"):
            self._root_seen(str(event["path"]), str(event["uuid"]), str(event["label"]))
        if event["kind"] == "root_changed":
            if str(event["path"]) not in self.data_roots:
                # A root this session hadn't seen at that folder: what RAM holds there came from
                # whichever root was nearest, gone too. (A known one: ``_root_seen``/``_root_gone``.)
                self._root_constants_gone(str(event["path"]))
                self._root_prefs_gone(str(event["path"]))
                self._root_results_gone(str(event["path"]))
            if event.get("location"):
                self._duplicate_settled(str(event["location"]))  # Forgotten, removed or replaced.
            if "uuid" in event:
                self._root_seen(str(event["path"]), str(event["uuid"]), str(event["label"]))
            else:
                self._root_gone(str(event["path"]))
            root_path = str(event["path"])
            known = ({root_path, *self._cache_states, *self.scan_summaries,
                      *self.scan_histories, *self.subtrees, *self._disk_cached_paths})
            affected = [path for path in known if path == root_path or path.startswith(root_path.rstrip("/\\") + os.sep)]
            self.removed(affected, list(KINDS))
        if event["kind"] == "mounts_seen":
            self._mounts_observed = tuple(tuple(pair) for pair in event["mounts"])
            # A mount gone since may come back as another disk: verified again first.
            self._verified_volumes = tuple(pair for pair in self._verified_volumes
                                           if pair in self._mounts_observed)
            if self._mounts_observed not in (self._roots_mounts, self._verify_asked):
                self._verify_roots()
            elif self._mounts_observed == self._roots_mounts:
                # The table the last check saw: covered, so a later change back is new again.
                self._verify_asked = self._mounts_observed
            return True
        return False

    def _on_verification_event(self, producer: IORequest, event: dict[str, Any]) -> bool:
        """The local-lane volume and data-root verifications; True if ``producer`` is one."""
        if producer.owner == self._volume_verify_owner:
            if event["kind"] == "volumes_verified":
                self._verified_volumes = tuple(tuple(pair) for pair in event["volumes"])
                self._volume_ids = tuple((str(path), str(source), str(identifier))
                                         for path, source, identifier in event.get("ids", ()))
                self.volumesVerified.emit()
            elif event["kind"] in ("error", "cancelled"):
                logging.warning("Volume verification: %s", event.get("message", "Cancelled"))
                self._verify_asked = None  # The next listing asks again.
                self._volume_ids = ()
            if event["kind"] in ("done", "error", "cancelled"):
                self._volume_verify_owner = ""
                options = store_options()
                if self._volumes_again and options and not self.quitting:
                    self._volumes_again = False
                    self._verify_volumes(options)
                else:
                    self._verify_markers()
            return True
        if producer.owner == self._root_verify_owner:
            if event["kind"] == "volumes_verified":
                self._verified_volumes = tuple(tuple(pair) for pair in event["volumes"])
                self.volumesVerified.emit()
            elif event["kind"] == "roots_verified":
                self._roots_mounts = tuple(tuple(pair) for pair in event["mounts"])
            elif event["kind"] == "removed":
                self.removed(event.get("paths"), event["kinds"])
            elif event["kind"] in ("error", "cancelled"):
                logging.warning("Data-root verification: %s", event.get("message", "Cancelled"))
                self._verify_asked = None  # The next listing asks again (no retry before it).
            if event["kind"] in ("done", "error", "cancelled"):
                self._root_verify_owner = ""
                # Once, for a listing that reported a table while it ran, unless it checked that table.
                again, self._markers_again = self._markers_again, False
                if again and self._mounts_observed != self._roots_mounts and not self.quitting:
                    self._markers_wanted = True
                    if not self._volume_verify_owner:
                        self._verify_markers()
            return True
        return False

    def _on_finishing_event(self, producer: IORequest, event: dict[str, Any]) -> None:
        """A finished load's helper still writing its disk cache (``_finishing``)."""
        path = self._finishing[producer.owner]
        kind = event["kind"]
        # A removal since the load started voids its cache events: a save that committed
        # before a Clear must not bring the badge back after it.
        valid = (self._finishing_epochs.get(producer.owner) == self._epochs.get(path, 0)
                 and not self._removed_after(self._finishing_created.get(producer.owner, 0.0), "datasets", path))
        was_saving = producer.owner in self._disk_cache_writers
        if kind in ("cache_saved", "cache_save_failed", "disk_cached", "cache_warning", "cache_full",
                    "cache_approval", "done", "error", "cancelled"):
            self._disk_cache_writers.discard(producer.owner)
        if "next_deadline" in event:
            self._schedule_sweep(event["next_deadline"])
        self._note_usage(event.get("usage"), event.get("usage_seq"))
        if kind in ("cache_full", "cache_approval", "cache_saved"):
            self._forget_pending(set(event.get("superseded") or ()))
        if kind == "cache_saved" and event.get("job_seq"):
            self._save_seq[path] = max(self._save_seq.get(path, 0), int(event["job_seq"]))
        held = False
        if valid and kind in ("cache_full", "cache_approval") and (held := self._hold_pending(path, event)):
            # Not saved yet: it waits for the user's answer (Make room / Save update).
            state = self._cache_states.setdefault(path, CacheStatus())
            state.error = ("Not cached — disk cache full" if kind == "cache_full"
                           else "Cache update waiting for your answer")
            self.diskCacheChanged.emit(path)
        if valid and kind == "cache_saved":
            self.schedule_raw_fill(path)  # (Caching v2: its raw files into store-v4, in the background.)
            state = self._cache_states.setdefault(path, CacheStatus())
            state.info, state.error = dict(event["cache_info"]), ""
            for entry in self.datasets.values():
                # (Another TXY source's dataset of the folder, RAM only, isn't the one saved.)
                if (entry.path == path and entry.signature == state.info.get("signature")
                        and self.is_tab_dataset(entry)):
                    entry.metadata.update(cache_info=state.info, disk_cached=True, disk_cache_pending=False)
            self._set_disk_cached(path, True, notify=True)
        elif valid and kind == "disk_cached":
            self._set_disk_cached(path, bool(event["disk_cached"]), notify=was_saving)
        elif valid and (kind == "cache_save_failed" or was_saving and kind in (
                "cache_warning", "done", "error", "cancelled")):
            state = self._cache_states.setdefault(path, CacheStatus())
            state.error = event.get("message", "Cache save did not complete")
            self.diskCacheChanged.emit(path)
        if kind == "cache_warning":
            logging.warning("Folder cache %s: %s", path, event["message"])
        if kind in ("done", "error", "cancelled"):
            del self._finishing[producer.owner]
            self._finishing_epochs.pop(producer.owner, None)
            self._finishing_created.pop(producer.owner, None)
            self._finishing_live.pop(producer.owner, None)
        if was_saving and producer.owner not in self._disk_cache_writers:
            outcome = ("saved" if valid and kind == "cache_saved" else
                       "pending" if held else
                       "superseded" if valid and kind in ("cache_full", "cache_approval") else "failed")
            self.saveEnded.emit(path, outcome)
            self.quitSavesChanged.emit()
            if path in self._deferred_saves and not self.disk_cache_saving(path):
                QTimer.singleShot(0, lambda: self._start_deferred(path))

    def _on_event(self, producer: IORequest, event: dict[str, Any]) -> None:
        # Every helper event passes here: a delivery (``gui_delivery``), whether ``IOService._tick`` or a test
        # emitted it, so guard 2 sees a box opened from any of FolderCache's result signals (GT-25).
        with gui_delivery.delivering("io"):
            job = self._producers.get(producer.owner)
            try:
                self._event(producer, event)
            except Exception:
                # A bug here must not leave the job without an end: its folder would say "Checking…" for good, and
                # every later Refresh would join it.
                if job is not None:
                    self._fail_job(job, "Couldn't use the folder's data (the log has the details) — Retry")
                raise

    def _event(self, producer: IORequest, event: dict[str, Any]) -> None:
        if event["kind"] == "txy_unmarked":
            mark = (str(event["root"]), str(event["folder"]))
            self.txy_unmarked[mark] = max(self.txy_unmarked.get(mark, 0.0), float(event["at"]))
            self._schedule_marks()
            return
        if producer.owner == self._mark_background and self._mark_background:
            self._on_marks_written(event)
            return
        if producer.owner == self._mark_flush and self._mark_flush:
            if event["kind"] in ("done", "error", "cancelled"):
                if event["kind"] == "error":
                    logging.warning("Converted TXY last used: %s", event.get("message", ""))
                self._mark_flush = ""
                self.quitSavesChanged.emit()
            return
        if self._on_root_event(producer, event) or self._on_verification_event(producer, event):
            return
        if producer.owner in self._raw_fills:
            self._on_raw_fill_event(producer, event)
            return
        if event["kind"] == "clock_skew":
            location = str(event.get("location") or event["path"])
            if location not in self.clock_skew_seen:
                self.clock_skew_seen.add(location)
                self.clockSkew.emit(str(event["path"]), float(event["seconds"]))
            return
        if event["kind"] == "cache_skipped":
            self._remember_mount_warning(event)
            if (job := self._producers.get(producer.owner)) is not None and job.path in event.get("paths", ()):
                job.cache_off = True
            return
        if producer.owner in self._admin:
            if not self._waits_for_folder(producer, event):
                self._on_admin_event(producer, event)
            return
        if producer.owner in self._result_ops or producer.owner in self._result_writes:
            if not self._waits_for_folder(producer, event):
                self._on_result_event(producer, event)
            return
        if producer.owner == self._subtree_writer:
            if event["kind"] in ("error", "cancelled"):
                logging.warning("Subfolder status save: %s", event.get("message", "Save cancelled"))
            if event["kind"] in ("done", "error", "cancelled"):
                self._subtree_writer = ""
                if self._subtree_pending:
                    self._subtree_timer.start(self.SUBTREE_SAVE_DELAY_MS)
            return
        if producer.owner in self._history_writes:
            path = self._history_writes[producer.owner]
            if event["kind"] == "scan_history_saved" and not self._removed_after(
                    self._started.get(producer.owner, 0.0), "histories", path):
                # (A history cleared after this write started stays cleared.)
                self.scan_history_errors.pop(path, None)
                self.remember_history(path, event["history"])
            elif event["kind"] in ("error", "cancelled"):
                self.scan_history_errors[path] = "Scan history save failed; suppression is session-only."
                logging.warning("Scan history %s: %s", path, event.get("message", "Save cancelled"))
                self.scanHistoryChanged.emit(path)
            if event["kind"] in ("done", "error", "cancelled"):
                self._history_writes.pop(producer.owner, None)
                self._started.pop(producer.owner, None)
            return
        if producer.owner in self._awaiting_cached:
            self._awaiting_cached[producer.owner].append(event)  # Replayed in order with its result.
            return
        job = self._producers.get(producer.owner)
        if job is None and producer.owner in self._finishing:
            self._on_finishing_event(producer, event)
            return
        if job is None:
            # Non-shared IOService consumers retain their existing protocol.
            self.resultReady.emit(producer, event)
            return
        kind = event["kind"]
        if kind == "summary_save_failed":
            # The check itself succeeded; only its saved copy for later sessions is missing.
            logging.warning("%s: %s", job.path, event["message"])
            return
        if kind in ("paused", "resumed"):
            job.paused = kind == "paused"
            if job.paused:
                job.clock.stop()
            elif job.state == "started":
                job.clock.run()
        if kind in ("queued", "started"):
            job.paused = False
            job.state = kind
            job.attempt = event.get("attempt", job.attempt)
            if kind == "started":
                job.clock.run()
            else:
                job.clock.stop()
            if event.get("retry"):
                job.clock.restart_rate()
                if job.operation == "load":
                    self._resume_load(job, producer)
                job.entries.clear()
                job.status = None
                job.data.clear()
                job.fingerprints.clear()
                job.problematic.clear()
                job.progress = None
                job.load_status = None
        if job.operation in SCANS:
            if kind == "save_guard":
                job.save_guard = event["guard"]
                return
            if kind in ("scan_history", "subtree_cached", "scan_cached") and self._removed_since(
                    job, {"scan_history": "histories", "subtree_cached": "subtrees",
                          "scan_cached": "summaries"}[kind], job.path):
                return  # Read before that record was removed.
            if kind == "scan_history":
                self.remember_history(job.path, event.get("history"))
                if event.get("revision"):
                    job.payload["scan_revision"] = producer.payload["scan_revision"] = event["revision"]
                job.history_saved |= bool(event.get("saved"))
                return
            if kind == "cache_warning":
                job.cache_warning = event["message"]
                self.cache_read_errors[job.path] = event["message"]
                self.cache_read_errors.move_to_end(job.path)
                while len(self.cache_read_errors) > 4096:
                    self.cache_read_errors.popitem(last=False)
                logging.warning("Disk cache %s: %s", job.path, event["message"])
                self.scanHistoryChanged.emit(job.path)
                return
            if kind == "scan_history_warning":
                self.scan_history_errors[job.path] = event["message"]
                logging.warning("Scan history %s: %s", job.path, event["message"])
                self.scanHistoryChanged.emit(job.path)
                return
            if kind == "folder_prefs":
                self.remember_prefs(event["path"], event["prefs"], known=False)
                return
            if kind == "folder_choices":
                self.remember_choices(event["path"], event["choices"])
                return
            if kind == "folder_constants":
                self._remember_constant_folders(event.get("folders"), known=False)
                return
            if kind == "cache_mismatch":
                # Its cached shots aren't all in the folder now. A folder not cached by choice
                # never shows its cached data, so it needs no answer.
                if not self.folder_prefs(job.path)["no_cache"] and not self._removed_since(job, "datasets", job.path):
                    self._mismatch(job.path, event, "scan")
                return
            if kind == "scan_mode":
                job.scan_mode = event["mode"]
            if kind == "subtree_cached":
                self.remember_subtree(job.path, event["subtree"], notify=False)
                for request in tuple(job.subscribers.values()):
                    self.resultReady.emit(request, event)
                return
            if kind == "scan_cached":
                self.remember_scan(job.path, event["status"])
                for request in tuple(job.subscribers.values()):
                    self.resultReady.emit(request, event)
                return
            if kind == "entries":
                event = {**event, "entries": [self._fresh_entry(job, entry) for entry in event["entries"]]}
                for entry in event["entries"]:
                    if entry.get("saved_read"):
                        self._clear_mount_warning(entry["path"])
                if job.operation == "list" and any(
                        request.payload.get("refresh_sequence") for request in job.subscribers.values()):
                    self.refresh_saved(entry["path"] for entry in event["entries"] if entry.get("saved_read"))
                for entry in event["entries"]:
                    self.remember_history(entry["path"], entry.get("scan_history"))
                    if entry.get("scan_status"):
                        self.remember_scan(entry["path"], entry["scan_status"])
                    if entry.get("subtree"):
                        self.remember_subtree(entry["path"], entry["subtree"], notify=False)
                    if "prefs" in entry:
                        self.remember_prefs(entry["path"], entry["prefs"], known=False)
                    if "choices" in entry:
                        self.remember_choices(entry["path"], entry["choices"])  # (A47.2: with its listing.)
                    if "constants" in entry:
                        self.remember_constants(entry["path"], entry["constants"], known=False)
                    if "disk_cached" in entry and not self._cleared_since(job, entry["path"]):
                        self._observe_cache(entry["path"], entry)
                self._note_result_counts({entry["path"]: entry["results"] for entry in event["entries"]
                                          if "results" in entry})
                if event.get("replace"):
                    changed = {entry["path"]: entry for entry in event["entries"]}
                    job.entries = [changed.get(entry["path"], entry) for entry in job.entries]
                else:
                    job.entries.extend(event["entries"])
                if len(job.entries) > self.MAX_ENTRIES:
                    logging.warning("%s failed: %s — Folder exceeds snapshot entry limit (%s entries)",
                                    self.service.LABELS.get(job.operation, job.operation), job.path,
                                    f"{self.MAX_ENTRIES:,}")
                    if job.scan_mode == "scan":
                        self._record_scan_outcome(job, {"message": "Folder exceeds snapshot entry limit"})
                    self._forget_job(job)
                    self.service.cancel(job.owner)
                    for request in tuple(job.subscribers.values()):
                        self.resultReady.emit(request, {"kind": "error", "message": "Folder exceeds snapshot entry limit"})
                return
            if kind == "status":
                saved_root = event.get("saved_root")
                if isinstance(saved_root, dict) and saved_root.get("saved_read"):
                    self._clear_mount_warning(job.path)
                if job.operation == "list" and any(
                        request.payload.get("refresh_sequence") for request in job.subscribers.values()):
                    if isinstance(saved_root, dict) and saved_root.get("saved_read"):
                        self.refresh_saved([job.path])
                        self.remember_history(job.path, saved_root["scan_history"])
                        if saved_root.get("scan_status"):
                            self.remember_scan(job.path, saved_root["scan_status"])
                        if saved_root.get("subtree"):
                            self.remember_subtree(job.path, saved_root["subtree"], notify=False)
                if not job.cache_warning and job.path in self.cache_read_errors:
                    del self.cache_read_errors[job.path]
                    self.scanHistoryChanged.emit(job.path)
                self.remember_history(job.path, None)
                if "disk_cached" in event and not self._cleared_since(job, job.path):
                    self._observe_cache(job.path, event)
                if "results" in event:
                    self._note_result_counts({job.path: event["results"]}, job.created)
                job.status = event
                job.completed_scan = FolderSnapshot(tuple(job.entries), event, stamp())
                return
            if job.payload.get("offline") and kind in ("done", "error", "cancelled"):
                # A saved listing (``saved_list``): saved results only, so no snapshot is kept for
                # other tabs as a fresh listing and no scan outcome is recorded. Its subscribers get
                # its names and status as a listing's (``_replay``), without one.
                self._forget_job(job)
                listing = (FolderSnapshot(tuple(job.entries), job.status, 0.0)
                           if kind == "done" and job.status else None)
                for request in tuple(job.subscribers.values()):
                    if listing is not None:
                        self._replay(request, listing)
                    else:
                        self.resultReady.emit(request, event)
                return
            if kind == "error" and job.completed_scan is not None:
                self.scan_history_errors[job.path] = "Folder status check completed, but saving its metadata failed."
                job.status = job.completed_scan.status
                job.entries = list(job.completed_scan.entries)
                kind = "done"
            if kind == "done" and job.status:
                # Only a full scan clears a failure; a listing does not check files.
                if job.operation != "list":
                    self._record_scan_outcome(job, event, success=True)
                old = self.snapshot(job.path)
                signature = job.status.get("signature")
                if old and signature and old.status.get("signature") not in (None, "", signature):
                    self._folder_changed(job.path)
                checked_at = stamp() - max(0, time.time() - job.status.get("scanned_at", time.time()))
                # A late status check must not replace a newer refresh's names,
                # including snapshots used by tabs opened after both jobs finish.
                newer_listing = old is not None and old.listed_at > job.created
                entries = old.entries if old is not None and newer_listing else tuple(
                    self._fresh_entry(job, entry) for entry in job.entries)
                listed_at = old.listed_at if old is not None and newer_listing else job.created
                snapshot = FolderSnapshot(entries, job.status, checked_at, listed_at)
                if not job.payload.get("listing_only"):
                    self.remember_scan(job.path, job.status)
                if not newer_listing:
                    self._cancel_replays(job.path)
                self.snapshots[job.path] = snapshot
                self.snapshots.move_to_end(job.path)
                self._evict()
                if job.payload.get("metadata_only"):
                    self.metadata_notifications.add(job.path)
                if job.payload.get("listing_only"):
                    self.listing_notifications.add(job.path)
                try:
                    self.snapshotChanged.emit(job.path)
                finally:
                    self.metadata_notifications.discard(job.path)
                    self.listing_notifications.discard(job.path)
                self._forget_job(job)
                for request in tuple(job.subscribers.values()):
                    self._replay(request, snapshot)
                return
            if kind == "done" and job.scan_mode != "scan":
                event = {**event, "scan_skipped": job.scan_mode == "skipped"}
            if kind == "error" and job.scan_mode == "scan":
                self._record_scan_outcome(job, event)
        elif job.operation in ("load", "cached"):
            if kind == "file_started":
                job.current_file = os.path.basename(str(event.get("filename", "")))
                attempt = event.get("attempt", job.attempt)
                job.load_status = event if attempt > 1 else None
                if attempt == job.attempt and attempt == 1:
                    return
                job.attempt = attempt
            if kind == "file_finished":
                job.current_file = ""
                job.load_status = None
                if job.attempt == 1:
                    return
                job.attempt = 1
            if kind == "heartbeat":
                job.load_status = event
            if kind == "progress":
                job.progress = event
                if "total_read_bytes" in event:
                    job.clock.sample(int(event["read_bytes"]), int(event["total_read_bytes"]),
                                     int(event.get("read_files", 0)))
                if job.load_status is not None and job.load_status["kind"] == "heartbeat":
                    job.load_status = None
            if kind == "scan_summary":
                # A Live check's, or a Live save's (``io_ops.save_held.save_held``).
                listed = self.snapshots.get(job.path)
                if (job.payload.get("save_memory") and listed is not None
                        and float(event["status"].get("scanned_at") or 0)
                        < float(listed.status.get("scanned_at") or 0)):
                    # A listing newer than the save's (Refresh, another tab) is the folder's status.
                    job.behind_listing = True
                    return
                self._adopt_load_summary(job.path, event["status"],
                                         live=bool(job.payload.get("live") or job.payload.get("save_memory")))
                return
            if kind == "shot":
                array = event["array"]
                array.setflags(write=False)
                job.data[event["shot"]] = array
                if "fingerprint" in event:
                    job.fingerprints[event["shot"]] = tuple(event["fingerprint"])
                if isinstance(event.get("raw_mtime"), int):
                    job.raw_times[event["shot"]] = event["raw_mtime"]
                if event.get("problematic"):
                    job.problematic.add(event["shot"])
                return
            if kind in ("live_unchanged", "loaded") and isinstance(event.get("live_helab"), dict):
                self._live_helab[job.path] = event["live_helab"]
            if kind == "live_unchanged" and job.epoch != self._epochs.get(job.path, 0):
                # A Live check from before a mismatch (the folder's epoch moved): fenced like a ``loaded``.
                self._cancel_job(job)
                return
            if kind == "live_unchanged":
                self._answered(job, event)
                return
            if kind == "loaded":
                job.clock.stop()
                event = {"loaded_at": time.time(), **event}
                if job.operation == "load":
                    # When this data was last checked against its folder (a cached read isn't a check;
                    # nor is a Live save's listing older than the folder's).
                    if not job.behind_listing:
                        event["checked_at"] = stamp()
                if job.operation == "load" and job.clock.total_bytes:
                    # Only a load that read TXY files has a load time; a check
                    # answered from memory or the cache would show "took 0:00".
                    event.setdefault("load_seconds", job.clock.elapsed())
                source_snapshot = self.snapshot(job.path)
                expected = source_snapshot.status.get("signature") if source_snapshot else None
                # Cached data is shown unchecked, even if the folder has changed since.
                if job.epoch != self._epochs.get(job.path, 0) or (
                        job.operation == "load" and expected and event.get("signature") != expected
                        and not job.behind_listing):
                    self._cancel_job(job)
                    if source_snapshot:
                        source_snapshot.checked_at = 0
                    self.snapshotChanged.emit(job.path)
                    return
                if self._cleared_since(job, job.path):
                    # Read before the folder's cached data was removed: the data is still right,
                    # but no longer cached (as for datasets already in RAM, see ``removed``).
                    event = {**event, "disk_cached": False, "cache_info": {}}
                elif "disk_cached" in event:
                    self._observe_cache(job.path, event)
                memory_shots = event.get("memory_shots", [])
                if memory_shots and job.base is None:
                    # A check run beside the cached read: its unchanged shots are that read's.
                    job.base = self.dataset(job.path, str(event.get("base_signature") or ""),
                                            self.payload_key_choice(job.payload))
                    if job.base is None:
                        if ("cached", job.path) in self.jobs:
                            self._awaiting_cached[producer.owner] = [event]
                            self._awaiting_producers[job.path] = producer
                        else:
                            self._fail_job(job, "Cached data couldn't be read — Retry")
                        return
                if memory_shots:
                    assert job.base is not None
                    if not job.base.data.keys() >= set(memory_shots):
                        # The helper counted shots as held that the cached read has no data for (the cache changed
                        # between the two): another load tells them apart, from the data this tab then holds.
                        self._fail_job(job, "The folder's cached data changed — Retry")
                        return
                    for shot in memory_shots:
                        job.data[shot] = job.base.data[shot]
                    job.data = dict(sorted(job.data.items()))
                    problematic = set(event["problematic"]) | (
                        set(job.base.metadata.get("problematic", ())) & set(memory_shots))
                    event = {**event, "problematic": sorted(problematic), "files": len(job.data),
                             "rows": sum(len(array) for array in job.data.values()),
                             "bytes": sum(array.nbytes for array in job.data.values())}
                event = {**event, "raw_times": dataset_raw_times(job.base, event, job.raw_times)}
                # The helper may still be updating the disk cache; the data is
                # complete, so later shared loads must not wait for that.
                if job.operation == "load":
                    # Accepted (its epoch, signature and base hold): the folder matches its data again.
                    self._matched(job.path)
                if event.get("unread_reason"):
                    logging.warning("%s: %d files couldn't be opened, tried again at the next load (%s)", job.path,
                                    int(event.get("unread_files", 0)), event["unread_reason"])
                self._forget_job(job)
                self._finishing[job.owner] = job.path
                self._finishing_epochs[job.owner] = job.epoch
                self._finishing_created[job.owner] = job.created
                self._finishing_live[job.owner] = _saves_memory(job)
                if event.get("disk_cache_pending"):
                    self._disk_cache_writers.add(job.owner)
                    self._cache_states.setdefault(job.path, CacheStatus()).error = ""
                event = self._with_choice(job.payload, event)
                entry = Dataset(job.path, event["signature"], job.data, event, job.epoch)
                self.datasets[self.dataset_key(entry)] = entry
                app_log.milestone("load_done", folder=job.path, shots=len(job.data),
                                  events=sum(len(array) for array in job.data.values()),
                                  seconds=stamp() - job.created,
                                  source="save" if job.payload.get("save_memory") else "cache"
                                  if job.operation == "cached" else "folder" if job.clock.total_bytes else "check",
                                  live=bool(job.payload.get("live") or job.payload.get("save_memory")))
                event = {**event, "dataset": entry}
                # Subscribers pin the dataset during delivery before eviction.
                for request in tuple(job.subscribers.values()):
                    self.resultReady.emit(request, event)
                if memory_shots:
                    self._drop_superseded(entry)
                self.datasetChanged.emit(job.path)
                self._evict()
                return
        elif job.operation == "icons":
            if kind == "folder_icon" and event["path"] in job.payload["paths"]:
                self.remember_folder_icon(event["path"], event.get("png", ""))
            elif kind in ("done", "error"):
                for path in job.payload["paths"]:
                    if path not in self.folder_icons:
                        self.remember_folder_icon(path)
        elif job.operation == "convert" and kind == "convert_summary":
            self._remember_convert(job, event)
        elif job.operation == "convert" and kind == "raw_overwritten":
            self._raw_overwritten(job.path, event)  # (Its raw rows: a file changed in place, Q28.6.)
        elif job.operation == "convert" and kind == "shot_unconvertible":
            self.convert_reasons.setdefault(job.path, {})[str(event["raw_name"])] = str(
                event.get("message") or event["reason"])
            self.convert_reasons.move_to_end(job.path)
            if event["reason"] == "read_failed":
                self.convert_unreadable.setdefault(job.path, {})[str(event["raw_name"])] = time.time()
                self.convert_unreadable.move_to_end(job.path)
                while len(self.convert_unreadable) > self.MAX_SNAPSHOTS:
                    self.convert_unreadable.popitem(last=False)
            elif (unreadable := self.convert_unreadable.get(job.path)) is not None:
                # Unconvertible now for another reason. (No empty entry is left: a cancelled conversion sends no
                # summary to prune it.)
                unreadable.pop(str(event["raw_name"]), None)
                if not unreadable:
                    del self.convert_unreadable[job.path]
        elif job.operation == "invalidate" and kind == "clear_question":
            # Some of it may be the only copy: asked about as a Clear of its own (this one removed nothing, so the
            # folder is as cached as it was).
            state, cached = self._before_clear.pop(job.path, (CacheStatus(), False))
            if cached and not self._removed_after(self._cleared_at.get(job.path, 0.0), "datasets", job.path):
                self._cache_states[job.path] = state
                self._set_disk_cached(job.path, True, notify=True)
            owner = uuid4().hex
            self._clears[owner] = ("clear_folder", {"paths": [job.path], "verified_volumes": self.verified_volumes()})
            self._admin[owner] = "clear_folder"
            self._started[owner] = stamp()
            self._clear_asks[owner] = event
            self._ask_clear(owner)
            return
        elif job.operation == "invalidate" and kind in ("removed", "admin_result"):
            # Its state was reset when it was submitted; only the cleanup deadline and usage are new.
            self._schedule_sweep(event.get("next_deadline"))
            self._note_usage(event.get("usage"), event.get("usage_seq"))
            return
        elif job.operation == "resolve" and kind == "resolved" and not job.payload.get("offline"):
            candidates = tuple(job.payload["candidates"])
            self._defaults[candidates] = event["path"]
            if len(self._defaults) > 16:
                self._defaults.popitem(last=False)
        if job.operation == "load" and kind == "shots_missing":
            self._mismatch(job.path, event, "load")
        if kind in ("done", "error", "cancelled"):
            self._forget_job(job)
        elif job.operation in ("load", "cached") and kind in ANSWERS:
            self._answered(job, event)  # (A load's, a Live check's or save's, a cached read's: it stopped there.)
            return
        for request in tuple(job.subscribers.values()):
            self.resultReady.emit(request, event)
        if job.operation == "invalidate" and kind == "done":
            self.snapshotChanged.emit(job.path)


def dataset_raw_times(base: Dataset | None, metadata: Mapping[str, Any], sent: Mapping[int, int]) -> list[list[int]]:
    """The shot times of a load's dataset (``metadata``: its ``loaded`` event): the base's for
    shots whose fingerprint is unchanged (those it held: an update sends none for them), then the
    helper's (``raw_times``), then those sent with its shots (``sent``); for the shots in its
    fingerprint. A changed TXY file may be another run's shot of that number (a folder copied over
    this one): it has only the time the helper found for it now."""
    prints = {int(entry[0]): tuple(entry) for entry in metadata.get("fingerprint") or () if len(entry) >= 3}
    times: dict[int, int] = {}
    if base is not None:
        held = {int(entry[0]): tuple(entry) for entry in base.metadata.get("fingerprint") or () if len(entry) >= 3}
        times = {shot: value for shot, value in file_kinds.raw_times(base.metadata.get("raw_times")).items()
                 if shot in prints and held.get(shot) == prints[shot]}
    times.update(file_kinds.raw_times(metadata.get("raw_times")))
    times.update(sent)
    return [[shot, times[shot]] for shot in sorted(prints) if shot in times]


def get_folder_cache(service: IOService) -> FolderCache:
    if service.folder_cache is None:
        service.folder_cache = FolderCache(service)
    return service.folder_cache


# Work Offline (cache-only browsing): what controls that would read a source folder say meanwhile.
OFFLINE_TOOLTIP = "Not while working offline"
# How a Clear ends that the user, shown the runs that may be the only copies, didn't go on with.
CLEAR_DECLINED = "nothing was removed"
# ``cache_admin``'s actions that remove cached data: ``cache_clear``'s (``io_ops.clearing.CLEARS``), which looks first
# (``look`` only does that: Find moved runs…).
LOOKING_CLEARS = frozenset({"look", "clear_raw", "clear_txy", "clear_root", "clear_folder", "clear_converted_txy",
                            "clear_legacy", "trim"})


def looks_first(action: str, params: Mapping[str, Any]) -> bool:
    """Whether a ``cache_admin`` action removes cached data of the runs (never only records or saved analysis)."""
    if action == "clear":
        return params.get("kinds") is None or not {"datasets", "raw", "txy"}.isdisjoint(params["kinds"])
    return action in LOOKING_CLEARS or action == "adopt" and bool(params.get("make_room"))


# Data roots (Tony, 2026-10-18): the right-click action, and how a folder's disk cache is described.
PLACE_ROOT_ACTION = "Place .helab-root here…"
PLACE_ROOT_TOOLTIP = ("No .helab-root found here or above, so this folder uses RAM only.\n"
                      "Place it as high up as possible (the top folder of the drive or share), unless this "
                      "folder is also shared on its own, so other computers see it as a top folder.")
RAM_ONLY = "RAM only · no .helab-root found here or above"
RAM_ONLY_TOOLTIP = ("No .helab-root at or above this folder, so its statuses, settings and loaded data stay in "
                    "RAM for this session.\nTo use the disk cache: right-click the top folder of this drive "
                    "or share › " + PLACE_ROOT_ACTION)
# A helper's answer when saving a folder's constants finds no data root, or the folder on a volume
# this session hasn't verified yet (``io_ops.admin.cache_admin``; the same texts as there).
NO_ROOT_CONSTANTS = "no .helab-root found here or above"
UNVERIFIED_CONSTANTS = "its drive isn't verified yet this session"
# Why a folder's flags or constants chosen while HeLab quits aren't saved.
QUITTING = "HeLab is quitting"
# Why a saved analysis result that waited for Make room wasn't saved (``resultPendingAnswered``):
# the user's Discard; it expired (``cache_store.PENDING_MAX_AGE``, an hour); the store was recreated;
# its cached analysis was cleared (all, the root's, a purge); Make room didn't save it.
PENDING_DISCARDED, PENDING_EXPIRED, PENDING_STORE, PENDING_CLEARED, PENDING_NOT_SAVED = (
    "discarded", "expired", "store", "cleared", "not_saved")
# ``quit_saves``' entry while presets are being written (it names folders otherwise).
PRESETS_SAVING = "Presets"
# The kinds of ``quit_entries``: Live's new shots, a load's save to the disk cache, a folder's flags or
# constants, a plot's result (its run's save, or Make room for it), presets, converted TXY's last uses
# (Q30.3), and a conversion still running.
QUIT_LIVE, QUIT_SAVE, QUIT_FLAGS, QUIT_CONSTANTS, QUIT_RESULT, QUIT_MAKE_ROOM, QUIT_PRESETS, QUIT_LAST_USED, \
    QUIT_CONVERT = ("live", "save", "flags", "constants", "result", "make_room", "presets", "last_used", "convert")


@dataclass(frozen=True)
class QuitSave:
    """One operation quitting waits for (``FolderCache.quit_entries``): its kind (``QUIT_*``), its folder
    (or ``PRESETS_SAVING``, ``TXY_LAST_USED``, ``RESULTS_SAVING``), its state ("reading", "writing",
    "waiting" for the folder's previous save or a read of presets, "held" for the store's identity
    check, "converting") and when its work started (``stamp()``; None: not known)."""
    kind: str
    path: str
    state: str
    started: float | None


def _saves_memory(job: SharedJob) -> bool:
    """A save of Live's new shots (``save_memory``: the data in RAM, its new shots read again)."""
    return bool(job.payload.get("save_memory")) or any(r.payload.get("save_memory") for r in job.subscribers.values())
# ``quit_saves``' entry for the converted TXY's last uses being written as HeLab quits (Q30.3), and that
# helper's no-progress limit: one quick write per base, so a stuck one never holds the quit window long.
TXY_LAST_USED = "Converted TXY last used"
MARK_FLUSH_TIMEOUT = 5.0
# Seconds between background writes of the last uses while any are owed (A30.4).
MARK_FLUSH_INTERVAL = 600.0
# Why presets and saved results weren't taken while the cache folder's store was unknown (a failed
# identity probe, FolderCache.store_answer): the note ends once a probe succeeds.
STORE_NOT_CONFIRMED = "the disk cache's store couldn't be confirmed"
# quit_saves's entry for a result Make room saves whose folder isn't known here.
RESULTS_SAVING = "Analysis results"
# A preset changed before the store's names were read: written once they are.
PRESETS_WAIT_READ = "waiting for the saved presets to be read"
# A preset saved before the store's names were read, under a name the store already held.
PRESET_FOUND = "a saved preset has this name (it was still being read): it is kept; save again to replace it"
# The "owner" of a save of session-only constants made when the folder gained a disk cache.
AUTOMATIC_SAVE = "automatic"
NEEDS_ROOT_TOOLTIP = "No .helab-root found here or above: " + PLACE_ROOT_ACTION + " first"
# A location whose .helab-root is also elsewhere, until Same folder or Copy (D4).
PENDING_ROOT = "RAM only · this .helab-root is also at another location · Review…"
PENDING_ROOT_TOOLTIP = ("HeLab found the same .helab-root at two locations. Say whether they're the same "
                        "folder or a copy before its disk cache is used here.")


PENDING_SUMMARY = "RAM only · this .helab-root is also at another location"
REVIEW_ROOT_TOOLTIP = "Same folder or a copy? Answer in the data-root window"


def pending_root_text(pending: dict[str, Any]) -> str:
    """The row tooltip's line (and the summary's tooltip) for a folder below a pending location."""
    label = str(pending.get("label") or os.path.basename(str(pending["path"]).rstrip("/\\")))
    other = next(iter(pending.get("others") or ()), None)
    where = (str(other.get("path") or other["location"]) if other is not None else "another location")
    return f"Data root “{label}” also seen at {where}: same folder or a copy? RAM only until answered."


def marker_path(root: str) -> str:
    return os.path.join(root, ".helab-root")


def data_root_text(cache: FolderCache, path: str) -> str:
    """The row tooltip's line: which .helab-root the folder uses, or RAM only ("" if not known yet)."""
    if (pending := cache.pending_root(path)) is not None:
        return pending_root_text(pending)
    if (root := cache.root_of(path)) is not None:
        folder, _, label = root
        return f"Data root: {label or os.path.basename(folder)} · " + (
            ".helab-root in this folder" if folder == path else marker_path(folder))
    return "RAM only: no .helab-root found here or above" if cache.no_root(path) is not None else ""


def analysis_cached_text(cache: FolderCache, path: str) -> str:
    """The row tooltip's and Folder details' line for the folder's saved analysis results that
    reuse will use ("Cached analysis: 2 results, 1.2 MB"; "" if none). Memory only."""
    if (cached := cache.analysis_cached(path)) is None:
        return ""
    from helab.utils.number_format import byte_size
    count, size = cached
    return f"Cached analysis: {count:,} result{'' if count == 1 else 's'}, {byte_size(size, 'disk')}"


def data_root_row(cache: FolderCache, path: str) -> tuple[str, str]:
    """Folder details' Disk cache row and its tooltip, ("", "") if not known yet."""
    if (pending := cache.pending_root(path)) is not None:
        return PENDING_ROOT, f"{PENDING_ROOT_TOOLTIP}\n\n{marker_path(str(pending['path']))}"
    if (root := cache.root_of(path)) is not None:
        folder, identifier, label = root
        name = label or os.path.basename(folder)
        return (f"⚓ {name} · {marker_path(folder)}",
                f"Disk cache on, using {marker_path(folder)} (data root “{name}”, {identifier}).\n"
                "Folders inside it share this identity, whichever drive or share reaches them.")
    if (detail := cache.no_root(path)) is not None:
        return RAM_ONLY, f"{RAM_ONLY_TOOLTIP}\n\n{detail}"
    return "", ""

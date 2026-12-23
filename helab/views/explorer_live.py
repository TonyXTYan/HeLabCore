"""Live for a folder tab (roadmaps/live-monitoring.md): ``LiveController`` checks the tab's
selected folder for new shots and saves them, and ``LiveSession`` is one folder's Live state.
``FolderExplorer`` owns one controller (``FolderExplorer.live_control``) and routes Live's I/O
results to it."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
import math
import os
import time
from typing import TYPE_CHECKING, Any
import weakref

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QInputDialog, QMenu, QMessageBox

from helab.archive import names as archive_names
from helab.convert.profile import file_tag
from helab.convert.raw import ReadStop
from helab.utils import activity, app_log, cache_location, events
from helab.utils import folder_cache
from helab.utils import txy_sources
from helab.utils.folder_cache import Dataset, FolderCache
from helab.utils.io_service import IORequest
from helab.utils.settings_defaults import CONVERT_LOW_HITS_SETTING, read_setting, setting_default
from helab.utils.settings_store import app_settings
from helab.utils.time_format import relative_age, shot_age
from helab.views import explorer_convert, live_launch
from helab.views.explorer_text import large_text, plural
from helab.views.folder_copies import copying

if TYPE_CHECKING:
    from helab.views.FolderExplorer import FolderExplorer

# Why Live's new shots aren't saved to the disk cache: the summary line's words, and the tooltip's.
LIVE_BLOCKED = {
    "disk cache off": "the disk cache is off for this session",
    "Don't cache": "you chose Don't cache for this folder (right-click to change)",
    "RAM only": "RAM only: no .helab-root found here or above",
    "RAM only until confirmed": "RAM only until you answer whether its .helab-root is the same folder or a copy",
    "cached data mismatched": "its cached data doesn't match the folder (Review…)",
    "cache unavailable": "the disk cache couldn't be written for this folder this time",
}
# Auto-convert's button before Live starts (on the Live line and the toolbar): Live started then converts at once.
ARM_AUTO_CONVERT = "Arm auto-convert"


# Why a raw file isn't converted yet that is no news while Live watches: it was just written, or
# changed between two checks (``io_ops.convert``'s ``shot_waiting`` reasons). Others wait longer: no final
# newline or off the trigger channel (Q12.5) until the file changes or, unchanged for 20 s, it is damaged; one
# that couldn't be read until it can or, unchanged for 20 s, it is unconvertible (``read_failed``); one dated
# ahead until the clock catches up (``future``).
CONVERT_SETTLING = ("settling", "changed")
# A raw file unmodified for 20 s that still fails the format checks (``io_ops.convert.DAMAGED``, Q18.5):
# its ``shot_unconvertible`` reason, and how its message starts (as FolderCache keeps it after auto-convert
# is turned off and on).
DAMAGED_REASON = "damaged"
DAMAGED_TEXT = "Damaged: "


def no_hits_text(shots: list[int]) -> tuple[str, str]:
    """Shots whose conversion found no hits (A17.1): the line's part and its tooltip line ("" for none)."""
    if not shots:
        return "", ""
    numbers = ", ".join(str(shot) for shot in shots[:20]) + (" …" if len(shots) > 20 else "")
    return (plural(len(shots), "shot") + " with no hits",
            f"No hits ({len(shots):,}): shot{'' if len(shots) == 1 else 's'} {numbers}. HeLab converted "
            "each to an empty TXY (0 bytes): its raw file holds no matched pulses (check the detector).")
# How the Live line names raw files whose read stopped early (A37.1; shared with Folder details' conversions).
READ_STOPPED = explorer_convert.READ_STOPPED
# What the Live line calls each place HeLab's TXY go (``convert_plan.output``).
CONVERT_OUTPUTS = {"beside": "beside the raw files", "cache": "HeLab's disk cache folder",
                   "temp": "HeLab's temp folder"}


@dataclass(eq=False)
class AutoConvert:
    """Live's auto-convert for one folder (TXY converter stage 4, Q6.8): while it is on, each Live
    check also asks for a conversion of the folder's settled raw files (``FolderCache.convert``),
    one at a time, at least a check interval apart (the settle rule's two checks). Converted shots
    then reach the data through Live's next check."""
    started_at: float  # Wall time.
    request: bool = False  # A conversion in flight.
    requested_at: float = -math.inf  # Monotonic: when it was asked for (Live's backstop).
    passes: int = 0
    ended_at: float = -math.inf  # Monotonic: when the last conversion ended.
    todo: int = 0  # The running conversion's shots to convert, and those done.
    done: int = 0
    converted: int = 0  # Shots converted since auto-convert was turned on.
    last_shot: int | None = None
    last_hits: int = 0
    last_at: float | None = None  # Wall time.
    low: int = 0  # Low-count shots notified.
    no_hits: set[int] = field(default_factory=set)  # Shots converted with no hits (A17.1).
    # Raw files converted whose read stopped early (A37.1: textscan stops at a token it can't read), by name.
    stopped: dict[str, ReadStop] = field(default_factory=dict)
    # The last ``convert_done`` milestone's: ``no_hits`` counted, and the unconvertible, waiting and kept
    # counts (None: none yet). A run that changed nothing logs none (Live converts every interval).
    no_hits_logged: int = 0
    logged_counts: tuple[int, int, int] | None = None
    # The last plan: where the TXY go and why not where asked, the profile and backend.
    output: str = ""
    fallback: str = ""
    txy_folder: str = ""
    profile: dict[str, Any] = field(default_factory=dict)
    backend: str = ""
    # Raw files not converted (by name): waiting (reason, message), from the last conversion;
    # unconvertible (message), kept while they stay unconvertible, the damaged ones among them (Q18.5)
    # named in ``damaged``; kept beside (shot: reason).
    waiting: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Wall time: when the last conversion's summary came (what ``waiting`` is as of; None: none yet).
    summary_at: float | None = None
    unconvertible: dict[str, str] = field(default_factory=dict)
    damaged: set[str] = field(default_factory=set)
    kept: dict[int, str] = field(default_factory=dict)
    error: str = ""  # Why conversions stopped (Retry, or auto-convert off and on, starts them again).
    # A beside write refused for want of a safe rename (Q38.1), until answered (the user's choice then is the
    # folder's for the session: ``explorer_convert.instead``).
    refused: str = ""

    def stuck(self) -> dict[str, tuple[str, str]]:
        """Files waiting for more than being written: no final newline, off the trigger channel,
        dated ahead or unreadable now."""
        return {name: why for name, why in self.waiting.items() if why[0] not in CONVERT_SETTLING}


# ``low_hits_threshold``'s value and the settings store it was read from (the test seam's file, else ""): the Live
# line, Folder details and each converted shot ask for it, so it is read once, not with each render (a settings
# read on the GUI thread: 28 of the lab's 70 stall stacks on 2026-11-11), until it is set here or Settings close
# (``forget_low_hits``: after Save or Reset all). Each test's own settings file reads it afresh.
_low_hits: tuple[str, int] | None = None


def low_hits_threshold() -> int:
    """Settings: a converted shot with fewer hits notifies (0: never). From memory once read."""
    global _low_hits
    store = os.environ.get("HELAB_TEST_SETTINGS_FILE", "")
    if _low_hits is not None and _low_hits[0] == store:
        return _low_hits[1]
    try:
        value = max(0, int(read_setting(app_settings(), CONVERT_LOW_HITS_SETTING)))
    except (TypeError, ValueError, OverflowError):
        value = int(setting_default(CONVERT_LOW_HITS_SETTING))
    _low_hits = (store, value)
    return value


def set_low_hits_threshold(value: int) -> None:
    """Save the low-count threshold (the Auto-convert menu's Notify…); ``low_hits_threshold`` reads it next."""
    app_settings().setValue(CONVERT_LOW_HITS_SETTING, value)
    forget_low_hits()


def forget_low_hits() -> None:
    """The next ``low_hits_threshold`` reads Settings again (the main window, as Settings close)."""
    global _low_hits
    _low_hits = None


@dataclass(eq=False)
class LiveSession:
    """Live for one folder of a tab (roadmaps/live-monitoring.md): its checks, and its new shots
    until they are saved to the disk cache. Kept after Live stops while a save of them runs."""
    path: str
    started_at: float  # Wall time.
    # The newest data's shots, and the data (its fingerprint names unreadable shots: ``known``).
    shots: set[int]
    dataset: Dataset
    # On (checking, or stopped by an error until Retry or Live off) or off (a save may still run).
    on: bool = True
    error: str = ""
    # The folder's mtime the next check may compare (None: the check lists the folder).
    since: int | None = None
    # "check" or "save" in flight (a save until its data arrives; its write runs after that).
    request: str = ""
    reading: bool = False
    checks: int = 0
    checked_at: float | None = None  # Wall time.
    seconds: float | None = None  # How long the last check took (the helper's measure).
    listed: bool = False  # Whether the last check listed the folder (else one stat).
    listed_at: float = -math.inf  # Monotonic: when a check last listed it.
    # The folder's identity (data root, else location) as Live's first listing found it: a later
    # listing finding another folder at this path stops Live. The folder whose .helab-root names it
    # ("" for a location; None until found): later listings read only that marker.
    identity: str = ""
    identity_root: str | None = None
    # New files the last check saw but didn't read ([shot, size, mtime_ns]) and their names: read
    # once they show the same size and mtime again, a check later.
    seen: list[list[int]] = field(default_factory=list)
    seen_names: list[str] = field(default_factory=list)
    # Held HeLab shots whose new TXY couldn't be read (A40.2): their held data stays; sent back with ``known``.
    held_failed: list[list[int]] = field(default_factory=list)
    # Files that couldn't be opened (a lock, a share's error): sent back as ``unread``, tried again.
    unread: list[list[int]] = field(default_factory=list)
    # The folder's mtime as of the last listing: while it stays, a check stats only the files in
    # ``seen`` instead of listing the folder.
    listed_mtime: int | None = None
    next_at: float = 0.0  # Monotonic.
    new: int = 0  # New shots since Live started.
    new_at: float | None = None  # Wall time: when the last new shot came in.
    unsettled: int = 0  # Files still being written at the last check.
    # New shots not yet in a save, and those in the save that runs (until it ends).
    unsaved: set[int] = field(default_factory=set)
    saving: set[int] = field(default_factory=set)
    # Unsaved shots that start a save (0: the setting); raised after a failed save.
    threshold: int = 0
    # Why this folder can't be saved (e.g. RAM only), found by a save; the last save's problem.
    blocked: str = ""
    note: str = ""
    saved_at: float | None = None  # Wall time.
    # When Live itself read each shot (wall time; read again: when that was). A shot it read
    # recently that changes is read again, not a mismatch (``LiveController.LIVE_REREAD_SECONDS``).
    read_at: dict[int, float] = field(default_factory=dict)
    # Auto-convert, while it is on (None: off).
    convert: AutoConvert | None = None
    # A conversion wrote a shot while a check ran: the next check starts at once.
    check_soon: bool = False
    # Monotonic: when the last check, or save, was asked for (Live's backstop, ``LiveController._live_watch``).
    check_started_at: float = field(default_factory=time.monotonic)
    # ``latest_shot``'s answer and the data it is of, so the status bar's refresh doesn't search the
    # metadata each time.
    latest: tuple[Dataset, tuple[int, float | None, bool] | None] | None = None

    def not_opened(self) -> int:
        """New files that couldn't be opened, those about to be tried a second time (``seen``) left out."""
        return sum(entry not in self.seen and int(entry[0]) not in self.shots for entry in self.unread)


def latest_shot(session: LiveSession) -> tuple[int, float | None, bool] | None:
    """The highest shot number Live holds, when it was taken and whether that is its TXY file's time (no
    raw file), as ``DatasetView.shot_time`` has it, from the data in memory; None before the first shot."""
    if session.latest is not None and session.latest[0] is session.dataset:
        return session.latest[1]
    found: tuple[int, float | None, bool] | None = None
    if session.shots:
        shot = max(session.shots)
        metadata = session.dataset.metadata
        # Both lists go up by shot, mostly: the latest is found near the end.
        raw = next((entry[1] for entry in reversed(metadata.get("raw_times") or ())
                    if isinstance(entry, (list, tuple)) and len(entry) == 2 and entry[0] == shot
                    and type(entry[1]) is int), None)
        txy = None if raw is not None else next(
            (entry[2] for entry in reversed(metadata.get("fingerprint") or ())
             if isinstance(entry, (list, tuple)) and len(entry) >= 3 and entry[0] == shot), None)
        found = (shot, raw / 1e9, False) if raw is not None else (shot, int(txy) / 1e9, True) if txy is not None \
            else (shot, None, False)
    session.latest = (session.dataset, found)
    return found


def live_brief(session: LiveSession, name: str, now: float | None = None) -> str:
    """The status bar's phrase for a Live session that is on (LR-9, Tony 2026-11-05): steady while it only
    checks ("Live checking run_1 · 12 new shots"), changed while it reads, converts or saves new shots. It
    ends with the latest shot and its age as of ``now`` (LR-11: "· latest shot 1235 · 12 s ago"), the one
    part that ticks (the status bar's refresh)."""
    convert = session.convert
    if session.request == "check" and session.reading:
        text = f"Live updating {name} · reading new shots"
    elif convert is not None and convert.request and convert.todo:
        text = f"Live auto-converting {name} · {convert.done:,} of {convert.todo:,}"
    elif session.request == "save":
        text = f"Live saving {name} · {plural(session.new, 'new shot')}"
    else:
        verb = "Live + auto-convert checking" if convert is not None else "Live checking"
        text = f"{verb} {name} · {plural(session.new, 'new shot')}"
    latest = latest_shot(session)
    if latest is None:
        return text
    shot, taken, fallback = latest
    return f"{text} · latest shot {shot}" + ("" if taken is None else f" · {shot_age(taken, fallback, now)}")


# Work Offline: Live reads the folder, so it is off (cache-only browsing).
OFFLINE_LIVE = "Live is off while working offline"


class LiveController:
    """Live (roadmaps/live-monitoring.md) for one ``FolderExplorer``: the selected folder's data,
    checked for new shots a cooldown after each check. New shots stay in RAM until N of them wait
    (or Live stops): then an ordinary load saves the folder in the background.

    The tab keeps its load and display state; the controller reads and sets it through
    ``explorer``, and the tab routes Live's I/O results (owners ``live_owner`` and
    ``live_save_owner``) and ``FolderCache.saveEnded`` here."""
    # A Live check lists the folder at least this often, even if its mtime is unchanged: a network
    # drive may report a folder's mtime late (SMB clients cache it for seconds).
    LIVE_LIST_SECONDS = 60.0
    # A held shot Live itself read less than this long ago that changes (its writer paused longer
    # than the settle age, so it was read unfinished) is read again and replaces the held one, by
    # Tony's decision; an older one that changes still stops Live as mismatched (a remount or a copy).
    # Five minutes covers the next listing (the next new shot, or once a minute) and the next save.
    LIVE_REREAD_SECONDS = 300.0
    # How long the tab's Live line and Folder details say that shots were read again.
    LIVE_REREAD_NOTE_SECONDS = 60.0
    # Live's backstop (``_live_watch``): how often it looks, and how long Live may go without asking for a check
    # (at least this, and at least ``LIVE_STALL_INTERVALS`` check intervals) before it says so and asks for one.
    LIVE_WATCH_SECONDS = 10.0
    LIVE_STALL_SECONDS = 60.0
    LIVE_STALL_INTERVALS = 4

    def __init__(self, explorer: FolderExplorer) -> None:
        # The tab, which owns this controller. Held weakly: a reference cycle would keep the tab's
        # wrapper alive after Qt deletes the tab (until the garbage collector runs), where it now
        # goes with its C++ object. The timer below is the tab's child, so it goes with the tab.
        self._explorer = weakref.ref(explorer)
        # The folder watched while Live is on, and every folder whose Live work isn't finished.
        self.live: LiveSession | None = None
        self._live_sessions: dict[str, LiveSession] = {}
        # Shots Live read again, by folder: the note and when (monotonic), shown for a minute
        # (``live_reread_note``), also after Live stops and its session ends.
        self._reread_notes: dict[str, tuple[str, float]] = {}
        # The open converter question (A39.5's share warning, Q38.1's choice): one at a time, never modal.
        self.box: QMessageBox | None = None
        self._live_timer = QTimer(explorer)
        self._live_timer.setSingleShot(True)
        self._live_timer.timeout.connect(self._live_tick)
        self._watch_timer = QTimer(explorer)
        self._watch_timer.setInterval(round(self.LIVE_WATCH_SECONDS * 1000))
        self._watch_timer.timeout.connect(self._live_watch)

    @property
    def explorer(self) -> FolderExplorer:
        explorer = self._explorer()
        assert explorer is not None, "the tab owns its Live controller"
        return explorer

    def session(self, path: str) -> LiveSession | None:
        """The Live session of ``path``: watched, or with a save still to run or finish."""
        return self._live_sessions.get(path)

    def sessions(self) -> list[LiveSession]:
        """This tab's Live sessions, the watched one first, then those whose save hasn't ended (memory
        only; the Activity window)."""
        sessions = list(self._live_sessions.values())
        if self.live is not None and self.live in sessions:
            sessions.remove(self.live)
            sessions.insert(0, self.live)
        return sessions

    def watching(self, path: str | None) -> bool:
        """Live is on for ``path`` (checking, or stopped by an error until Retry)."""
        return self.live is not None and self.live.path == path

    def live_unavailable(self, path: str) -> str:
        """Why Live can't watch ``path`` now ("" if it can)."""
        explorer = self.explorer
        name = os.path.basename(path.rstrip(os.sep)) or path
        dataset = explorer.displayed_dataset
        if explorer.closed:
            return "This tab is closing"
        if explorer.model.cache.offline:
            return OFFLINE_LIVE
        if archive_names.within(path):
            return "Live watches folders: a zip file doesn't get new shots"
        if why := copying(explorer.model.cache, path):
            return why
        if path in explorer.model.cache.mismatched:
            return f"{name}'s cached data doesn't match the folder: Review… it first"
        if ((explorer.loading and explorer._load_path == path)
                or (explorer.load_waiting and explorer._dwell_path == path)):
            return f"Wait for {name} to finish loading"
        if ((explorer.folder_opened_path != path or explorer.folder_opened_data is None or dataset is None
                or dataset.path != path or "fingerprint" not in dataset.metadata) and not self._no_shots_yet(path)):
            return "Select a folder with loaded data, or with no shots yet, to watch it for new shots"
        return ""

    def _no_shots_yet(self, path: str) -> bool:
        """Whether Live can watch ``path`` from no data, before its first shot: this session's
        listing found no TXY files in it (subfolders or not: Live reads only the folder's own
        files, never its subfolders'), and none of its data is shown, held or cached. Live is
        a deliberate click, so any folder may be watched."""
        node = self.explorer.model.nodes.get(path)
        cache = self.explorer.model.cache
        return (node is not None and node.report is not None and not node.cached_report and not node.error
                and node.txy_count == 0 and cache.latest_dataset(path) is None and not cache.disk_cached(path))

    def live_state(self) -> tuple[bool, str]:
        """Whether the toolbar's Live can be used now (to turn Live on or off), and its tooltip."""
        explorer = self.explorer
        if self.live is not None:
            name = os.path.basename(self.live.path.rstrip(os.sep)) or self.live.path
            return True, (f"Live: watching {name} for new shots\nClick to stop. New shots not yet in the "
                          "disk cache are saved in the background.")
        reason = self.live_unavailable(explorer.selected_path_globally)
        if reason:
            return False, f"Live\n{reason}."
        name = os.path.basename(explorer.selected_path_globally.rstrip(os.sep)) or explorer.selected_path_globally
        return True, (f"Live: watch {name} for new shots\nChecks the folder {explorer.model.cache.live_interval:g} s "
                      "after each check and adds new TXY files once written. The folder tree is locked "
                      "while Live is on; switching tabs turns it off.")

    def start_live(self) -> bool:
        """Turn Live on for the selected folder, whose data is shown, or which has no shots yet
        (shown as data with none). Whether it started."""
        explorer = self.explorer
        path = explorer.selected_path_globally
        if self.live is not None or self.live_unavailable(path):
            return False
        dataset = explorer.displayed_dataset
        if dataset is None or dataset.path != path or explorer.folder_opened_path != path:
            # Before the first shot: Live starts from no data; its first check lists the folder.
            dataset = explorer.model.cache.empty_dataset(path)
            explorer.load_source, explorer.load_cache_reason, explorer._load_cache_pending = "", "", False
            explorer.load_counts = {}
            explorer._display(path, dataset, {"verified": True})
        session = self._live_sessions.get(path)
        if session is None:
            session = self._live_sessions[path] = LiveSession(path, time.time(), set(dataset.data), dataset)
        elif session.dataset is not dataset and dataset.metadata.get("loaded_at", 0) >= session.dataset.metadata.get(
                "loaded_at", 0):
            session.dataset, session.shots = dataset, set(dataset.data)
        session.on, session.error = True, ""
        session.check_started_at = time.monotonic()
        self.live = session
        self._watch_timer.start()
        if path in explorer.model.cache.auto_convert and session.convert is None:
            self._convert_on(session)
        # Live's first check is the folder's check now: an earlier failure's Retry is replaced by Live's.
        explorer.load_error = ""
        self._set_browsing_enabled(False)
        if not session.request:
            self._live_next(0.0)
        logging.info("Live on: %s", path)
        self._live_changed()
        return True

    def stop_live(self, save: bool = True) -> None:
        """Turn Live off: no more checks. Its new shots not yet in the disk cache are saved in the
        background (unless not ``save``), after a save that is still running."""
        explorer = self.explorer
        session = self.live
        if session is None:
            return
        self.live = None
        session.on = False
        self._live_timer.stop()
        self._watch_timer.stop()
        if session.request == "check":
            session.request = ""  # Its cancellation below isn't an error.
            explorer.model.cache.cancel(explorer.live_owner, "load", session.path)
        self._convert_off(session)
        if not explorer.closed:
            self._set_browsing_enabled(True)
        if save:
            self._live_save(session)
        self._live_forget(session)
        activity.record(activity.Finished(
            f"live:{explorer.live_owner}:{session.path}", "live", "Live", session.path, time.time(),
            "failed" if session.error else "ok", session.error, session.started_at, (explorer.live_owner,),
            route=activity.Route("live", explorer.live_owner, path=session.path),
            details=(f"Checks: {session.checks:,} · new shots: {session.new:,}",)))
        logging.info("Live off: %s", session.path)
        self._live_changed()

    def resume_live(self) -> None:
        """Retry after an error: check the folder again (listing it) and go on; and convert again
        after auto-convert stopped on an error."""
        session = self.live
        if session is None:
            return
        if session.convert is not None and session.convert.error:
            session.convert.error = session.convert.refused = ""
            if not session.error:
                if not session.request:
                    self._live_next(0.0)
                self._live_changed()
                return
        if not session.error:
            return
        session.error, session.since, session.listed_mtime = "", None, None
        if not session.request:
            self._live_next(0.0)
        self._live_changed()

    def _live_changed(self) -> None:
        explorer = self.explorer
        if explorer.closed:
            return
        explorer._update_activity()
        explorer.liveChanged.emit()
        explorer.loadStateChanged.emit()

    def _set_browsing_enabled(self, enabled: bool) -> None:
        """Live locks the tree, path bar and Deselect: the window is about the plots then."""
        explorer = self.explorer
        for widget in (explorer.tree, explorer.path_edit, explorer.deselect_button):
            widget.setEnabled(enabled)

    def _live_next(self, delay: float | None = None) -> None:
        """The next check, ``delay`` seconds from now (the setting: from the end of this one)."""
        session = self.live
        if session is None or self.explorer.closed:
            return
        if delay is None and session.check_soon:
            delay = 0.0  # A conversion wrote a shot during the check that just ended.
        session.check_soon = False
        delay = self.explorer.model.cache.live_interval if delay is None else delay
        session.next_at = time.monotonic() + delay
        self._live_timer.start(round(delay * 1000))

    def _live_tick(self) -> None:
        """Check the folder, or save it first when N new shots wait (Settings → Cache)."""
        explorer = self.explorer
        session = self.live
        if explorer.closed or session is None or session.error or session.request:
            return
        cache = explorer.model.cache
        self._convert_tick(session)
        threshold = session.threshold or cache.live_autosave_shots
        if (len(session.unsaved) >= threshold and not session.saving and not self._live_save_blocked(session)
                and session.path not in cache.pending_saves and not cache.disk_cache_saving(session.path)
                and self._live_save(session)):
            explorer._update_activity()
            return
        dataset = session.dataset
        # Shots it couldn't read: read again only if they change.
        known = [list(entry) for entry in dataset.metadata.get("fingerprint", ()) if int(entry[0]) not in dataset.data]
        known += [list(entry) for entry in session.held_failed]
        recent = time.monotonic() - session.listed_at < self.LIVE_LIST_SECONDS
        payload = {"live": True, "live_since": session.since if recent else None, "known": known,
                   "prefer_base": dataset.signature, "identity": session.identity,
                   "identity_root": session.identity_root, "seen": session.seen, "seen_names": session.seen_names,
                   "listed_mtime": session.listed_mtime if recent else None, "check_level": cache.check_level,
                   "recent": self._live_recent(session), "unread": session.unread}
        if not cache.submit(explorer.live_owner, 0, session.path, "load", payload, priority=True):
            self._live_halt(session, "Live check couldn't be queued — Retry")
            return
        session.request, session.reading = "check", False
        session.check_started_at = time.monotonic()
        explorer._update_activity()

    def stall_seconds(self) -> float:
        """How long Live may go without asking for a check before its backstop steps in."""
        return max(self.LIVE_STALL_SECONDS, self.LIVE_STALL_INTERVALS * self.explorer.model.cache.live_interval)

    def _live_watch(self) -> None:
        """Live's backstop, every ``LIVE_WATCH_SECONDS`` while Live is on: a check, save or conversion Live
        thinks is in flight with none behind it in ``FolderCache`` (none queued, running or waiting its turn),
        or no check timed at all, for ``stall_seconds``, is lost; it is logged with Live's state and Live
        goes on (a check now; the conversion at the next tick). A request still there is its helper's to
        time out (no progress: IOService), never replaced beside itself. Live stopped on an error waits for
        Retry, and a converter question for its answer."""
        explorer = self.explorer
        session = self.live
        if explorer.closed or session is None or session.error:
            return
        cache, path, now = explorer.model.cache, session.path, time.monotonic()
        stall = self.stall_seconds()
        convert = session.convert
        if (convert is not None and convert.request and now - convert.requested_at > stall
                and not cache.has_request(explorer.live_owner, "convert", path)):
            logging.warning("Live auto-convert: no conversion of %s running for %.0f s, though one was asked for; "
                            "converting again at the next check (%s)", path, now - convert.requested_at,
                            self._live_state(session))
            convert.request, convert.todo, convert.done = False, 0, 0
            convert.ended_at = now
        if now - session.check_started_at <= stall:
            return
        if session.request == "check":
            lost = not cache.has_request(explorer.live_owner, "load", path)
        elif session.request == "save":
            lost = not (cache.has_request(explorer.live_save_owner, "load", path)
                        or cache.save_deferred(explorer.live_save_owner, path))
        else:
            lost = not self._live_timer.isActive()
        if not lost:
            return
        logging.warning("Live: no check started for %.0f s in %s; starting one (%s)", now - session.check_started_at,
                        path, self._live_state(session))
        if session.request == "save":
            # Its shots wait for the next save (none of it runs: nothing to replace).
            session.unsaved |= session.saving
            session.saving = set()
        session.request, session.reading, session.check_soon = "", False, False
        self._live_next(0.0)
        self._live_changed()

    def _live_state(self, session: LiveSession) -> str:
        """Live's state for the log (the backstop's warnings)."""
        cache = self.explorer.model.cache
        convert = session.convert
        state = (f"request={session.request!r}, reading={session.reading}, check_soon={session.check_soon}, "
                 f"timer={self._live_timer.isActive()}, checks={session.checks}, unsaved={len(session.unsaved)}, "
                 f"saving={len(session.saving)}, interval={cache.live_interval:g} s")
        if convert is None:
            return state + ", auto-convert off"
        return state + (f", convert request={convert.request}, error={convert.error!r}, question={self.box is not None}, "
                        f"ended {time.monotonic() - convert.ended_at:.0f} s ago")

    def _live_save_blocked(self, session: LiveSession) -> str:
        """Why the folder's new shots can't be saved to the disk cache, in a few words for the
        summary line ("" if they can); ``LIVE_BLOCKED`` explains each in the tooltip."""
        cache = self.explorer.model.cache
        path = session.path
        if not folder_cache.store_options():
            return "disk cache off"
        if cache.folder_prefs(path)["no_cache"]:
            return "Don't cache"
        if cache.no_root(path) is not None:
            return "RAM only"
        if cache.pending_root(path) is not None:
            return "RAM only until confirmed"
        if path in cache.mismatched:
            return "cached data mismatched"
        return session.blocked

    def _live_save(self, session: LiveSession) -> bool:
        """Save the folder's new shots in the background (an ordinary load that re-reads them):
        now, or after its running save. Whether a save was started."""
        if not session.unsaved or session.request or self._live_save_blocked(session):
            return False
        cache = self.explorer.model.cache
        # Saved from RAM: the folder is listed and its files checked, none read (``io_ops.save_held.save_held``).
        payload = {"cache": folder_cache.store_options(), "signature": "", "no_cache": False, "check_level": cache.check_level,
                   "limits": cache.large_limits(), "deliberate": False, "allow_large": False,
                   "prefer_base": session.dataset.signature, "save_memory": True,
                   "identity": session.identity, "identity_root": session.identity_root,
                   "recent": self._live_recent(session)}
        if not cache.save(self.explorer.live_save_owner, session.path, payload):
            session.note = "Save queue full"
            return False
        session.saving |= session.unsaved
        session.unsaved = set()
        session.request, session.reading = "save", False
        session.check_started_at = time.monotonic()
        return True

    def _live_recent(self, session: LiveSession) -> list[int]:
        """The shots Live itself read within ``LIVE_REREAD_SECONDS``: read again if they change. And those that
        changed then but couldn't be opened since (``unread``)."""
        oldest = time.time() - self.LIVE_REREAD_SECONDS
        for shot in [shot for shot, at in session.read_at.items() if at < oldest]:
            del session.read_at[shot]
        return sorted(set(session.read_at) | {int(entry[0]) for entry in session.unread
                                              if int(entry[0]) in session.shots})

    def _live_reread(self, session: LiveSession, entries: list[dict[str, Any]]) -> None:
        """Shots Live read recently that changed since and were read again: one WARNING each (for
        Tony to report: the converter writing to a temporary name and renaming it avoids this), and
        a note on the Live line and in Folder details for ``LIVE_REREAD_NOTE_SECONDS``. Those read
        again from HeLab's TXY converted since (``converted``: no writer paused) are logged as INFO only."""
        now = time.time()

        def when(nanoseconds: int) -> str:
            try:
                return datetime.fromtimestamp(nanoseconds / 1e9).astimezone().isoformat(timespec="milliseconds")
            except (ValueError, OverflowError, OSError):  # A corrupt far-future mtime (Windows' localtime).
                return f"{nanoseconds} ns"
        paused: list[dict[str, Any]] = []
        for entry in entries:
            shot = int(entry["shot"])
            (old_size, old_mtime), (new_size, new_mtime) = entry["old"], entry["new"]
            if entry.get("converted"):
                # HeLab's TXY of a held shot, converted since Live read it (A39.2): the shot's data, no writer at fault.
                logging.info("Live: shot %s read again from HeLab's TXY converted since%s: %s", shot,
                             "" if entry.get("read") else " (now unreadable)", entry.get("path", ""))
                session.read_at[shot] = now
                continue
            paused.append(entry)
            read_at = session.read_at.get(shot)
            logging.warning(
                "Live: shot %s changed %s after Live read it, read again%s: %s (size %s → %s bytes, mtime %s → %s). "
                "The converter writing to a temporary name and renaming it avoids this.", shot,
                f"{now - read_at:.0f} s" if read_at is not None else "some time", "" if entry.get("read") else
                " (now unreadable)", entry.get("path", ""), f"{old_size:,}", f"{new_size:,}", when(old_mtime),
                when(new_mtime))
            session.read_at[shot] = now
        if not paused:
            return
        shots = sorted(int(entry["shot"]) for entry in paused)
        note = (f"Shot {shots[0]} changed after it was read (writer paused past the settle time?): read again" if len(shots) == 1
                else f"Shots {', '.join(map(str, shots[:5]))}{' …' if len(shots) > 5 else ''} changed after they "
                     "were read (writer paused past the settle time?): read again")
        self._reread_notes[session.path] = (note, time.monotonic())

    def live_reread_note(self, path: str) -> str:
        """Shots of ``path`` that Live read again in the last ``LIVE_REREAD_NOTE_SECONDS`` ("" if none)."""
        note, at = self._reread_notes.get(path, ("", -math.inf))
        if time.monotonic() - at >= self.LIVE_REREAD_NOTE_SECONDS:
            self._reread_notes.pop(path, None)
            return ""
        return note

    def _live_forget(self, session: LiveSession) -> None:
        """A session that is off with no save left to run or finish is done."""
        if not session.on and not session.request and not session.saving:
            self._live_sessions.pop(session.path, None)

    def _live_halt(self, session: LiveSession, message: str) -> None:
        """Stop checking (Live stays on, data kept): Retry checks again, Live off saves."""
        logging.warning("Live stopped for %s: %s", session.path, message)
        session.error = message
        events.notify(events.LIVE_ERROR, f"Live stopped for {session.path}: {message}", path=session.path,
                      error=message)  # For hooks (helab/utils/events.py); no desktop notification.
        self._live_timer.stop()
        self._live_changed()

    def _live_event(self, request: IORequest, event: dict[str, Any]) -> None:
        explorer = self.explorer
        session = self._live_sessions.get(request.path)
        kind = event["kind"]
        if request.operation == "convert":
            if session is not None:
                self._convert_event(session, event)
            return
        if session is None:
            # A save of a folder this tab no longer watches: its data shows if this tab shows the folder.
            if (kind == "loaded" and request.path == explorer.selected_path_globally
                    and explorer.folder_opened_path == request.path):
                self._live_display(request.path, event)
            return
        if kind == "file_started":
            session.reading = True
        elif kind == "loaded":
            self._live_loaded(session, event)
        elif kind == "live_unchanged":
            self._live_unchanged(session, event)
        elif kind in ("error", "cancelled", "shots_missing", "too_large"):
            if not session.request:
                return  # Cancelled by this tab (Live off).
            what, session.request = session.request, ""
            if kind == "shots_missing":
                count = int(event.get("missing_count", 0))
                reason = event.get("reason")
                message = ("another folder is at this path now (drive or data root changed)" if reason == "root"
                           else f"{plural(count, 'shot')} changed in the folder" if reason == "changed"
                           else f"{plural(count, 'shot')} missing from the folder")
            elif kind == "too_large":
                message = large_text(int(event.get("estimate", 0)), bool(event.get("refused")),
                                     self.explorer.model.cache.ram_limits.load_refuse)
            else:
                message = str(event.get("message") or "Cancelled — Retry").removesuffix(" — Retry")
            if what == "save":
                session.unsaved |= session.saving
                session.saving = set()
                session.note = f"Save failed: {message}"
            if session.on:
                self._live_halt(session, message)
            else:
                self._live_forget(session)
        else:
            return
        explorer._update_activity()

    def _live_display(self, path: str, event: dict[str, Any]) -> None:
        """Show a Live result as a load's: the shown dataset is replaced (plots keep theirs)."""
        explorer = self.explorer
        explorer.load_source = event.get("source", "")
        explorer.load_counts = dict(event.get("load_counts", {}))
        explorer.load_cache_reason = event.get("cache_reason", "")
        explorer._load_cache_pending = bool(event.get("disk_cache_pending"))
        if "modified" in event:
            explorer.model.observe_modified(path, event["modified"], event.get("modified_observed_at", time.time()))
        dataset = event["dataset"]
        assert isinstance(dataset, Dataset)
        explorer._display(path, dataset, event)

    def _live_loaded(self, session: LiveSession, event: dict[str, Any]) -> None:
        """A check (or save) brought new shots: shown at once, and saved later."""
        explorer = self.explorer
        dataset = event["dataset"]
        assert isinstance(dataset, Dataset)
        what, session.request = session.request, ""
        new = set(dataset.data) - session.shots
        if what == "check":
            now = time.time()
            session.read_at.update(dict.fromkeys(new, now))
        reread = [entry for entry in event.get("live_reread") or () if isinstance(entry, dict)]
        if reread:
            self._live_reread(session, reread)
        # Read again: their new data is saved too (a save's own result saves it with this one).
        changed = {int(entry["shot"]) for entry in reread}
        session.dataset, session.shots = dataset, set(dataset.data)
        session.new += len(new)
        if new:
            session.new_at = time.time()
        session.checks += 1
        session.checked_at, session.reading = time.time(), False
        session.seconds = event.get("live_seconds")
        session.since = event.get("live_since")  # (A save's listing doesn't say: the next check lists.)
        session.unsettled = int(event.get("unsettled_files", 0))
        session.listed = True
        if event.get("live_listed"):
            # A check's listing; a save's isn't Live's (it reports no ``live_listed_mtime``), so it doesn't put
            # off the listing at least once a minute (``LIVE_LIST_SECONDS``).
            session.listed_at = time.monotonic()
        self._live_observed(session, event)
        if event.get("disk_cache_pending"):
            # Saved with this result (a save, or another tab's load the check joined).
            session.saving |= new
        elif what == "save":
            if not event.get("cached"):
                # Nothing could be saved (e.g. the cache couldn't be opened): not tried again.
                session.blocked = "cache unavailable"
                session.unsaved |= session.saving | new
            session.saving = set()
        else:
            session.unsaved |= new | changed
        if (explorer.selected_path_globally == session.path
                and (session.on or explorer.folder_opened_path == session.path)):
            self._live_display(session.path, event)
        if session.on and not session.error:
            self._live_next()
        else:
            self._live_forget(session)

    def _live_unchanged(self, session: LiveSession, event: dict[str, Any]) -> None:
        explorer = self.explorer
        session.request, session.reading = "", False
        session.checks += 1
        session.checked_at = time.time()
        session.seconds = event.get("live_seconds")
        session.since = event.get("live_since")
        session.unsettled = int(event.get("unsettled_files", 0))
        session.listed = bool(event.get("live_listed"))
        if session.listed:
            session.listed_at = time.monotonic()
        self._live_observed(session, event)
        if session.listed and explorer._unchecked_path == session.path:
            # Listed: no shot is missing and none is new, so the shown data is the folder's.
            explorer._unchecked_path = None
        if session.on and not session.error:
            self._live_next()

    @staticmethod
    def _live_observed(session: LiveSession, event: dict[str, Any]) -> None:
        """What a check found besides shots: the folder's identity and its marker's folder (the first
        listing's are the session's), the new files it saw but didn't read, and the folder's mtime
        as of its listing. (A save's load reports none of these.)"""
        if "live_seen" in event:
            session.seen = [list(entry) for entry in event["live_seen"]]
            session.seen_names = [str(name) for name in event.get("live_seen_names") or ()]
        if "live_failed" in event:
            session.held_failed = [list(entry) for entry in event["live_failed"]]
        if "live_unread" in event:
            unread = [list(entry) for entry in event["live_unread"]]
            if new := [entry for entry in unread if entry not in session.unread]:
                logging.warning("Live: %s of %s couldn't be opened, tried again: %s", plural(len(new), "new file"),
                                session.path, event.get("live_unread_reason", ""))
            session.unread = unread
        if "live_listed_mtime" in event:
            session.listed_mtime = event["live_listed_mtime"]
        if not session.identity and event.get("live_identity"):
            session.identity = str(event["live_identity"])
            root = event.get("live_identity_root")
            session.identity_root = str(root) if isinstance(root, str) else None

    def _live_save_ended(self, path: str, outcome: str) -> None:
        """A save of the folder ended (``FolderCache.saveEnded``, through the tab)."""
        explorer = self.explorer
        session = self._live_sessions.get(path)
        if (explorer.closed or session is None or not session.saving or session.request == "save"
                or explorer.model.cache.disk_cache_saving(path)):
            return
        if outcome == "failed":
            session.unsaved |= session.saving
            session.note = explorer.model.cache.cache_status(path).error or "Cache save failed"
            # Tried again once N more new shots have come.
            session.threshold = len(session.unsaved) + explorer.model.cache.live_autosave_shots
        else:
            session.note = "Cache update waiting for your answer" if outcome == "pending" else ""
            session.threshold = 0
            if outcome in ("saved", "superseded"):
                session.saved_at = time.time()
        session.saving = set()
        self._live_forget(session)
        explorer._update_activity()

    # Auto-convert (TXY converter stage 4, Q6.8): on while Live watches, or armed before it starts
    # (``FolderCache.auto_convert``: Live started there converts at once); reset each session (Q9.6).

    def auto_converting(self, path: str | None = None) -> bool:
        """Whether Live converts new raw shots of ``path`` (the watched folder by default)."""
        session = self.live
        return session is not None and session.convert is not None and path in (None, session.path)

    def convert_folder(self) -> str:
        """The folder auto-convert is for: the watched one, or else the selected one ("" if none)."""
        return self.live.path if self.live is not None else self.explorer.selected_path_globally

    def auto_convert_armed(self, path: str) -> bool:
        """Whether Live started in ``path`` auto-converts at once (armed, not watching it now)."""
        session = self.live
        return (session is None or session.path != path) and path in self.explorer.model.cache.auto_convert

    def set_auto_convert(self, on: bool) -> None:
        """Turn auto-convert on or off for the folder Live watches (remembered for this session,
        so turning Live on there again converts again). Off stops new conversions and cancels a
        running one (its shots written so far stay: each is written whole). Before Live starts it
        arms or disarms the selected folder instead: Live started there converts at once."""
        session = self.live
        cache = self.explorer.model.cache
        if session is None:
            path = self.explorer.selected_path_globally
            if not path or on == (path in cache.auto_convert):
                return
            if on:
                cache.auto_convert.add(path)
            else:
                cache.auto_convert.discard(path)
            logging.info("Live auto-convert %s: %s", "armed" if on else "disarmed", path)
            self._live_changed()
            return
        if on == (session.convert is not None):
            return
        if on:
            cache.auto_convert.add(session.path)
            self._convert_on(session)
            if not session.request and not session.error:
                self._live_next(0.0)  # The first conversion only records: start it now.
        else:
            cache.auto_convert.discard(session.path)
            self._convert_off(session)
        logging.info("Live auto-convert %s: %s", "on" if on else "off", session.path)
        self._live_changed()

    def fill_convert_menu(self, menu: QMenu) -> None:
        """The Auto-convert button's menu: auto-convert, and the folder's converter choices."""
        menu.clear()
        menu.setToolTipsVisible(True)
        session = self.live
        cache, path = self.explorer.model.cache, self.convert_folder()
        if not path:
            return
        name = os.path.basename(path.rstrip(os.sep)) or path
        if session is not None:
            action = menu.addAction("Auto-convert new raw shots")
            assert action is not None
            action.setCheckable(True)
            action.setChecked(session.convert is not None)
            action.setToolTip("Convert each raw file (d<N>.txt) to HeLab's TXY once it is written; the new shots "
                              "then join the data. Off at each start, except in folders set to start at launch "
                              "or armed before Live started.")
        else:
            action = menu.addAction("Arm auto-convert (starts with Live)")
            assert action is not None
            action.setCheckable(True)
            action.setChecked(path in cache.auto_convert)
            action.setToolTip(f"Turn Live on in {name} to start watching it and auto-converting its new raw "
                              "files (d<N>.txt) to HeLab's TXY. Remembered for this session.")
        action.toggled.connect(self.set_auto_convert)
        # Q~2.2: a folder whose TXY list is one profile Auto-convert doesn't convert with offers that profile.
        offer = cache.auto_convert_offer(path)
        taken = cache.taken_convert_with(path)
        if (shown := offer or taken) is not None:
            tag = file_tag(shown)
            action = menu.addAction(f"Convert with {tag} (this folder reads {tag} only)")
            assert action is not None
            action.setCheckable(True)
            action.setChecked(taken is not None)
            action.setToolTip(f"This session, Auto-convert converts {name} with {tag}, the one profile its TXY list "
                              f"reads (right-click › TXY for this folder…), instead of Settings' "
                              f"{cache.convert_profile_tag()}.")
            action.toggled.connect(lambda on: self._convert_with(path, offer if on else None))
        action = menu.addAction("Write TXY beside the raw files in this folder…")
        assert action is not None
        action.setCheckable(True)
        action.setChecked(cache.write_beside(path))
        why = explorer_convert.beside_unavailable(cache, path)
        action.setEnabled(not why)
        action.setToolTip(f"Not available: {why}" if why else (
            f"HeLab's TXY (d_txy_helab_<tag>_<N>.txt) go into {name} itself, beside the raw files, instead of HeLab's "
            "own folder; HeLab writes nothing else there and never replaces a file. Saved for this folder."))
        action.toggled.connect(lambda on: self._set_write_beside(path, on))
        action = menu.addAction("Start Live and auto-convert here when HeLab launches")
        assert action is not None
        action.setCheckable(True)
        action.setChecked(live_launch.starts_at_launch(path))
        other = live_launch.launch_folder()
        action.setToolTip("At launch HeLab opens this folder alone, in one tab, and starts Live with auto-convert. "
                          "One folder only: Live runs in one folder."
                          + (f" Replaces the folder set now: {other}" if other and other != FolderCache.key(path)
                             else ""))
        action.toggled.connect(lambda on: self._set_starts_at_launch(path, on))
        threshold = low_hits_threshold()
        action = menu.addAction(f"Notify when a converted shot has fewer than {threshold:,} hits…" if threshold
                                else "Notify about low-count shots: off…")
        assert action is not None
        action.setToolTip("A system notification, once per shot (0: never)")
        action.triggered.connect(self._ask_low_hits)

    def _convert_with(self, path: str, profile: Any) -> None:
        """Live's offer (Q~2.2) taken or undone: the next conversion uses it."""
        self.explorer.model.cache.set_convert_with(path, profile)
        self._live_changed()

    def set_write_beside(self, path: str, on: bool) -> None:
        """Write TXY beside the raw files in ``path``, as the Auto-convert menu sets it (asked first when turned on):
        for the Folder info window's Flags (Q64.5)."""
        self._set_write_beside(path, on)

    def _set_write_beside(self, path: str, on: bool) -> None:
        explorer = self.explorer
        name = os.path.basename(path.rstrip(os.sep)) or path
        share = cache_location.share_of(path) if on else ""
        if share:  # (A39.5: on a share, its warning instead; yes confirms the folder for this session.)
            if not explorer_convert.confirm_beside_on_share(explorer, path, share):
                self._live_changed()
                return
        elif on and QMessageBox.question(
                explorer, "Write TXY beside the raw files?",
                f"HeLab will write its converted TXY files (d_txy_helab_<tag>_<N>.txt) into {name} itself, beside the raw "
                "files, for every shot it converts from now on. It writes nothing else there and never replaces "
                f"or removes a file there (apart from its own unfinished temporary TXY).\n\n{path}") \
                != QMessageBox.StandardButton.Yes:
            self._live_changed()
            return
        explorer.model.cache.set_write_beside(path, on)

    def _set_starts_at_launch(self, path: str, on: bool) -> None:
        live_launch.set_starts_at_launch(path, on)
        if on:
            self.explorer.model.cache.auto_convert.add(path)
            if self.live is not None and self.live.path == path and self.live.convert is None:
                self.set_auto_convert(True)
        self._live_changed()

    def _ask_low_hits(self) -> None:
        value, accepted = QInputDialog.getInt(
            self.explorer, "Low-count notifications",
            "Notify when a converted shot has fewer hits than (0: never):", low_hits_threshold(), 0, 10**9, 100)
        if accepted:
            set_low_hits_threshold(value)
            self._live_changed()

    def _convert_on(self, session: LiveSession) -> None:
        session.convert = AutoConvert(time.time())

    def _convert_off(self, session: LiveSession) -> None:
        convert, session.convert = session.convert, None
        if convert is not None and convert.request:
            self.explorer.model.cache.cancel(self.explorer.live_owner, "convert", session.path)
        # Its open question goes with it (a later auto-convert isn't held by it; its answer would find no session).
        box, self.box = self.box, None
        if box is not None:
            box.close()

    def _convert_tick(self, session: LiveSession) -> None:
        """Ask for the folder's next conversion with Live's check: one at a time, at least a check
        interval after the last one ended (a raw file is taken as finished only when two
        conversions found it unchanged, so they must be that far apart)."""
        convert = session.convert
        cache = self.explorer.model.cache
        if (convert is None or convert.request or convert.error or self.box is not None
                or time.monotonic() - convert.ended_at < cache.live_interval):
            return
        destination = explorer_convert.instead_of_beside(session.path)  # (The user's choice this session.)
        if destination is None and cache.write_beside(session.path) and (
                share := explorer_convert.share_to_confirm(session.path)):
            # A39.5: beside the raw files on a share, asked once per folder this session; nothing converts meanwhile.
            path = session.path
            self.box = explorer_convert.ask_live_beside_on_share(
                self.explorer, path, share, lambda choice: self._share_answered(path, choice))
            return
        profile = cache.auto_convert_profile(session.path)
        if cache.converting_with(session.path, profile):
            return  # (Convert this folder… of another profile runs: Live's next tick converts, TP-5.)
        # (Files found unreadable before this auto-convert began are tried again: a new Live session's first look.)
        if not cache.convert(self.explorer.live_owner, session.path, destination=destination,
                             beside=None if destination is None else False, profile_used=profile,
                             retry_unreadable_since=convert.started_at):
            convert.error = "the conversion couldn't be queued"
            logging.warning("Live auto-convert stopped for %s: %s", session.path, convert.error)
            self._convert_stopped(session)
            return
        convert.request, convert.todo, convert.done = True, 0, 0
        convert.requested_at = time.monotonic()

    def _convert_stopped(self, session: LiveSession) -> None:
        """Auto-convert stopped without a helper's failure (one couldn't be queued, or Work Offline refused it):
        said in the session's history (the Activity window, Q62.4; a helper's failure IOService reports)."""
        convert = session.convert
        if convert is None:
            return
        live_owner = self.explorer.live_owner
        activity.record(activity.Finished(
            f"autoconvert:{live_owner}:{session.path}:{time.time()}", "live", "Auto-convert", session.path,
            time.time(), "failed", convert.error, convert.started_at, (live_owner,),
            route=activity.Route("autoconvert", live_owner, path=session.path),
            details=(f"Converted {convert.converted:,} since it was turned on",)))

    def _share_answered(self, path: str, choice: str) -> None:
        """Live's auto-convert beside the raw files on a share (A39.5): beside (confirmed this session), HeLab's
        cache folder instead (this session), or auto-convert off."""
        self.box = None
        session = self.live
        if session is None or session.path != path or session.convert is None:
            return
        logging.info("Live auto-convert on the share of %s: %s", path, choice)
        if choice == "beside":
            explorer_convert.confirm_share(path)
        elif choice == "cache":
            explorer_convert.write_instead(path, "cache")
        else:
            self.set_auto_convert(False)
            return
        self._convert_tick(session)
        self._live_changed()

    def _refusal_answered(self, path: str, choice: str) -> None:
        """Q38.1: after a refused beside write, Retry, or HeLab's cache or temp folder for this session's
        auto-convert; Not now leaves it stopped (Retry on the Live line)."""
        self.box = None
        session = self.live
        if session is None or session.path != path or session.convert is None:
            return
        convert = session.convert
        logging.info("Live auto-convert after a refused beside write in %s: %s", path, choice)
        if choice not in ("retry", "cache", "temp"):
            return
        if choice != "retry":
            explorer_convert.write_instead(path, choice)  # (The folder's for the session: Folder details too.)
        convert.error = convert.refused = ""
        self._convert_tick(session)
        self._live_changed()

    def _convert_event(self, session: LiveSession, event: dict[str, Any]) -> None:
        """A conversion's events (``io_ops.events``: the converter's kinds)."""
        convert = session.convert
        kind = event["kind"]
        if convert is None or not convert.request:
            return  # Auto-convert was turned off (or Live): its cancellation, or a late event.
        if kind == "convert_plan":
            convert.todo, convert.done = int(event["todo"]), 0
            convert.output, convert.fallback = str(event["output"]), str(event.get("fallback") or "")
            convert.txy_folder = str(event["txy_folder"])
            convert.profile, convert.backend = dict(event["profile"]), str(event["backend"])
            cache = self.explorer.model.cache
            if event.get("key") and session.path not in cache.convert_prefs:
                # Whether its TXY go beside the raw files (Q9.7; saved with its data root): asked once
                # a conversion found the root (the first only records; the helper checks the store too).
                cache.read_convert_prefs(session.path)
        elif kind == "convert_progress":
            convert.done, convert.todo = int(event["done"]), int(event["todo"])
        elif kind == "shot_converted":
            self._converted(session, convert, event)
        elif kind == "shot_waiting":
            convert.waiting[str(event["raw_name"])] = (str(event["reason"]), str(event.get("message") or ""))
        elif kind == "shot_unconvertible":
            name = str(event["raw_name"])
            convert.unconvertible[name] = str(event.get("message") or event["reason"])
            logging.warning("Live auto-convert: %s in %s can't be converted: %s", name, session.path,
                            convert.unconvertible[name])
            if event["reason"] == DAMAGED_REASON:
                convert.damaged.add(name)
                self._notify_damaged(session, event)
        elif kind == "shot_kept":
            convert.kept[int(event["shot"])] = str(event["reason"])
        elif kind == "beside_refused":
            convert.refused = str(event["message"])
            logging.warning("Live auto-convert: %s in %s not written beside: %s", event["txy"], session.path,
                            convert.refused)
        elif kind == "partial_removed":
            logging.info("Live auto-convert removed a leftover temporary TXY: %s", event["file"])
        elif kind == "convert_summary":
            convert.summary_at = time.time()
            convert.waiting = {str(entry[0]): (str(entry[3]), str(entry[4])) if len(entry) >= 5 else ("", "")
                               for entry in event["waiting"]}
            # (A file skipped as unconvertible isn't sent again: its reason is the folder's, kept by FolderCache.)
            reasons = self.explorer.model.cache.convert_reasons.get(session.path, {})
            convert.unconvertible = {str(entry[0]): convert.unconvertible.get(str(entry[0])) or reasons.get(
                str(entry[0]), "can't be converted") for entry in event["unconvertible"]}
            convert.damaged = {name for name, why in convert.unconvertible.items()
                               if name in convert.damaged or why.startswith(DAMAGED_TEXT)}
            counts = (len(event["unconvertible"]), len(event["waiting"]), len(event["kept"]))
            no_hit = len(convert.no_hits) - convert.no_hits_logged
            if event["converted"] or no_hit or counts != convert.logged_counts:
                app_log.milestone("convert_done", folder=session.path, by="live", converted=int(event["converted"]),
                                  no_hit=no_hit, unconvertible=counts[0], waiting=counts[1], kept=counts[2],
                                  output=str(event["output"]), seconds=float(event["seconds"]))
                convert.no_hits_logged, convert.logged_counts = len(convert.no_hits), counts
        elif kind in ("done", "error", "cancelled", "offline"):
            if kind == "offline":
                convert.error = "not while working offline"
                self._convert_stopped(session)  # (No helper ran: IOService has no end to report.)
            elif kind == "error":
                convert.error = str(event.get("message") or "the conversion failed").removesuffix(" — Retry")
            if kind != "offline":
                convert.request = False
                convert.ended_at = time.monotonic()
                convert.passes += kind == "done"
                convert.todo = convert.done = 0
            if convert.error and kind != "cancelled":
                logging.warning("Live auto-convert stopped for %s: %s", session.path, convert.error)
            if kind == "error" and convert.refused and self.box is None:
                # Q38.1: never a silent refusal nor a silent fallback: the user chooses.
                path = session.path
                self.box = explorer_convert.ask_after_refusal(
                    self.explorer, path, convert.refused, lambda choice: self._refusal_answered(path, choice))
        else:
            return
        self.explorer._update_activity()
        self.explorer.loadStateChanged.emit()

    @staticmethod
    def _notify_damaged(session: LiveSession, event: dict[str, Any]) -> None:
        """A damaged raw file (Q18.5): a system notification, once per file (its name, size and mtime)."""
        name = os.path.basename(session.path.rstrip(os.sep)) or session.path
        raw_name = str(event["raw_name"])
        message = str(event.get("message") or "").removeprefix(DAMAGED_TEXT)
        events.notify(events.DAMAGED_RAW, f"{raw_name} in {name} is damaged: {message}. No TXY is made for it; "
                      "later shots go on.", title="HeLab: damaged raw file",
                      key=(events.DAMAGED_RAW, session.path, raw_name, int(event["raw_size"]),
                           int(event["raw_mtime_ns"])),
                      desktop=True, path=session.path, shot=int(event["shot"]), source="convert")

    def _converted(self, session: LiveSession, convert: AutoConvert, event: dict[str, Any]) -> None:
        """A shot converted: its TXY reaches the data through Live's next check (now, or as soon
        as the running one ends); a low-count one notifies (Q9.4), once per shot."""
        shot, hits = int(event["shot"]), int(event["hits"])
        convert.converted += 1
        convert.last_shot, convert.last_hits, convert.last_at = shot, hits, time.time()
        if hits == 0:
            convert.no_hits.add(shot)
        raw_name = str(event["raw_name"])
        convert.waiting.pop(raw_name, None)
        if event.get("read_stop"):  # (Logged and notified once per file, as Folder details' conversions do.)
            convert.stopped[raw_name] = explorer_convert.note_read_stop(session.path, event, "Live auto-convert")
        else:
            convert.stopped.pop(raw_name, None)  # (Converted again, read to its end.)
        threshold = low_hits_threshold()
        if threshold and hits < threshold:
            name = os.path.basename(session.path.rstrip(os.sep)) or session.path
            notified = events.notify(
                events.LOW_COUNTS, f"Shot {shot} of {name}: {hits:,} hits (fewer than {threshold:,}), converted by HeLab",
                title="HeLab: low counts", key=("convert_low_hits", session.path, shot, str(event["raw_sha256"])),
                desktop=True, path=session.path, shot=shot, count=hits, threshold=threshold, source="convert")
            convert.low += notified is not None
        if session.on and not session.error:
            if session.request:
                session.check_soon = True
            else:
                self._live_next(0.0)

    @staticmethod
    def no_hit_shots(session: LiveSession) -> list[int]:
        """Shots whose conversion found no hits: converted so this session, or the data's empty HeLab shots
        (memory only)."""
        found = set(txy_sources.empty_helab_shots(session.dataset.metadata, session.dataset.data))
        if session.convert is not None:
            found |= session.convert.no_hits
        return sorted(found)

    def convert_line(self, session: LiveSession) -> tuple[str, list[str], bool]:
        """Auto-convert's part of the Live line, its tooltip lines, and whether it is amber: stopped on an
        error, shots converted with no hits (A17.1), or a raw file's read stopped early (A37.1) ("" and no
        lines while off)."""
        convert = session.convert
        if convert is None:
            return "", [], False
        empty_text, empty_line = no_hits_text(self.no_hit_shots(session))  # (Once per render.)
        if convert.error:
            text = f"auto-convert stopped: {convert.error}"
        else:
            parts = []
            if convert.request and convert.todo > convert.done:
                parts.append(f"converting {convert.todo - convert.done:,}")
            if convert.converted:
                parts.append(f"{convert.converted:,} converted (last: shot {convert.last_shot})")
            if stuck := convert.stuck():
                parts.append(f"{len(stuck):,} waiting")
            if convert.damaged:
                parts.append(f"{len(convert.damaged):,} damaged")
            if stop_part := explorer_convert.read_stops_text(convert.stopped)[0]:
                parts.append(stop_part)
            if empty_text:
                parts.append(empty_text)
            if others := len(convert.unconvertible) - len(convert.damaged):
                parts.append(f"{others:,} unconvertible")
            if (offer := self.explorer.model.cache.auto_convert_offer(session.path)) is not None:
                parts.append(f"not read here: convert with {file_tag(offer)}?")
            text = "auto-convert " + (", ".join(parts) if parts else "on")
        started = datetime.fromtimestamp(convert.started_at).astimezone()
        lines = [f"Auto-convert on since {started:%H:%M:%S} (this session): each check also converts the folder's "
                 "raw files once written (settled, unchanged at two checks, ending in a newline)"]
        if convert.output:
            where = CONVERT_OUTPUTS.get(convert.output, convert.output)
            lines.append(f"TXY go to {where}" + (f" ({convert.fallback})" if convert.fallback else "")
                         + (f": {convert.txy_folder}" if convert.output != "beside" else ""))
        if convert.profile:
            profile = convert.profile
            lines.append(f"Profile {profile.get('name')} v{profile.get('version')}"
                         + ("" if profile.get("calibrated") else " (uncalibrated)") + f", backend {convert.backend}")
        threshold = low_hits_threshold()
        lines.append(f"Converted: {convert.converted:,}" + (
            f"; last: shot {convert.last_shot}, {convert.last_hits:,} hits at "
            f"{datetime.fromtimestamp(convert.last_at).astimezone():%H:%M:%S}" if convert.last_at is not None else "")
            + (f"; notified below {threshold:,} hits: {convert.low:,}" if threshold else "; low-count notifications off"))
        if empty_line:
            lines.append(empty_line)
        if (offer := self.explorer.model.cache.auto_convert_offer(session.path)) is not None:
            lines.append(f"This folder reads {file_tag(offer)} only (its TXY list), so the TXY Auto-convert writes "
                         f"with {self.explorer.model.cache.convert_profile_tag()} aren't read here. Auto-convert's "
                         f"menu › Convert with {file_tag(offer)}, for this session.")
        if stop_line := explorer_convert.read_stops_text(convert.stopped)[1]:
            lines.append(stop_line)
        settling = len(convert.waiting) - len(convert.stuck())
        if settling:
            lines.append(f"Being written: {plural(settling, 'raw file')} (converted once written)")
        for title, entries in (("Waiting", [f"{name}: {message or reason}" for name, (reason, message)
                                            in sorted(convert.stuck().items())]),
                               ("Damaged (unchanged for 20 s and still failing the format checks; no TXY, "
                                "skipped while unchanged)",
                                [f"{name}: {why.removeprefix(DAMAGED_TEXT)}" for name, why
                                 in sorted(convert.unconvertible.items()) if name in convert.damaged]),
                               ("Can't be converted", [f"{name}: {why}" for name, why
                                                       in sorted(convert.unconvertible.items())
                                                       if name not in convert.damaged]),
                               ("Kept beside (not HeLab's to replace)", [f"shot {shot}: {why}" for shot, why
                                                                         in sorted(convert.kept.items())])):
            if entries:
                lines.append(f"{title} ({len(entries):,}): " + "; ".join(entries[:8])
                             + (" …" if len(entries) > 8 else ""))
        unreadable = self.explorer.model.cache.convert_unreadable.get(session.path, {})
        if names := sorted(name for name in convert.unconvertible if name in unreadable):
            lines.append(f"{', '.join(names[:8])}{' …' if len(names) > 8 else ''}: couldn't be read; Live off and on, "
                         "or Convert this folder…, tries it again.")
        if convert.stuck():
            lines.append("A waiting file is checked again only when it changes.")
        if (instead := explorer_convert.instead_of_beside(session.path)) is not None:
            lines.append(f"This session: TXY go to {explorer_convert.WHERE[instead]} instead of beside the "
                         "raw files (the folder's beside setting stays)")
        if convert.error:
            lines.append(f"Auto-convert stopped: {convert.error}. Retry converts again"
                         + (" (or turn the folder's beside setting off to convert into HeLab's folder)."
                            if convert.refused else "."))
        return text, lines, bool(convert.error or empty_text or convert.stopped)

    def live_line(self, session: LiveSession) -> tuple[str, str, bool]:
        """The summary's third line for a folder Live watches or saves: text, tooltip, amber."""
        now = time.time()
        if session.on and session.error:
            parts = [f"Live stopped: {session.error}"]
        elif session.on:
            parts = ["Live · " + ("reading new shots…" if session.request == "check" and session.reading else
                                  "checking…" if session.request == "check" else
                                  "saving…" if session.request == "save" else
                                  f"checked {relative_age(now - session.checked_at)}" if session.checked_at
                                  else "starting…"),
                     plural(session.new, "new shot") if session.shots else "waiting for the first shot"]
            if session.unsettled:
                parts.append(f"{session.unsettled:,} still being written")
            if unread := session.not_opened():
                parts.append(f"{unread:,} couldn't be opened")
            if not session.request:
                parts.append(f"next check in {max(0, math.ceil(session.next_at - time.monotonic()))} s")
        else:
            parts = ["Live updates off"]
        convert_text, convert_lines, convert_amber = self.convert_line(session)
        if convert_text and session.on and not session.error:
            parts.append(convert_text)
        if reread := self.live_reread_note(session.path):
            parts.append(reread)
        blocked = self._live_save_blocked(session)
        if session.saving:
            parts.append(f"saving {plural(len(session.saving), 'shot')}")
        elif session.unsaved:
            parts.append(f"{len(session.unsaved):,} not cached" + (f" ({blocked})" if blocked else " yet"))
        started = datetime.fromtimestamp(session.started_at).astimezone()
        cache = self.explorer.model.cache
        lines = [f"Live {'on' if session.on else 'off'}: {session.path}",
                 f"Watching since {started:%Y-%m-%d %H:%M:%S}",
                 f"Checks: {session.checks:,}, {cache.live_interval:g} s after each one ends (Settings → General)"]
        if session.seconds is not None:
            lines.append(f"The last check took {session.seconds * 1000:,.0f} ms"
                         + (" (listed the folder)" if session.listed else " (one folder stat: nothing changed)"))
        lines.append(f"New shots: {session.new:,}" + (f"; {session.unsettled:,} still being written, read once "
                                                       "written" if session.unsettled else ""))
        if session.on and (unread := session.not_opened()):
            lines.append(f"{plural(unread, 'new file')} couldn't be opened (locked by another program, or the drive "
                         "had an error): tried again each time Live lists the folder, at least once a minute")
        lines.append(f"Not yet in the disk cache: {len(session.unsaved) + len(session.saving):,}; saved every "
                     f"{cache.live_autosave_shots:,} new shots (Settings → Cache) and when Live stops")
        if blocked:
            lines.append(f"Not saved: {LIVE_BLOCKED.get(blocked, blocked)}")
        if session.saved_at is not None:
            lines.append(f"Last saved: {datetime.fromtimestamp(session.saved_at).astimezone():%H:%M:%S}")
        if reread:
            ago = relative_age(time.monotonic() - self._reread_notes[session.path][1])
            lines.append(f"{reread} {ago} (the log names its old and new size and mtime). A shot Live read in the last "
                         f"{self.LIVE_REREAD_SECONDS / 60:g} minutes that changes is read again; an older one "
                         "that changes stops Live. The converter writing to a temporary name and renaming it "
                         "would avoid this.")
        if session.note:
            lines.append(session.note)
        if session.error:
            lines.append(f"Stopped: {session.error}. Retry checks again; turning Live off saves the new shots.")
        lines.extend(convert_lines)
        # Amber: stopped, or shots converted with no hits (A17.1).
        return " · ".join(parts), "\n".join(lines), bool(session.on and (session.error or convert_amber))

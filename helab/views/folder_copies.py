"""Copying run folders in the app: which copies there are, starting, stopping and resuming them
(``roadmaps/archives.md`` §3; the copying itself is ``helab.io_ops.transfer``, in a helper process).

One ``FolderCopies`` for the app, kept with the cache (``folder_copies``). It holds every copy's record
(``helab.archive.records``) and the running one's progress, in memory; the window and dialog
(``helab.views.CopiesWindow``) only show it. **Cancel** kills the helper, which is always safe: the unfinished copy
stays beside its destination under a name of HeLab's own until the user resumes or discards it.

**The Live block** (Tony, 2026-12-21: refused, not warned). ``in_use`` says why a folder can't be copied now: Live
or a conversion works on it, on a folder inside it or on one that holds it, in any tab. ``copying`` is the other
way round: Live and conversions don't start in a folder being copied. HeLab can't see another computer writing
there, so the helper also lists the folder again at the end, and the dialog warns about a recent change.

**Move to…** is a copy whose cached data then follows it: once every file of the copy is read back and it has its
name, ``FolderCache.repoint`` compares its files with what HeLab cached and moves that. It stays with the original if
anything differs; ``Record.cache_note`` says what became of it and ``follow`` tries again, for any finished copy. The
original itself stays where it is until the user marks it (``mark``) and deletes it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence
from uuid import uuid4

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from helab.archive import names as archive_names
from helab.archive import records
from helab.archive.records import Kind, Record
from helab.utils import events
from helab.utils.activity import Progress
from helab.utils.constants import app_folder
from helab.utils.folder_cache import OFFLINE_TOOLTIP, FolderCache
from helab.utils.number_format import byte_size
from helab.utils.settings_defaults import COPIES_NEEDED_SETTING, DELETABLE_SUFFIX_SETTING, read_setting, setting
from helab.utils.settings_store import app_settings
from helab.views.RepointDialogs import constants_text, left_text, refusal_text

if TYPE_CHECKING:
    from helab.utils.io_service import IORequest
    from helab.views.FolderExplorer import FolderExplorer

Tabs = Callable[[], Sequence[tuple[str, "FolderExplorer"]]]


def doing(record: Record, action: str) -> str:
    """What an action is called while it is queued or runs."""
    pack = record.kind == "pack"
    return {"run": "Packing" if pack else "Copying", "recheck": "Checking again",
            "cache": "Moving its cached data", "mark": "Checking before the original is marked", "unmark": "Giving the original its name back",
            "discard": f"Discarding the unfinished {'zip' if pack else 'copy'}"}[action]


# A file may be fsynced, or its last block read, for longer than a listing goes without progress.
TIMEOUT = 300.0
MARKING = ("mark", "unmark")
STOPPED_PARTWAY = "Marking stopped partway. Undo mark gives the original its own name back, wherever it stopped."
LAST_CHECK = " Before: "  # Between why a check couldn't run and what the one before it found.


def name_of(path: str) -> str:
    return os.path.basename(path.rstrip("/\\")) or path


STAYED = "Its cached data stayed with the original"


def cache_text(runs: Sequence[Mapping[str, Any]], left: Sequence[Sequence[str]] = ()) -> str:
    """What became of the cached data of a copy's original: ``runs`` as ``repointed`` has them, without those HeLab
    cached nothing of; ``left`` its ``settings_left``, which both folders keep as they had them."""
    refused = [run for run in runs if run["outcome"] != "moved"]
    if not runs:
        return "HeLab had no cached data of it."
    first = f"{name_of(str(refused[0]['path']))}: {refusal_text(refused[0])}" if refused else ""
    text = ("Its cached data now belongs to the copy." if not refused else
            f"{STAYED}. {first}." if len(refused) == len(runs) == 1 else
            f"The cached data of {len(runs) - len(refused):,} of {len(runs):,} runs now belongs to the copy; the rest "
            f"stayed with the original, such as {first}.")
    return " ".join(filter(None, (text, constants_text([run for run in runs if run["outcome"] == "moved"]),
                                  left_text(left))))


def copies_needed() -> int:
    """How many checked copies an original needs before it can be marked as deletable (``COPIES_NEEDED_SETTING``)."""
    try:
        return max(1, int(read_setting(app_settings(), COPIES_NEEDED_SETTING)))
    except (TypeError, ValueError):
        return int(setting(COPIES_NEEDED_SETTING).default)


def related(one: str, other: str) -> bool:
    """Whether two folders are the same or one holds the other, by their paths' text (no disk is asked)."""
    first, second = (os.path.normcase(os.path.abspath(path)).rstrip(os.sep) + os.sep for path in (one, other))
    return first.startswith(second) or second.startswith(first)


@dataclass
class Job:
    """An action queued or running on a copy, and its helper's last progress. ``owner``: the cache's job that moves its
    cached data (``cache``), whose helper isn't this object's."""
    action: str
    owner: str = ""
    request: IORequest | None = None
    progress: dict[str, Any] | None = None
    started: bool = False


class FolderCopies(QObject):
    changed = pyqtSignal()  # A record or a job changed (progress several times a second).
    placed = pyqtSignal(str)  # A copy took its name: its path.
    checked = pyqtSignal(str, dict)  # ``check``'s answer: its token and what was found.

    def __init__(self, cache: FolderCache, app_dir: str | None = None) -> None:
        super().__init__(cache)
        self.cache = cache
        self.service = cache.service
        self.app_dir = app_dir or app_folder()
        self.tabs: Tabs = lambda: ()  # Set by the main window.
        self.records: dict[str, Record] = {record.id: record for record in records.load_all(self.app_dir)}
        self.jobs: dict[str, Job] = {}
        self.benchmark: QObject | None = None  # ``ZipBenchmark``, once asked for.
        self.said: dict[str, str] = {}  # What came of marking a copy's original, if not all went well, until the next action.
        self._generations: dict[str, int] = {}
        # Marks whose helper is being stopped: what it wrote until it was gone is read then.
        self._stopping: dict[str, tuple[IORequest, Job]] = {}
        self._exits = QTimer(self)
        self._exits.setInterval(200)
        self._exits.timeout.connect(self._exited)
        self.owner = f"copies-{uuid4().hex}"
        self.service.resultReady.connect(self._event)
        cache.repointed.connect(self._repointed)
        cache.cacheAdminDone.connect(self._cache_ended)

    def detach(self) -> None:
        self.service.resultReady.disconnect(self._event)
        self.cache.repointed.disconnect(self._repointed)
        self.cache.cacheAdminDone.disconnect(self._cache_ended)

    def ordered(self) -> list[Record]:
        """Newest first."""
        return sorted(self.records.values(), key=lambda record: record.created_at, reverse=True)

    def unfinished(self) -> list[Record]:
        return [record for record in self.ordered() if record.unfinished and record.id not in self.jobs]

    # What may run

    def in_use(self, path: str) -> str:
        """Why ``path`` can't be copied now ("" when it can), from memory."""
        if self.service.offline:
            return OFFLINE_TOOLTIP
        if archive_names.within(path):
            return "HeLab can read a zip file but not copy or pack one: copy it with Finder or Explorer"
        for tab, explorer in self.tabs():
            live = explorer.live_control.live
            if live is not None and related(live.path, path):
                return f"Live is on for {name_of(live.path)} in tab “{tab}”: turn it off first"
        for request in (*self.service.active, *self.service.pending, *self.service.retired):
            if request.operation == "convert" and related(request.path, path):
                return f"{name_of(request.path)} is being converted: wait until it ends"
        for _, explorer in self.tabs():
            for folder, conversion in explorer.converter.conversions.items():
                if not conversion.finished and not conversion.error and related(folder, path):
                    return f"{name_of(folder)} is being converted: wait until it ends"
        return ""

    def copying(self, path: str) -> str:
        """Why Live and conversions can't start in ``path`` now: it is being copied or packed ("" if not)."""
        for task, job in self.jobs.items():
            record = self.records[task]
            if job.action in MARKING and any(related(folder, path) for folder in (record.source, record.original) if folder):
                return f"{name_of(record.source)} is being marked as deletable, or getting its name back: wait"
            if job.action == "run" and related(record.source, path):
                return (f"{name_of(record.source)} is being {'packed' if record.kind == 'pack' else 'copied'}: wait, or "
                        "cancel it in Window › Copies")
        return ""

    # What the user asks for

    def check(self, source: str, target: str, compression: str = "", kinds: Sequence[str] | None = None) -> str:
        """Ask what a copy of ``source`` to ``target`` would be (``compression``: a pack with it, of these ``kinds``);
        ``checked`` answers with the returned token."""
        token = uuid4().hex
        if not self.service.submit(f"{self.owner}:check:{token}", 0, source, "archive_check",
                                   {"target": target, "compression": compression,
                                    "kinds": None if kinds is None else list(kinds)}, priority=True):
            token = ""
        return token

    def cancel_check(self, token: str) -> None:
        if token:
            self.service.cancel(f"{self.owner}:check:{token}")

    def start(self, source: str, target: str) -> str:
        """Copy ``source`` to the new folder ``target``; why it wasn't started ("" when it was)."""
        return self._new(source, target, "copy", {})

    def move(self, source: str, target: str) -> str:
        """As ``start``, then its cached data follows the copy. The original stays until the user marks and deletes it."""
        return self._new(source, target, "move", {})

    def pack(self, source: str, target: str, compression: str, kinds: Sequence[str]) -> str:
        """Pack ``source`` into the new zip ``target``, the ``kinds`` of files of ``packing.KINDS``; as ``start``."""
        return self._new(source, target, "pack", {"compression": compression, "kinds": list(kinds)})

    def _new(self, source: str, target: str, kind: Kind, options: dict[str, Any]) -> str:
        if why := self.in_use(source):
            return why
        if any(record.unfinished and os.path.normcase(record.target) == os.path.normcase(target)
               for record in self.records.values()):
            return "An unfinished copy already has that destination (Window › Copies: resume or discard it)"
        record = records.new(kind, source, target, options)
        self.records[record.id] = record
        if why := self._submit(record, "run"):
            del self.records[record.id]
        return why

    def refusal(self, task: str, action: str) -> str:
        """Why ``action`` (run: Resume, discard, recheck, cache, mark, unmark, forget) can't be done to a copy now ("" when it can)."""
        record = self.records.get(task)
        if record is None:
            return "Not listed any more"
        if task in self.jobs:
            return "It is running: cancel it first"
        for other, job in self.jobs.items():  # (Marking reads and writes the lines of all copies of one original.)
            if (action in MARKING or job.action in MARKING) and self._together(record, self.records[other]):
                return f"{doing(self.records[other], job.action)} runs for a copy of the same folder: wait until it ends"
        if action in ("run", "discard"):
            if not record.unfinished:
                return "Nothing is unfinished"
            if action == "run" and record.original:
                return "Its original is marked as deletable: undo that first"
            return self.in_use(record.source) if action == "run" else OFFLINE_TOOLTIP if self.service.offline else ""
        if action == "cache":
            if record.kind == "pack":
                return "A zip has cached data of its own"
            if record.step != "placed" or record.error:
                return "Only for a finished, undamaged copy"
            return "It has moved already" if record.cache_at else OFFLINE_TOOLTIP if self.service.offline else ""
        if action in ("mark", "unmark"):
            if self.service.offline:
                return OFFLINE_TOOLTIP
            if action == "unmark":
                return (self.in_use(record.original) or self.in_use(record.source)) if record.original else "The original isn't marked"
            if record.step == "placed" and record.dates_coarse:
                return ("This copy's drive rounds files' dates by up to 2 s, so only the original has its shots' exact times: a zip there "
                        "would keep them")
            if not record.counts:
                return "Only a finished, whole and unchanged copy lets its original be marked"
            if record.original:
                return "The original is marked already"
            return self.in_use(record.source)
        if action == "recheck":
            return ("Only a finished copy" if record.step != "placed" else
                    OFFLINE_TOOLTIP if self.service.offline else "")
        return "Resume or discard the unfinished copy first" if record.unfinished else ""

    @staticmethod
    def _together(one: Record, other: Record) -> bool:
        """Whether marking one's original has to do with the other: copies of one folder, or of the same contents."""
        return related(one.source, other.source) or bool(one.content_id) and one.content_id == other.content_id

    def last_to_know(self, record: Record) -> bool:
        """Whether no other line could give this one's marked original its name back."""
        return bool(record.original) and not any(other.id != record.id and other.original == record.original
                                                 for other in self.records.values())

    def resume(self, task: str) -> str:
        return self.refusal(task, "run") or self._submit(self.records[task], "run")

    def discard(self, task: str) -> str:
        return self.refusal(task, "discard") or self._submit(self.records[task], "discard")

    def recheck(self, task: str) -> str:
        return self.refusal(task, "recheck") or self._submit(self.records[task], "recheck")

    def copies_of(self, record: Record) -> list[Record]:
        """The finished copies and zips of the same whole folder, this one first (each checked again before it counts)."""
        found = {os.path.normcase(other.target): other for other in reversed(self.ordered())
                 if other.counts and other.content_id == record.content_id}
        return sorted(found.values(), key=lambda other: other.id != record.id)

    def copies_short(self, record: Record) -> str:
        """Why there aren't enough checked copies for the original to be marked ("" when there are)."""
        have, needed = len(self.copies_of(record)), copies_needed()
        return "" if have >= needed else (f"{needed} checked copies are needed besides the original, and there "
                                          f"{'is' if have == 1 else 'are'} {have}")

    def mark(self, task: str) -> str:
        """Rename a copy's original to say it may be deleted, once the helper has checked everything again."""
        return self.refusal(task, "mark") or self.copies_short(self.records[task]) or self._submit(
            self.records[task], "mark", suffix=str(read_setting(app_settings(), DELETABLE_SUFFIX_SETTING)),
            needed=copies_needed())

    def unmark(self, task: str) -> str:
        return self.refusal(task, "unmark") or self._submit(self.records[task], "unmark")

    def follow(self, task: str) -> str:
        """Point what HeLab cached of a finished copy's original at the copy, if its files are the ones it read
        (``FolderCache.repoint``); also while the original is still there. Why it wasn't started ("" when it was)."""
        if why := self.refusal(task, "cache"):
            return why
        record = self.records[task]
        owner = self.cache.repoint(record.source, record.target, original=True)
        if not owner:
            return "HeLab's disk cache is off, or its work queue is full"
        self.jobs[task] = Job("cache", owner)
        self.changed.emit()
        return ""

    def forget(self, task: str) -> str:
        """Take a finished or discarded copy off the list; the folders aren't touched."""
        if why := self.refusal(task, "forget"):
            return why
        records.forget(self.app_dir, task)
        del self.records[task]
        self.changed.emit()
        return ""

    def cancel(self, task: str) -> bool:
        """Stop a copy: its helper is killed, and what it had finished stays, to be resumed."""
        job = self.jobs.get(task)
        if job is None:
            return False
        self.service.cancel(job.owner or self._owner(task))
        return True

    def task_of(self, owner: str) -> str:
        """The copy an I/O owner works for ("" for none)."""
        prefix = f"{self.owner}:task:"
        return owner[len(prefix):] if owner.startswith(prefix) else ""

    def about(self, owner: str) -> tuple[Progress | None, str, list[str]]:
        """A running copy's progress, file and details for the Activity window."""
        task = self.task_of(owner)
        job, record = self.jobs.get(task), self.records.get(task)
        if job is None or record is None:
            return None, "", []
        notes = [f"To: {record.target}"]
        if job.progress is None:
            return None, "", notes
        progress = job.progress
        if progress["phase"] == "verify":
            notes.append(f"Reading the {'zip' if record.kind == 'pack' else 'copy'} back from its disk")
        return (Progress(int(progress["files"]), int(progress["total_files"]), int(progress["bytes"]),
                         int(progress["total_bytes"])), str(progress["name"]), notes)

    # The helper

    def _owner(self, task: str) -> str:
        return f"{self.owner}:task:{task}"

    def _submit(self, record: Record, action: str, **fields: Any) -> str:
        # A stopped helper's key again, so this one waits for its confirmed exit (``IOService.blocker``); a new key
        # only after one that ended by itself, whose request may still be listed.
        owner = self._owner(record.id)
        if any(request.owner == owner for request in self.service.active):
            self._generations[record.id] = self._generations.get(record.id, 0) + 1
        self.jobs[record.id] = Job(action)
        self.said.pop(record.id, None)
        if not self.service.submit(owner, self._generations.get(record.id, 0), record.source, "archive_copy",
                                   {"action": action, "app_dir": self.app_dir, "record": asdict(record), **fields},
                                   timeout=TIMEOUT):
            self.jobs.pop(record.id, None)
            return "HeLab's work queue is full. Try again in a moment."
        logging.info("%s: %s to %s", doing(record, action), record.source, record.target)
        self.changed.emit()
        return ""

    def _event(self, request: IORequest, event: dict[str, Any]) -> None:
        if not request.owner.startswith(self.owner):
            return
        kind = event["kind"]
        if request.operation == "archive_check":
            token = request.owner.rpartition(":")[2]
            if kind == "transfer_checked":
                self.checked.emit(token, event)
            elif kind == "error":
                self.checked.emit(token, {"problem": str(event["message"])})
            return
        task = self.task_of(request.owner)
        job = self.jobs.get(task)
        if job is None or request.generation != self._generations.get(task, 0):
            return
        job.request = request
        if kind == "transfer_progress":
            job.progress = event
        elif kind == "transfer_state":
            # (Kept by its own id: before an original is marked, its other copies are checked in the same job.)
            self._take(records.parse_fields(event["record"]))
        elif kind in ("done", "error", "cancelled"):
            del self.jobs[task]
            self._ended(task, job, kind, str(event.get("message") or ""))
        elif kind == "started":
            job.started = True
        elif kind not in ("queued", "paused", "resumed"):
            return
        self.changed.emit()

    def _take(self, record: Record) -> None:
        """A record as the helper wrote it."""
        before = self.records.get(record.id)
        self.records[record.id] = record
        if record.step == "placed" and (before is None or before.step != "placed"):
            self.placed.emit(record.target)
        if before is not None and before.original != record.original:
            self.placed.emit(record.original or record.source)

    def _reread(self) -> None:
        """What the records on this computer say, after a helper that may have stopped before it said all it wrote."""
        for record in records.load_all(self.app_dir):
            if record.id in self.records and record.id not in self.jobs and record != self.records[record.id]:
                self._take(record)

    def _exited(self) -> None:
        for task, (request, job) in list(self._stopping.items()):
            if not request.exited.is_set():
                continue
            del self._stopping[task]
            if task in self.records and task not in self.jobs:
                before = self.records[task].original
                self._reread()
                if self.records[task].original != before and job.action == "mark":
                    self.said[task] = STOPPED_PARTWAY
                self.changed.emit()
        if not self._stopping:
            self._exits.stop()

    def _ended(self, task: str, job: Job, kind: str, message: str) -> None:
        record = self.records[task]
        if kind == "cancelled" and not job.started and job.action == "run" and record.updated_at == record.created_at:
            del self.records[task]  # (A new copy cancelled while queued: nothing was written anywhere.)
            return
        if job.action in MARKING:
            if kind != "done" and job.started and job.request is not None and not job.request.exited.is_set():
                self._stopping[task] = job.request, job
                self._exits.start()
            self._reread()
            if kind != "done" and job.action == "mark" and self.records[task].original:
                self.said[task] = f"{STOPPED_PARTWAY} {message}".rstrip()
            elif kind == "error":
                self.said[task] = f"The original wasn't marked. {message}" if job.action == "mark" else message
            if kind == "error":
                events.notify(events.COPY_STOPPED, f"{name_of(record.source)}: {message}", title=f"HeLab: original not {'marked' if job.action == 'mark' else 'given its name back'}",
                              desktop=True, path=record.source)
            return
        if kind == "error" and message and message != record.error:
            # (It died or timed out before it could write why, or a Discard or a check didn't start. What a check found before
            # stays beside why this one couldn't.)
            before = record.error.rpartition(LAST_CHECK)[2] if job.action == "recheck" else ""
            error = f"{message}{LAST_CHECK}{before}" if before else message
            try:
                record = self.records[task] = records.save(self.app_dir, record, error=error)
            except OSError:
                logging.exception("Couldn't save a copy's record")
        if kind == "cancelled":
            return
        if job.action == "run" and record.kind == "move" and record.step == "placed" and kind == "done":
            if not (why := self.follow(task)):
                return  # (Told once its cached data has followed, or hasn't.)
            self._note(task, f"{STAYED}: {why}.")
            record = self.records[task]
        self._tell(record, job.action, "" if kind == "done" else message)

    def _repointed(self, owner: str, event: object) -> None:
        """What became of the cached data of a copy's original: kept in its record."""
        task = next((task for task, job in self.jobs.items() if job.owner and job.owner == owner), "")
        if not task or not isinstance(event, Mapping):
            return
        runs = [run for run in event["runs"] if run["reason"] != "nothing"]
        self._note(task, cache_text(runs, event["settings_left"]), time.time() if runs and all(run["outcome"] == "moved" for run in runs) else 0.0)

    def _note(self, task: str, note: str, at: float = 0.0) -> None:
        record = self.records[task]
        try:
            self.records[task] = records.save(self.app_dir, record, cache_note=note, cache_at=at)
        except OSError:
            logging.exception("Couldn't save a copy's record")
            self.records[task] = replace(record, cache_note=note, cache_at=at)

    def _cache_ended(self, owner: str, _action: str, message: str) -> None:
        task = next((task for task, job in self.jobs.items() if job.owner and job.owner == owner), "")
        if not task:
            return
        del self.jobs[task]
        if message:
            self._note(task, f"{STAYED}: {message}.")
        self._tell(self.records[task], "cache", "")
        self.changed.emit()

    def _tell(self, record: Record, action: str, message: str) -> None:
        """One notification for a copy that ended."""
        name = name_of(record.source)
        if record.error or message:
            events.notify(events.COPY_STOPPED, f"{name}: {record.error or message}",
                          title=f"HeLab: {'packing' if record.kind == 'pack' else 'copy'} stopped",
                          desktop=True, path=record.source)
        elif action != "recheck" and record.kind == "move":
            events.notify(events.COPY_DONE, f"{name} is copied to {os.path.dirname(record.target)}: "
                          f"{record.files:,} files ({byte_size(record.bytes, 'disk')}), each read back and checked. "
                          f"{record.cache_note} The original is still there: Window › Copies › Mark original….".replace("  ", " "),
                          title="HeLab: folder moved, original kept", desktop=True, path=record.target)
        elif action == "run" and record.kind == "pack":
            events.notify(events.COPY_DONE, f"{name} is packed into {record.target}: {record.files:,} files, "
                          f"{byte_size(record.bytes, 'disk')} in {byte_size(record.packed_bytes, 'disk')}, each read back "
                          "and checked. The folder is untouched.", title="HeLab: folder packed", desktop=True,
                          path=record.target)
        elif action == "run":
            events.notify(events.COPY_DONE, f"{name} is copied to {os.path.dirname(record.target)}: "
                          f"{record.files:,} files ({byte_size(record.bytes, 'disk')}), each read back and checked.",
                          title="HeLab: folder copied", desktop=True, path=record.target)


def folder_copies(cache: FolderCache) -> FolderCopies:
    """The app's copies, made when first asked for."""
    found = cache.folder_copies
    if not isinstance(found, FolderCopies):
        found = cache.folder_copies = FolderCopies(cache)
    return found


def copying(cache: FolderCache, path: str) -> str:
    """``FolderCopies.copying`` where the app has its copies; "" before."""
    found = cache.folder_copies
    return found.copying(path) if isinstance(found, FolderCopies) else ""


__all__ = ["FolderCopies", "Job", "copies_needed", "copying", "doing", "folder_copies", "name_of", "related"]

"""The disk cache's questions to the user, one at a time: a save that doesn't fit (Make room),
an update to a cached folder over 80% of the budget (Save update), an analysis result that doesn't
fit (Make room or Discard, result caching R2), the 80% warning that pauses automatic loads of
new folders, and (caching v2, store-v4) the one-time question about an older HeLab's store-v3: Keep
using it, Ignore it or Clear it… (Q19.4, Q22.3). See roadmaps/cache-storage-and-settings.md."""
from __future__ import annotations

from datetime import datetime
import json
import logging
import os
from typing import Any, Callable

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QAbstractButton, QApplication, QMessageBox, QWidget

from helab.utils import file_manager, folder_cache
from helab.utils.accessible import identify_buttons
from helab.utils.folder_cache import FolderCache
from helab.utils.number_format import byte_size
from helab.utils.settings_defaults import KEPT_CACHES_TOLD_SETTING, read_setting
from helab.utils.settings_store import app_settings
from helab.views.LastCopiesDialog import run_text, runs_text


def _name(path: str) -> str:
    return os.path.basename(path.rstrip(os.sep)) or path


def room_text(room: dict[str, Any] | None, verb: str = "Make room") -> str:
    """What Make room (or lowering the budget: ``verb``) removes, from the helper's room plan, in its order (Q45.6):
    other folders' cached data, then (store-v4) TXY data rebuilt here from raw pulses, TXY data whose files are
    still in their folders, raw pulses whose raw files are, and last the only copies, each of those folders
    named."""
    if not room:
        return f"{verb} removes the least recently used cached data of other folders until this fits."
    count = len(room.get("paths") or ())
    raw, only = list(room.get("raw_paths") or ()), list(room.get("only_copy_paths") or ())
    rebuilt, seen = list(room.get("txy_layers") or ()), list(room.get("txy_seen") or ())
    txy_only, data_only = list(room.get("txy_only") or ()), list(room.get("data_only") or ())
    if not count and not raw and not only and not rebuilt and not seen and not txy_only and not data_only:
        return f"There is room now: {verb} saves it without removing anything."
    parts: list[str] = []
    if count:
        since = room.get("newest_last_used")
        when = ""
        if isinstance(since, (int, float)):
            day = datetime.fromtimestamp(since)
            when = f" not used since {day.day} {day:%b}"
        parts.append(f"{verb} removes cached data for {count} folder{'' if count == 1 else 's'} "
                     f"({byte_size(int(room.get('bytes', 0)), 'disk')}){when}, least recently used first.")

    def lead() -> str:
        return "Then it" if parts else verb

    if rebuilt:
        parts.append(f"{lead()} removes the cached TXY data of {_folders(rebuilt)} that HeLab makes again from their "
                     "cached raw pulses.")
    if seen:
        parts.append(f"{lead()} removes the cached TXY data of {_folders(seen)} (read again from their TXY files "
                     "when needed).")
    if raw:
        parts.append(f"{lead()} removes HeLab's cached raw pulses of "
                     f"{len(raw)} folder{'' if len(raw) == 1 else 's'} (read again from their raw files when needed).")
    if txy_only:
        names = _names([pair[0] for pair in txy_only])
        parts.append(f"It also removes cached TXY data that may be the only copy: HeLab didn't find its TXY files for {names}.")
    if only:
        names = _names(only)
        parts.append(f"It also removes HeLab's cached raw pulses that may be the only copy: it didn't find their raw files for "
                     f"{names}.")
    if data_only:
        parts.append(f"It also removes cached data that may be the only copy: HeLab didn't find its TXY files for "
                     f"{_names(data_only)}.")
    if rebuilt or seen or txy_only:
        parts[-1] += f" ({byte_size(int(room.get('txy_bytes', 0)), 'disk')} of TXY data in all.)"
    if raw or only:
        parts[-1] += (f" ({byte_size(int(room.get('raw_bytes', 0)), 'disk')} of raw pulses in all.) Your d files "
                      "aren't touched.")
    return " ".join(parts)


def _folders(pairs: list[Any]) -> str:
    count = len({str(pair[0]) for pair in pairs})
    return f"{count} folder{'' if count == 1 else 's'}"


def _names(paths: list[Any]) -> str:
    unique = list(dict.fromkeys(str(path) for path in paths))
    return ", ".join(_name(path) for path in unique[:5]) + (" …" if len(unique) > 5 else "")


def room_items(room: dict[str, Any]) -> list[str]:
    """What the user was told Make room (or lowering the budget) removes, as ``adopt``'s ``room_paths`` and
    ``trim``'s ``plan`` name it (``cache_store.room_items``: the store compares exactly these)."""
    from helab.utils.cache_store import room_items as items

    def pairs(name: str) -> list[tuple[str, str]]:
        return [(str(pair[0]), str(pair[1])) for pair in room.get(name) or ()]
    return list(items([str(path) for path in room.get("paths") or ()],
                      [str(path) for path in room.get("raw_paths") or ()],
                      [str(path) for path in room.get("only_copy_paths") or ()],
                      pairs("txy_layers"), pairs("txy_seen"), pairs("txy_only"),
                      [str(path) for path in room.get("data_only") or ()]))


def room_runs(room: Any) -> list[dict[str, Any]]:
    """The runs a plan would take the last copy of, as the helper that looked for their files found them."""
    return list(room.get("runs") or ()) if isinstance(room, dict) else []


def legacy_text(legacy: dict[str, Any] | None) -> str:
    """store-v3 beside store-v4, for a question or a row: its size and whether it counts; and what a Clear
    cut short left (C3-4)."""
    if not legacy:
        return ""
    left = int(legacy.get("leftover_bytes") or 0)
    rest = f"{byte_size(left, 'disk')} left by a Clear cut short" if legacy.get("leftover") else ""
    if not legacy.get("present"):
        return rest
    size = byte_size(int(legacy.get("bytes") or 0), "disk")
    choice = legacy.get("choice")
    state = {"keep": "kept, counted in the budget", "ignore": "ignored"}.get(str(choice), "not answered yet: kept")
    return " · ".join(filter(None, (f"{size} · {state}", rest)))


def legacy_clear_text(legacy: dict[str, Any]) -> str:
    """What Clear old stores… asks before removing store-v3 and what an earlier Clear left (C3-4)."""
    size = byte_size(int(legacy.get("bytes") or 0) + int(legacy.get("leftover_bytes") or 0), "disk")
    if not legacy.get("present"):
        return (f"Remove what is left of an older HeLab's disk cache, whose earlier removal was cut short ({size})? "
                "This can't be undone.")
    return (f"Remove the disk cache of an older HeLab (store-v3, {size})? This HeLab no longer reads it; an older "
            "HeLab started later would begin an empty one. This can't be undone.")


def legacy_clearable(legacy: dict[str, Any] | None) -> bool:
    """Whether Clear old stores… has anything to remove: store-v3, or what a Clear cut short left."""
    return bool(legacy and (legacy.get("present") or legacy.get("leftover")))


def ask_clear_old_stores(parent: QWidget, cache: FolderCache, confirm: Callable[[str, str, str], bool] | None = None,
                         others: Callable[[], list[int]] | None = None) -> str:
    """Clear old stores… (Q28.5): store-v3 (any older store, as they come), after the user saw its size, and only
    while no other HeLab runs (as a cache move). The job's owner, or "" when nothing was asked of the store."""
    from helab.utils.cache_locks import other_instances
    from helab.utils.constants import app_folder
    legacy = cache.legacy or {}
    if not legacy_clearable(legacy):
        return ""
    running = (others or (lambda: other_instances(app_folder())))()
    if running:
        QMessageBox.information(parent, "Clear old stores",
                                "A HeLab converter (helab convert) or an analysis without a window is running. "
                                "Stop it before clearing old stores.")
        return ""
    if cache.clear_refused:
        QMessageBox.information(parent, "Clear old stores", cache.clear_refused)
        return ""
    text = legacy_clear_text(legacy)
    asked = (confirm("Clear old stores", text, "Remove") if confirm is not None
             else _confirm(parent, "Clear old stores", text))
    if not asked:
        return ""
    return cache.cache_admin("clear_legacy") or ""


def _confirm(parent: QWidget, title: str, text: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Cancel, parent)
    remove = box.addButton("Remove", QMessageBox.ButtonRole.DestructiveRole)
    identify_buttons(box, "disk_cache_clear_old")
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is remove


def result_room_text(room: dict[str, Any] | None) -> str:
    """What Make room removes for an analysis result: other saved results only, never cached data."""
    if not room:
        return ("Make room removes the least recently shown saved analysis results until this fits. "
                "Cached data isn't touched.")
    count = len(room.get("result_ids") or ())
    if not count:
        return "There is room now: Make room saves it without removing anything."
    since = room.get("newest_last_used")
    when = ""
    if isinstance(since, (int, float)):
        day = datetime.fromtimestamp(since)
        when = f" not shown since {day.day} {day:%b}"
    return (f"Make room removes {count} saved analysis result{'' if count == 1 else 's'} "
            f"({byte_size(int(room.get('bytes', 0)), 'disk')}){when}, least recently shown first. "
            "Cached data isn't touched.")


def kept_text(inventory: dict[str, Any]) -> str:
    """What HeLab keeps because its records were lost, for Settings › Cache's row: stores set aside (``store_aside``),
    and files in the store in use that no row names. "" for none."""
    kept, lost = inventory.get("kept_stores") or [], inventory.get("lost_rows") or {}
    parts = []
    if kept:
        size = byte_size(sum(int(store["bytes"]) for store in kept), "disk")
        parts.append(f"{size} · {', '.join(str(store['name']) for store in kept)}")
    if count := int(lost.get("count") or 0):
        parts.append(f"{count:,} file{'' if count == 1 else 's'} without a record "
                     f"({byte_size(int(lost['bytes']), 'disk')})")
    return " · ".join(parts)


# The store-v3 question's place in ``CacheDialogs._asking`` (no pending save of that id exists).
LEGACY_QUESTION = "store-v3"
KEPT_NOTICE = "kept"  # (The same for the notice of stores set aside.)


class CacheDialogs(QObject):
    """Asks the disk cache's questions over ``parent``, never more than one at a time.

    Pending saves come first (each answer applies to exactly the ``pending_id`` it shows),
    then the 80% warning. A question whose pending save is gone (answered elsewhere,
    superseded or expired) is closed without an answer.
    """
    RETRY_MS = 1000

    def __init__(self, cache: FolderCache, parent: QWidget, open_purge_settings: Callable[[], None],
                 notify: Callable[[str], None] = logging.warning) -> None:
        super().__init__(parent)
        self.cache = cache
        self.parent_widget = parent
        self.open_purge_settings = open_purge_settings
        self.notify = notify
        self.dialog: QMessageBox | None = None
        # The pending save the open dialog asks about, and the question it asks ("" for the 80% warning).
        self._asking: tuple[str, str] = ("", "")
        # Pending saves already answered, by the question answered: a different question (e.g. Save
        # update turning into Make room) is asked again.
        self._answered: dict[str, str] = {}
        # The jobs carrying answers (owner → pending_id, action), and why a Make room or
        # Save update failed (pending_id → message), shown when it is asked again.
        self._answers: dict[str, tuple[str, str]] = {}
        self._failed: dict[str, str] = {}
        self._warn_full = False
        # The store-v3 question (store-v4): asked once a session until answered; closing it answers nothing.
        self._legacy_asked = False
        self._detached = False
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self.next)
        cache.pendingSavesChanged.connect(self.next)
        cache.diskNearlyFull.connect(self._nearly_full)
        cache.autoLoadPauseChanged.connect(self._pause_changed)
        cache.cacheAdminDone.connect(self._answer_done)
        cache.legacyChanged.connect(self.next)
        cache.keptStoresChanged.connect(self.next)
        cache.offlineChanged.connect(self.next)  # (Make room looks in the folders: not while working offline.)

    def detach(self) -> None:
        self._detached = True
        self._retry.stop()
        self.cache.pendingSavesChanged.disconnect(self.next)
        self.cache.diskNearlyFull.disconnect(self._nearly_full)
        self.cache.autoLoadPauseChanged.disconnect(self._pause_changed)
        self.cache.cacheAdminDone.disconnect(self._answer_done)
        self.cache.legacyChanged.disconnect(self.next)
        self.cache.keptStoresChanged.disconnect(self.next)
        self.cache.offlineChanged.disconnect(self.next)
        self._close()

    def question(self, entry: dict[str, Any]) -> str:
        """Which question a pending save needs now, and what it says: a new room plan (every item it
        names, and the runs whose files weren't found), a new budget, or Work Offline turned on or off
        makes it a different question (asked again; an open one is replaced)."""
        room = entry.get("room")
        impossible = entry.get("reason") == "over_budget" and isinstance(room, dict) and not room.get("possible", True)
        kind = "too_large" if impossible else str(entry.get("reason", ""))
        if kind == "needs_approval":
            return kind
        named = sorted(room.get("result_ids") or room_items(room)) if isinstance(room, dict) else None
        return json.dumps([kind, named, sorted(str(run.get("token")) for run in room_runs(room)),
                           bool(self.cache.clear_refused) and not entry.get("result"),
                           folder_cache.store_options().get("budget")])

    @staticmethod
    def kind(question: str) -> str:
        return question if question == "needs_approval" else str(json.loads(question)[0])

    def _nearly_full(self) -> None:
        # Asked after the event that crossed 80%: a save it held is asked about first.
        self._warn_full = True
        QTimer.singleShot(0, self.next)

    def _pause_changed(self, paused: bool) -> None:
        if not paused:
            # Below 80% again (or ignored): the warning no longer applies.
            self._warn_full = False
            if self.dialog is not None and self._asking == ("", "full"):
                self._close()
                self.next()

    def _close(self) -> None:
        dialog, self.dialog, self._asking = self.dialog, None, ("", "")
        if dialog is not None:
            # Unanswered: no ``finished`` handler runs. (close() would be refused by a
            # question without an escape button.)
            dialog.blockSignals(True)
            dialog.done(0)
            dialog.deleteLater()

    def _pending(self) -> list[dict[str, Any]]:
        return sorted([*self.cache.pending_saves.values(), *self.cache.pending_results.values()],
                      key=lambda entry: float(entry.get("created_at") or 0))

    def next(self, _changed: object = None) -> None:
        """Ask the next question, if none is open."""
        if self._detached:
            return
        pending = {entry["pending_id"]: entry for entry in self._pending() if entry.get("pending_id")}
        for answered in set(self._answered) - set(pending):
            del self._answered[answered]
        for failed in set(self._failed) - set(pending):
            del self._failed[failed]
        if self.dialog is not None:
            pending_id, question = self._asking
            if (not pending_id or pending_id in pending and self.question(pending[pending_id]) == question
                    or pending_id in (LEGACY_QUESTION, KEPT_NOTICE)):
                return
            self._close()  # Its save was answered elsewhere, superseded, expired or changed.
        modal = QApplication.activeModalWidget()
        if modal is not None:
            self._retry.start(self.RETRY_MS)  # e.g. Settings is open: ask when it closes.
            return
        entry = next((entry for entry in pending.values()
                      if self._answered.get(entry["pending_id"]) != self.question(entry)), None)
        if entry is not None:
            self._ask_pending(entry)
        elif kept := self._kept_untold():
            self._tell_kept(kept)
        elif self._legacy_due():
            self._ask_legacy()
        elif self._warn_full and self.cache.auto_load_paused:
            self._ask_nearly_full()
        else:
            self._warn_full = False

    def _open(self, box: QMessageBox, asking: tuple[str, str], answer: Callable[[QAbstractButton | None], None]) -> None:
        identify_buttons(box, "disk_cache_question")
        self.dialog, self._asking = box, asking

        def finished() -> None:
            clicked = box.clickedButton()
            if self.dialog is box:
                self.dialog, self._asking = None, ("", "")
            box.deleteLater()
            answer(clicked)
            QTimer.singleShot(0, self.next)
        box.finished.connect(finished)
        box.open()

    def _ask_pending(self, entry: dict[str, Any]) -> None:
        pending_id, path = entry["pending_id"], entry.get("path", "")
        question = self.question(entry)
        kind = self.kind(question)
        # The budget in effect now (Settings may have changed it since the save was held).
        budget = int(folder_cache.store_options().get("budget") or entry.get("budget") or 0)
        # The newest measurement: a save restored from the store (after a restart) has none of its own.
        usage = int(self.cache.disk_usage if self.cache.disk_usage is not None else entry.get("usage") or 0)
        box = QMessageBox(self.parent_widget)
        box.setIcon(QMessageBox.Icon.Question)
        old_stores: QAbstractButton | None = None
        runs: list[dict[str, Any]] = []
        if entry.get("result"):
            # An analysis result (R2): only other saved results make room for it.
            label = str(entry.get("label") or "a plot")
            box.setWindowTitle("Disk cache full")
            box.setText(f"Not enough room in the disk cache to save {label}'s result for {_name(path)} "
                        f"({byte_size(int(entry.get('bytes', 0)), 'disk')}, {byte_size(usage, 'disk')} of {byte_size(budget, 'disk')} used).")
            if kind == "too_large":
                box.setInformativeText("Removing every other saved analysis result isn't enough. Free space in "
                                       "Settings → Cache (Clear cached data, Remove old entries) or raise the budget. "
                                       "The plot stays as it is.")
                confirm = None
            else:
                box.setInformativeText(result_room_text(entry.get("room")) + "\nThe plot stays as it is either way.")
                confirm = box.addButton("Make room", QMessageBox.ButtonRole.AcceptRole)
            decline = box.addButton("Discard", QMessageBox.ButtonRole.RejectRole)
        elif kind == "needs_approval":
            growth = max(0, int(entry.get("bytes", 0)) - int(entry.get("replaces", 0)))
            box.setWindowTitle("Save the cache update?")
            box.setText(f"{_name(path)} changed: save the update to the disk cache "
                        f"(+{byte_size(growth, 'disk')}, {byte_size(usage + growth, 'disk')} of {byte_size(budget, 'disk')})?")
            box.setInformativeText("The disk cache is 80% full. Either way, the updated data stays in RAM.")
            confirm = box.addButton("Save update", QMessageBox.ButtonRole.AcceptRole)
            decline = box.addButton("Don't cache this update now", QMessageBox.ButtonRole.RejectRole)
        else:
            box.setWindowTitle("Disk cache full")
            box.setText(f"Not enough room in the disk cache for {_name(path)} "
                        f"({byte_size(int(entry.get('bytes', 0)), 'disk')}, {byte_size(usage, 'disk')} of {byte_size(budget, 'disk')} used).")
            if kind == "too_large":
                box.setInformativeText(f"{_name(path)} alone is larger than the disk cache budget. Raise the budget "
                                       "in Settings → Cache to cache it. The loaded data stays in RAM.")
                confirm = None
            elif self.cache.clear_refused:
                box.setInformativeText("Make room removes other folders' cached data, after looking for their files. "
                                       "Work Offline is on, so HeLab can't: turn it off to make room. The loaded data "
                                       "stays in RAM.")
                confirm = None
            else:
                stays = "\nThe loaded data stays in RAM either way."
                if runs := room_runs(entry.get("room")):
                    box.setIcon(QMessageBox.Icon.Warning)
                    box.setInformativeText(f"{room_text(entry.get('room'))}\n\n{runs_text(runs)}\n{stays}")
                    box.setDetailedText("\n".join(map(run_text, runs)))
                confirm = box.addButton("Delete these and make room" if runs else "Make room",
                                        QMessageBox.ButtonRole.AcceptRole)
                if not runs:
                    box.setInformativeText(room_text(entry.get("room")) + stays)
            if (self.cache.legacy or {}).get("counted"):
                # An older HeLab's store-v3 counts in the budget (D9, Q28.5): clearing it may make room instead.
                old_stores = box.addButton("Clear old stores…", QMessageBox.ButtonRole.ActionRole)
            decline = box.addButton("Don't cache this folder now", QMessageBox.ButtonRole.RejectRole)
        if pending_id in self._failed and confirm is not None:
            box.setInformativeText(f"{confirm.text()} failed: {self._failed[pending_id]}\n\n"
                                   + box.informativeText())
        box.setToolTip(path)
        box.setEscapeButton(decline)
        if runs:
            box.setDefaultButton(decline)  # (Return never deletes what may be the only copy.)

        def answer(clicked: QAbstractButton | None) -> None:
            # Closing the question any other way is "not now": nothing is removed.
            result = bool(entry.get("result"))
            if old_stores is not None and clicked is old_stores:
                ask_clear_old_stores(self.parent_widget, self.cache)  # (Then this save is asked again.)
                return
            if confirm is not None and clicked is confirm:
                room = entry.get("room")
                listed: list[str] | None = None
                if isinstance(room, dict):
                    listed = [str(item) for item in room.get("result_ids") or ()] if result else room_items(room)
                self._answer(pending_id, question, "adopt_result" if result else "adopt",
                             make_room=kind == "over_budget", room_paths=listed,
                             shown=[str(run.get("token")) for run in runs])
            else:
                self._answer(pending_id, question, "discard_result" if result else "discard")
        self._open(box, (pending_id, question), answer)

    def _answer(self, pending_id: str, question: str, action: str, *, make_room: bool = False,
                room_paths: list[str] | None = None, shown: list[str] | None = None) -> None:
        params: dict[str, Any] = {"pending_id": pending_id}
        if action in ("adopt", "adopt_result"):
            params["make_room"] = make_room
            if make_room and room_paths is not None:
                # Removes exactly what the question said, or nothing (then asked again).
                params["room_ids" if action == "adopt_result" else "room_paths"] = room_paths
            if make_room and shown:
                params["shown"] = shown
        self._answered[pending_id] = question
        self._failed.pop(pending_id, None)
        owner = self.cache.cache_admin(action, **params)
        if owner:
            self._answers[owner] = (pending_id, action)
        else:
            logging.warning("Disk cache %s %s: not queued; asking again", action, pending_id)
            del self._answered[pending_id]
            self._retry.start(5 * self.RETRY_MS)

    def _answer_done(self, owner: str, action: str, message: str) -> None:
        """An answer's job ended; if it failed, nothing changed in the store."""
        pending_id, action = self._answers.pop(owner, ("", action))
        if not pending_id or not message:
            return
        if action in ("adopt", "adopt_result"):
            # Nothing was saved: ask again, saying why, so the user can retry.
            self._answered.pop(pending_id, None)
            self._failed[pending_id] = message
            self.next()
        else:
            # Still "not now"; the save waits in the store until it expires.
            self.notify(f"Disk cache: couldn't drop a waiting save — {message}")

    def _kept_untold(self) -> list[dict[str, Any]]:
        if not self.cache.kept_stores:
            return []
        told = str(read_setting(app_settings(), KEPT_CACHES_TOLD_SETTING, typed=True)).split(",")
        return [store for store in self.cache.kept_stores if store["name"] not in told]

    def _tell_kept(self, kept: list[dict[str, Any]]) -> None:
        """HeLab found the cache's records missing, empty or damaged, kept that cache whole and began a new one."""
        box = QMessageBox(self.parent_widget)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("The disk cache was started afresh")
        where = "\n".join(f"{store['path']} ({byte_size(int(store['bytes']), 'disk')})" for store in kept)
        box.setText("The records of HeLab's disk cache were missing or damaged, so HeLab kept that cache as it was and "
                    "started a new one.")
        box.setInformativeText(f"The old one is in:\n{where}\n\nNothing in it was deleted, and your data folders weren't "
                               "touched. HeLab can't read it any more, and never removes it. Keep it if it may hold the only "
                               "copy of a run's raw pulses; otherwise you can delete the folder. Folders are cached again "
                               "as you load them. Presets and folder settings kept in the old cache start afresh too.")
        show = box.addButton("Show the folder", QMessageBox.ButtonRole.ActionRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Ok))

        def answer(clicked: QAbstractButton | None) -> None:
            settings = app_settings()
            told = str(read_setting(settings, KEPT_CACHES_TOLD_SETTING, typed=True)).split(",")
            settings.setValue(KEPT_CACHES_TOLD_SETTING, ",".join(sorted({*filter(None, told), *(
                str(store["name"]) for store in kept)})))
            if clicked is show:
                file_manager.show(os.path.dirname(str(kept[-1]["path"])))
        self._open(box, (KEPT_NOTICE, KEPT_NOTICE), answer)

    def _legacy_due(self) -> bool:
        """The store-v3 question, once, while Keep still reads store-v3 (through v0.0.8, V~3); from v0.0.9 it is
        never asked: only Settings › Cache's Older cache Clear… (or Make room's Clear old stores…) remains.
        Asked only when an older HeLab's store-v3 is in the cache folder (``present``)."""
        from helab.utils.cache_store import legacy_read_through
        legacy = self.cache.legacy or {}
        return (bool(legacy.get("present")) and legacy.get("choice") is None and not self._legacy_asked
                and legacy_read_through())

    def _ask_legacy(self) -> None:
        """Caching v2 (Q19.4): an older HeLab's store-v3 is in the cache folder. Keep using it (read for what
        the new cache lacks, counted in the budget; what HeLab does until answered, Q22.3), Ignore it (left
        on disk, unused) or Clear it… (asked again with its size). Closing it answers nothing."""
        self._legacy_asked = True
        legacy = self.cache.legacy or {}
        box = QMessageBox(self.parent_widget)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("An older disk cache")
        box.setText(f"The cache folder also holds an older HeLab's disk cache (store-v3, "
                    f"{byte_size(int(legacy.get('bytes') or 0), 'disk')}).")
        box.setInformativeText("Keep using it: HeLab reads its records and saved analysis where the new cache "
                               "has none, and it counts toward the disk budget. Ignore it: it stays on disk, unused. "
                               "Clear it: it is removed, after asking. Settings → Cache can change this later.")
        keep = box.addButton("Keep using it", QMessageBox.ButtonRole.AcceptRole)
        ignore = box.addButton("Ignore it", QMessageBox.ButtonRole.RejectRole)
        clear = box.addButton("Clear it…", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(keep)

        def answer(clicked: QAbstractButton | None) -> None:
            if clicked is keep:
                self.cache.cache_admin("legacy_choice", choice="keep")
            elif clicked is ignore:
                self.cache.cache_admin("legacy_choice", choice="ignore")
            elif clicked is clear:
                ask_clear_old_stores(self.parent_widget, self.cache)
        self._open(box, (LEGACY_QUESTION, "store-v3"), answer)

    def _ask_nearly_full(self) -> None:
        self._warn_full = False
        budget = int(folder_cache.store_options().get("budget") or 0)
        usage = int(self.cache.disk_usage or 0)
        box = QMessageBox(self.parent_widget)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Disk cache nearly full")
        share = usage / budget if budget else 1.0
        box.setText(f"Disk cache is {int(share * 100)}% full ({byte_size(usage, 'disk')} of {byte_size(budget, 'disk')}). "
                    "Automatic loading of new folders is paused until you free space.")
        box.setInformativeText("Folders with cached data still open from the cache. Loading a folder yourself "
                               "(right-click › Load data) still works.")
        # No escape button: the pause stays unless the user chooses Ignore.
        purge = box.addButton("Open purge settings", QMessageBox.ButtonRole.AcceptRole)
        ignore = box.addButton("Ignore this time", QMessageBox.ButtonRole.ActionRole)

        def answer(clicked: QAbstractButton | None) -> None:
            if clicked is purge:
                QTimer.singleShot(0, self.open_purge_settings)
            elif clicked is ignore:
                self.cache.ignore_disk_nearly_full()
        self._open(box, ("", "full"), answer)

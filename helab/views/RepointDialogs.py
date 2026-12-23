"""Pointing a moved run's cached data at its new folder: asks for the folder, has it compared (``FolderCache.repoint``) and
says what became of it. Used by the list of runs whose files HeLab can't find (``LastCopiesDialog``) and by a folder's
right-click menu. HeLab moves a run's cached data only when every file it was read from is in the new folder
(``io_ops.repoint``); this only tells the outcome, and asks once more when the run is still in its old folder too."""
from __future__ import annotations

import os
import weakref
from typing import Any, Mapping, Sequence

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QMessageBox, QWidget

from helab.utils import gui_delivery
from helab.utils.folder_cache import FolderCache
from helab.views.folder_dialog import choose_folder

ACTION = "Point its cached data to a new folder…"
TOOLTIP = ("For a run folder you moved or archived: HeLab compares the files in the folder you pick with the ones it cached, "
           "and moves the cached data there if they all match")
WHY = {"missing": "isn't there", "size": "has another size", "contents": "has other contents",
       "unknown": "has another time, and HeLab can't tell whether it is the same file"}
# The files and runs a message names in its own text (its details hold the rest).
NAMED = 5


def _count(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def _name(path: str) -> str:
    return os.path.basename(path.rstrip("/\\")) or path


def refusal_text(run: Mapping[str, Any]) -> str:
    """Why one run's cached data didn't move."""
    if run["reason"] != "differs":
        return str(run["detail"])
    files = [f"{file['name']} {WHY[file['why']]}" for file in run["files"][:NAMED]]
    more = int(run["differ"]) - len(files)
    total = int(run["differ"]) + int(run["matched"])
    return (f"{int(run['differ']):,} of {_count(total, 'file')} {'does' if run['differ'] == 1 else 'do'}n't match: "
            f"{', '.join(files)}{f' and {more:,} more' if more else ''}")


def details_text(runs: Sequence[Mapping[str, Any]]) -> str:
    """Every run that didn't move, with each file that differs."""
    lines = []
    for run in runs:
        lines.append(f"{run['path']} → {run['new']}\n  {run['detail'] or refusal_text(run)}")
        lines += [f"    {file['name']} {WHY[file['why']]}" for file in run["files"]]
        if int(run["differ"]) > len(run["files"]):
            lines.append(f"    … and {int(run['differ']) - len(run['files']):,} more")
    return "\n".join(lines)


def constants_text(runs: Sequence[Mapping[str, Any]]) -> str:
    """The folders whose constants the moved runs had from above, and don't any more ("": none)."""
    above = list(dict.fromkeys(str(path) for run in runs for path in run["constants_above"]))
    if not above:
        return ""
    return (f"Folder constants set on {', '.join(above[:NAMED])}{' and others' if len(above) > NAMED else ''} no longer "
            "apply to what moved. If its analyses need them, set them on the new folder.")


def left_text(left: Sequence[Sequence[str]]) -> str:
    """The new folders that keep flags, constants or choices of their own, as the old ones' differ ("": none)."""
    folders: dict[str, list[str]] = {}
    for path, what in left:
        folders.setdefault(path, []).append(what)
    lines = [f"{_name(path)} keeps its own {' and '.join(whats)}: the old folder's differ, and stay with the old folder."
             for path, whats in list(folders.items())[:NAMED]]
    return "\n".join([*lines, *([f"… and {len(folders) - NAMED:,} more folders"] if len(folders) > NAMED else [])])


def outcome_text(runs: Sequence[Mapping[str, Any]], left: Sequence[Sequence[str]] = ()) -> tuple[str, str]:
    """What became of the runs: a headline, and why the others didn't move; and the settings that stayed (``left``)."""
    moved = [run for run in runs if run["outcome"] == "moved"]
    refused = [run for run in runs if run["outcome"] != "moved"]
    if not refused:
        files = sum(int(run["matched"]) for run in moved)
        return (f"The cached data of {_count(len(moved), 'run')} moved to its new folder" if len(moved) == 1 else
                f"The cached data of {_count(len(moved), 'run')} moved to their new folders",
                "\n\n".join(filter(None, [f"All {_count(files, 'file')} matched.", constants_text(moved), left_text(left)])))
    lines = [f"• {_name(str(run['path']))}: {refusal_text(run)}" for run in refused[:NAMED]]
    if len(refused) > NAMED:
        lines.append(f"… and {len(refused) - NAMED:,} more (Show Details)")
    head = (f"The cached data of {_count(len(moved), 'run')} moved, and of {len(refused):,} it didn't" if moved else
            "Nothing was moved")
    return head, "\n".join([*lines, "", "HeLab still has what it cached of "
                            f"{'it' if len(refused) == 1 else 'them'}, under the old folder.",
                            *(line for note in (constants_text(moved), left_text(left)) if note for line in ("", note))])


class Repointing(QObject):
    """One repoint at a time for one window: ``start`` asks for the folder and sends it; ``changed`` says it began or ended,
    ``moved`` which runs did (their ``repointed`` entries)."""
    changed = pyqtSignal()
    moved = pyqtSignal(list)

    def __init__(self, cache: FolderCache, parent: QWidget) -> None:
        super().__init__(parent)
        self.cache = cache
        self._window = weakref.ref(parent)  # (The window owns this; no cycle.)
        self.box: QMessageBox | None = None
        self._owner = ""
        self._asked: tuple[str, str] = "", ""
        self._runs: list[Mapping[str, Any]] = []
        self._left: list[Sequence[str]] = []
        cache.repointed.connect(self._repointed)
        cache.cacheAdminDone.connect(self._done)

    @property
    def busy(self) -> bool:
        return bool(self._owner)

    def refused(self) -> str:
        """Why it can't start now; "": it can."""
        return "Not while working offline: HeLab couldn't compare the files" if self.cache.offline else (
            "HeLab is still comparing the files of another run" if self.busy else "")

    def start(self, old: str, title: str, only: Sequence[str] | None = None) -> None:
        """Ask where the folder ``old`` (its path, or key in the store) is now, then point its cached data there."""
        if self.refused():
            return
        if new := choose_folder(self._window(), title):
            self._send(old, new, only, original=False)

    def _send(self, old: str, new: str, only: Sequence[str] | None, *, original: bool) -> None:
        self._asked, self._runs, self._left = (old, new), [], []
        self._owner = self.cache.repoint(old, new, only, original=original)
        if not self._owner:
            self._say("Nothing was moved", self.refused() or "HeLab's queue is full. Try again in a moment.")
        self.changed.emit()

    def _repointed(self, owner: str, event: object) -> None:
        if owner == self._owner and isinstance(event, Mapping):
            self._runs, self._left = list(event["runs"]), list(event["settings_left"])

    def _done(self, owner: str, action: str, message: str) -> None:
        if owner and owner == self._owner:
            # (Its boxes: not inside the helper's delivery.)
            gui_delivery.outside(lambda: self._finish(message))

    def _finish(self, message: str) -> None:
        if sip.isdeleted(self):
            return
        self._owner = ""
        runs, self._runs = self._runs, []
        if moved := [run for run in runs if run["outcome"] == "moved"]:
            self.moved.emit(moved)
        self.changed.emit()
        if message:
            self._say("Nothing was moved", f"{message[:1].upper()}{message[1:]}")
            return
        still = [run for run in runs if run["reason"] == "original_there"]
        if still and len(still) == len(runs) - len(moved):
            self._ask_original(still, len(moved))
        else:
            head, text = outcome_text(runs, self._left)
            refused = [run for run in runs if run["outcome"] != "moved"]
            self._say(head, text, details_text(refused), failed=bool(refused))

    def _ask_original(self, runs: Sequence[Mapping[str, Any]], moved: int) -> None:
        old, new = self._asked
        one = _name(str(runs[0]["path"])) if len(runs) == 1 else _count(len(runs), "run")
        box = self._box(f"{'The other runs moved. ' if moved else ''}The files of {one} match, but are still in the old "
                        "folder too", "If the cached data moves, HeLab reads the old folder's files again the next time you "
                        "load it there.", details_text(runs))
        move = box.addButton("Move it anyway", QMessageBox.ButtonRole.AcceptRole)
        leave = box.addButton("Leave it", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(leave)
        box.setEscapeButton(leave)
        keys = [str(run["key"]) for run in runs]

        def answered(_result: int) -> None:
            if box.clickedButton() is move:
                self._send(old, new, keys, original=True)
        box.finished.connect(answered)
        box.open()

    def _say(self, head: str, text: str, details: str = "", *, failed: bool = True) -> None:
        box = self._box(head, text, details)
        box.setIcon(QMessageBox.Icon.Warning if failed else QMessageBox.Icon.Information)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.open()

    def _box(self, head: str, text: str, details: str) -> QMessageBox:
        box = QMessageBox(self._window())
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setWindowTitle("Point cached data to a new folder")
        box.setText(head)
        box.setInformativeText(text)
        if details:
            box.setDetailedText(details)
        self.box = box
        return box


def common_folder(keys: Sequence[str]) -> str:
    """The nearest stored folder that holds all of ``keys`` (one: itself), at most their data root; "" when they are of
    several data roots."""
    parts = [key.split("/") for key in keys]
    if len({tuple(part[:3]) for part in parts}) != 1:
        return ""
    if len(parts) == 1:
        return keys[0]
    root = "/".join(parts[0][:3])
    shared: list[str] = []
    for column in zip(*(part[:-1] for part in parts)):
        if len(set(column)) != 1:
            break
        shared.append(column[0])
    return "/".join(shared) if len(shared) > 2 else root


__all__ = ["ACTION", "TOOLTIP", "Repointing", "common_folder", "details_text", "left_text", "outcome_text", "refusal_text"]

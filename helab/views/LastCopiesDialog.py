"""Asks before a Clear takes what may be the only copy of a run.

A Clear (Settings › Cache, Data roots, a folder's own Clears) looks for the files of the cached data in their folders
first (``io_ops.clearing``). When it can't find some as HeLab read them, it removes nothing and ``FolderCache.clearAsked``
brings the list here: each run with its folder, what is cached of it, its size, when its files were last seen, and whether
they are missing, have changed or couldn't be looked for. All of them are kept unless ticked; the rest of the Clear goes
either way, or nothing at all on Cancel. An older HeLab's cache (``whole``) can only go as one, so it has no ticks.
Make room and a lowered budget name the same runs in their own questions (``runs_text``)."""
from __future__ import annotations

from datetime import datetime
import os
from typing import Any, Mapping, Sequence

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from helab.utils import gui_delivery
from helab.utils.accessible import identify
from helab.utils.folder_cache import FolderCache
from helab.utils.number_format import byte_size

TITLE = "Some of this may be the only copy"
KEPT = "HeLab keeps them unless you tick them. A ticked run's cached data is deleted for good."
WHOLE = ("An older HeLab's cache can only be removed as a whole, with the cached data of these runs. That can't be "
         "undone.")
CANCEL_TIP = "Remove nothing at all"
# Runs named in a message box's own text (its details hold every one).
NAMED = 6


def _count(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def _name(path: str) -> str:
    return os.path.basename(path.rstrip("/\\")) or path


def why_text(run: Mapping[str, Any]) -> str:
    """Why HeLab can't tell that a run's cached data is still in its files."""
    missing, changed = int(run.get("missing") or 0), int(run.get("changed") or 0)
    why = run.get("why")
    if why == "gone":
        return "Its folder isn't there now"
    if why == "away":
        return str(run.get("detail") or "HeLab couldn't look in its folder")
    parts = []
    if missing:
        parts.append(f"{_count(missing, 'file')} missing")
    if changed:
        parts.append(f"{_count(changed, 'file')} changed since HeLab read {'it' if changed == 1 else 'them'}")
    return ", ".join(parts) or "Its files couldn't be matched"


def shots_text(run: Mapping[str, Any]) -> str:
    """What HeLab holds of a run, in shots."""
    kinds = (("raw_shots", "raw"), ("txy_shots", "TXY"), ("converted_shots", "converted TXY"))
    held = [f"{int(run.get(key) or 0):,} {noun}" for key, noun in kinds if run.get(key)]
    return " · ".join(held) or "—"


def seen_text(run: Mapping[str, Any]) -> str:
    seen = run.get("seen_at")
    if not isinstance(seen, (int, float)) or seen <= 0:
        return "—"
    day = datetime.fromtimestamp(seen)
    return f"{day.day} {day:%b %Y %H:%M}"


def run_text(run: Mapping[str, Any]) -> str:
    """One run in one line, with its whole path."""
    return (f"{run.get('path')}: {why_text(run)}. {shots_text(run)} shots, {byte_size(int(run.get('bytes') or 0), 'disk')}"
            f", files last seen {seen_text(run)}")


def runs_text(runs: Sequence[Mapping[str, Any]]) -> str:
    """The runs a question names in its own text, one to a line; "" when there are none."""
    lines = [f"• {_name(str(run.get('path')))}: {why_text(run)} ({shots_text(run)} shots, "
             f"{byte_size(int(run.get('bytes') or 0), 'disk')})" for run in runs[:NAMED]]
    if len(runs) > NAMED:
        lines.append(f"… and {len(runs) - NAMED:,} more (Show Details)")
    return "\n".join(lines)


class LastCopiesDialog(QDialog):
    """The runs of one ``clear_question``; accepted, ``ticked`` are the tokens of the runs to delete."""
    COLUMNS = ("Run folder", "Why", "Cached shots", "Size", "Files last seen", "Where it was")

    def __init__(self, question: Mapping[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.runs: list[Mapping[str, Any]] = list(question.get("runs") or ())
        self.whole = bool(question.get("whole"))
        self.folders, self.more = int(question.get("folders") or 0), len(question.get("more") or ())
        self.setWindowTitle(TITLE)
        self.setModal(True)
        self.resize(860, 420)
        layout = QVBoxLayout(self)
        self.intro = QLabel(self._intro())
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        self.tree = identify(QTreeWidget(), "last_copies_list", "Runs that may have no other copy",
                             "The runs whose files HeLab didn't find as it read them")
        self.tree.setHeaderLabels(list(self.COLUMNS))
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        layout.addWidget(self.tree, 1)
        for run in self.runs:
            self.tree.addTopLevelItem(self._item(run))
        for column in range(len(self.COLUMNS) - 1):
            self.tree.resizeColumnToContents(column)
        self.rest = QLabel(self._rest(int(question.get("bytes") or 0)))
        self.rest.setWordWrap(True)
        self.rest.setVisible(bool(self.rest.text()))
        layout.addWidget(self.rest)
        row = QHBoxLayout()
        self.tick_button = identify(QPushButton("Tick all"), "last_copies_tick_all")
        self.tick_button.setAutoDefault(False)
        self.tick_button.setVisible(not self.whole)
        self.tick_button.clicked.connect(self._tick_all)
        row.addWidget(self.tick_button)
        row.addStretch(1)
        buttons = QDialogButtonBox()
        accept = buttons.addButton("Clear the rest", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        assert accept is not None and cancel is not None
        self.accept_button, self.cancel_button = identify(accept, "last_copies_accept"), identify(
            cancel, "last_copies_cancel")
        self.accept_button.setAutoDefault(False)
        self.cancel_button.setToolTip(CANCEL_TIP)
        self.cancel_button.setDefault(True)  # (Return never deletes, nor clears.)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        layout.addLayout(row)
        self.tree.itemChanged.connect(lambda _item, _column: self._update())
        self._update()

    def _intro(self) -> str:
        away = sum(run.get("why") in ("away", "changed") for run in self.runs)
        gone = len(self.runs) - away
        found = []
        if gone:
            found.append(f"didn't find the files of {_count(gone, 'run')}")
        if away:
            found.append(f"{'' if not gone else 'and '}couldn't match those of {_count(away, 'run')}" if gone else
                         f"couldn't match the files of {_count(away, 'run')}")
        text = (f"HeLab looked in the folders this data came from and {' '.join(found)}. If a run was moved, archived or "
                "deleted, what HeLab cached may be the only copy left here. Nothing has been removed yet.")
        return f"{text}\n\n{WHOLE if self.whole else KEPT}"

    def _rest(self, size: int) -> str:
        lines = []
        if self.folders:
            lines.append(f"The files of {_count(self.folders, 'folder')} ({byte_size(size, 'disk')}) are where HeLab read "
                         "them: that cached data goes, and is made again from them.")
        if self.more:
            lines.append(f"{_count(self.more, 'more run')} like these {'is' if self.more == 1 else 'are'} kept and not "
                         "listed.")
        return "\n".join(lines)

    def _item(self, run: Mapping[str, Any]) -> QTreeWidgetItem:
        path = str(run.get("path") or "")
        item = QTreeWidgetItem([_name(path), why_text(run), shots_text(run),
                                byte_size(int(run.get("bytes") or 0), "disk"), seen_text(run),
                                os.path.dirname(path.rstrip("/\\"))])
        item.setTextAlignment(3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setData(0, Qt.ItemDataRole.UserRole, str(run.get("token") or ""))
        if self.whole:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        else:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
        for column in range(len(self.COLUMNS)):
            item.setToolTip(column, run_text(run))
        return item

    def _items(self) -> list[QTreeWidgetItem]:
        return [item for index in range(self.tree.topLevelItemCount())
                if (item := self.tree.topLevelItem(index)) is not None]

    def ticked(self) -> list[str]:
        """The tokens of the runs to delete (every one of an older cache)."""
        return [str(item.data(0, Qt.ItemDataRole.UserRole)) for item in self._items()
                if self.whole or item.checkState(0) == Qt.CheckState.Checked]

    def _tick_all(self) -> None:
        items = self._items()
        state = Qt.CheckState.Unchecked if len(self.ticked()) == len(items) else Qt.CheckState.Checked
        self.tree.blockSignals(True)
        for item in items:
            item.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._viewport_changed()
        self._update()

    def _viewport_changed(self) -> None:
        viewport = self.tree.viewport()
        if viewport is not None:
            viewport.update()

    def _update(self) -> None:
        count = len(self.ticked())
        self.tick_button.setText("Untick all" if count and count == len(self.runs) else "Tick all")
        if self.whole:
            text = "Delete all of it"
        elif count:
            text = f"{'Clear the rest and delete' if self.folders else 'Delete'} {_count(count, 'run')}"
        else:
            text = "Clear the rest"
        self.accept_button.setText(text)
        self.accept_button.setEnabled(bool(self.whole or count or self.folders))
        self.accept_button.setToolTip("" if self.accept_button.isEnabled() else
                                      "Nothing else to clear: tick a run to delete what HeLab holds of it")


class ClearQuestions(QObject):
    """Shows each ``clearAsked`` over the window the user is at, one at a time, and answers the cache."""

    def __init__(self, cache: FolderCache, parent: QWidget) -> None:
        super().__init__(parent)
        self.cache = cache
        self.window_ = parent
        self.dialog: LastCopiesDialog | None = None
        self._owner = ""  # (Whose question ``dialog`` asks.)
        self._waiting: list[tuple[str, Mapping[str, Any]]] = []
        self._detached = False
        cache.clearAsked.connect(self._asked)

    def detach(self) -> None:
        """HeLab is quitting: an open question goes unanswered, so nothing is removed."""
        if self._detached:
            return
        self._detached = True
        self.cache.clearAsked.disconnect(self._asked)
        self._waiting.clear()
        dialog, self.dialog = self.dialog, None
        if dialog is not None and not sip.isdeleted(dialog):
            dialog.reject()

    def _asked(self, owner: str, question: object) -> None:
        if isinstance(question, Mapping):
            self._waiting.append((owner, question))
            gui_delivery.outside(self._next)

    def _next(self) -> None:
        if self._detached or self.dialog is not None or not self._waiting:
            return
        owner, question = self._waiting.pop(0)
        if not self.cache.clear_asked(owner):
            QTimer.singleShot(0, self._next)
            return
        dialog = LastCopiesDialog(question, QApplication.activeModalWidget() or self.window_)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.dialog = dialog
        answered: list[bool] = []

        def finished(result: int) -> None:
            if answered:
                return
            answered.append(True)
            self.dialog = None
            self.cache.answer_clear(owner, dialog.ticked() if result == QDialog.DialogCode.Accepted else None)
            QTimer.singleShot(0, self._next)
        dialog.finished.connect(finished)
        # (Its window went first, taking it along: unanswered, so nothing is removed.)
        self._owner = owner
        dialog.destroyed.connect(self._gone)
        dialog.open()

    def _gone(self) -> None:
        # (An answered one is deleted too, maybe while the next is open.)
        if self.dialog is not None and sip.isdeleted(self.dialog) and not self._detached:
            self.dialog = None
            self.cache.answer_clear(self._owner, None)
            QTimer.singleShot(0, self._next)


__all__ = ["ClearQuestions", "LastCopiesDialog", "run_text", "runs_text", "seen_text", "shots_text", "why_text"]

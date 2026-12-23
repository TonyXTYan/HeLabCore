"""The mouse wheel changes a number box or menu only once it is clicked or tabbed into.

Qt's spin boxes and combo boxes take the wheel whenever the pointer is over them, so scrolling a form
stops at the first one and changes its value. ``guard_wheel(form)`` makes every one in ``form`` leave
the wheel to the scroll area unless it has the focus, which the wheel itself no longer gives it."""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QAbstractSpinBox, QComboBox, QWidget


class WheelGuard(QObject):
    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        if (a1 is not None and a1.type() == QEvent.Type.Wheel and isinstance(a0, QWidget)
                and not a0.hasFocus()):
            a1.ignore()  # Not handled here: Qt passes it to the parent, the scroll area.
            return True
        return False


def guard_wheel(form: QWidget) -> None:
    """Guard every spin box and combo box in ``form`` now (call it once they are all made)."""
    guard = WheelGuard(form)
    for editor in (*form.findChildren(QAbstractSpinBox), *form.findChildren(QComboBox)):
        editor.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # (Qt's default also takes the focus by the wheel.)
        editor.installEventFilter(guard)

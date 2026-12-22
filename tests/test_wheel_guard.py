"""The mouse wheel over a number box or menu that isn't focused scrolls the form and never changes the value."""
from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from PyQt6.QtCore import QPoint, QPointF, QSettings, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QScrollArea, QSpinBox, QVBoxLayout, QWidget

from helab.analysis.parameter_tree import UnitSpinBox
from helab.utils.wheel_guard import guard_wheel
from helab.views.SettingsDialog import SettingsDialog


def wheel(widget: QWidget, notches: int = -1) -> QWheelEvent:
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(centre, widget.mapToGlobal(centre), QPoint(), QPoint(0, 120 * notches), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    return event


def test_an_unfocused_editor_leaves_the_wheel_to_the_scroll_area(qtbot: QtBot) -> None:
    """Left unaccepted, a real wheel event goes on to the editor's parents and scrolls the area (Qt propagates only
    events from the window system, so the value and the event are what a test can see)."""
    area = QScrollArea()
    qtbot.addWidget(area)
    form = QWidget()
    layout = QVBoxLayout(form)
    first, spin, unit, combo = QSpinBox(), QSpinBox(), UnitSpinBox(value=5.0), QComboBox()
    spin.setValue(50)
    combo.addItems(["a", "b", "c"])
    combo.setCurrentIndex(1)
    for editor in (first, spin, unit, combo):
        layout.addWidget(editor)
    form.setMinimumHeight(4000)
    area.setWidget(form)
    area.setWidgetResizable(True)
    area.resize(300, 300)
    guard_wheel(area)
    with qtbot.waitExposed(area):
        area.show()
    area.activateWindow()
    first.setFocus()
    for editor in (spin, unit, combo):
        assert not wheel(editor).isAccepted() and not editor.hasFocus()
    assert (spin.value(), unit.value(), combo.currentIndex()) == (50, 5.0, 1)
    spin.setFocus()
    qtbot.waitUntil(spin.hasFocus)
    assert wheel(spin).isAccepted() and spin.value() == 49  # Clicked into: the wheel changes it, as before.


def test_scrolling_settings_changes_no_setting(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = SettingsDialog(settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(dialog)
    editors: list[QAbstractSpinBox | QComboBox] = [*dialog.findChildren(QAbstractSpinBox), *dialog.findChildren(QComboBox)]
    assert len(editors) > 20
    dialog.save_button.setFocus()
    for editor in editors:
        assert editor.focusPolicy() == Qt.FocusPolicy.StrongFocus
        before = editor.currentIndex() if isinstance(editor, QComboBox) else editor.text()
        assert not wheel(editor).isAccepted()
        assert (editor.currentIndex() if isinstance(editor, QComboBox) else editor.text()) == before


@pytest.mark.parametrize("dialog", ["folder constants", "profile"])
def test_the_other_forms_are_guarded(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, dialog: str) -> None:
    window: QWidget
    if dialog == "profile":
        from helab.convert.profile import MATLAB_2019
        from helab.views.ConverterTab import ProfileEditor
        window = ProfileEditor(MATLAB_2019)
    else:
        from helab.utils.folder_cache import FolderCache
        from helab.utils.io_service import IOService
        from helab.views.FolderConstantsDialog import FolderConstantsDialog
        service = IOService()
        service.timer.stop()
        window = FolderConstantsDialog("/data/run", FolderCache(service))
    qtbot.addWidget(window)
    editors = window.findChildren(QAbstractSpinBox)
    assert editors
    for editor in editors:
        before = editor.text()
        wheel(editor)
        assert editor.text() == before and editor.focusPolicy() == Qt.FocusPolicy.StrongFocus

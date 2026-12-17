"""The Tabler icons HeLab draws (https://tabler.io/icons), vendored and rendered with Qt's SVG renderer.

HeLab used the ``pytablericons`` package for these, which rasterises with pygame. pygame has no wheels
for Python 3.14 and building it needs SDL, so the SVGs HeLab uses are kept here instead
(``tabler/outline/``, ``tabler/filled/``; MIT licence in ``tabler/LICENSE``, as in pytablericons 1.0.1)
and drawn by ``QSvgRenderer``. ``render`` keeps pytablericons' recipe: the icon's colour on the root
element (``stroke`` for outline icons, ``fill`` for filled ones), stroke width 2, drawn at 24 px.
"""
from __future__ import annotations

import functools
from enum import Enum
from pathlib import Path
from xml.etree import ElementTree

from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtSvg import QSvgRenderer

TABLER_DIR = Path(__file__).resolve().parent / "tabler"
SIZE = 24  # pytablericons' default size, which HeLab drew at before scaling up.
STROKE_WIDTH = 2.0


class OutlineIcon(Enum):
    """The outline Tabler icons HeLab uses; each value is its SVG's file name in ``tabler/outline/``."""

    ABC = 'abc.svg'
    ALERT_CIRCLE = 'alert-circle.svg'
    ALERT_TRIANGLE = 'alert-triangle.svg'
    ANCHOR = 'anchor.svg'
    ARCHIVE = 'archive.svg'
    BOX = 'box.svg'
    BROWSER_PLUS = 'browser-plus.svg'
    BROWSER_X = 'browser-x.svg'
    BUG = 'bug.svg'
    CHART_SCATTER_3D = 'chart-scatter-3d.svg'
    CIRCLE = 'circle.svg'
    CIRCLE_CHECK = 'circle-check.svg'
    CIRCLE_DASHED = 'circle-dashed.svg'
    CIRCLE_DOT = 'circle-dot.svg'
    CLOCK = 'clock.svg'
    CONTAINER = 'container.svg'
    CPU = 'cpu.svg'
    CPU_2 = 'cpu-2.svg'
    CYLINDER = 'cylinder.svg'
    DATABASE = 'database.svg'
    DATABASE_IMPORT = 'database-import.svg'
    DATABASE_OFF = 'database-off.svg'
    DEVICE_FLOPPY = 'device-floppy.svg'
    DEVICE_SD_CARD = 'device-sd-card.svg'
    DEVICE_USB = 'device-usb.svg'
    DISC = 'disc.svg'
    ERROR_404 = 'error-404.svg'
    EYE = 'eye.svg'
    FILE_DATABASE = 'file-database.svg'
    FILE_ZIP = 'file-zip.svg'
    FOLDER_CHECK = 'folder-check.svg'
    FOLDER_UP = 'folder-up.svg'
    HELP_CIRCLE = 'help-circle.svg'
    HOURGLASS = 'hourglass.svg'
    LAYOUT_BOTTOMBAR_COLLAPSE = 'layout-bottombar-collapse.svg'
    LAYOUT_BOTTOMBAR_EXPAND = 'layout-bottombar-expand.svg'
    LAYOUT_BOTTOMBAR_INACTIVE = 'layout-bottombar-inactive.svg'
    LAYOUT_SIDEBAR_LEFT_COLLAPSE = 'layout-sidebar-left-collapse.svg'
    LAYOUT_SIDEBAR_LEFT_EXPAND = 'layout-sidebar-left-expand.svg'
    LAYOUT_SIDEBAR_RIGHT_COLLAPSE = 'layout-sidebar-right-collapse.svg'
    LAYOUT_SIDEBAR_RIGHT_EXPAND = 'layout-sidebar-right-expand.svg'
    LIBRARY_MINUS = 'library-minus.svg'
    LIBRARY_PLUS = 'library-plus.svg'
    LOADER = 'loader.svg'
    PACKAGE = 'package.svg'
    PLAYER_PAUSE = 'player-pause.svg'
    PROGRESS_HELP = 'progress-help.svg'
    PROGRESS_X = 'progress-x.svg'
    RELOAD = 'reload.svg'
    REPORT_ANALYTICS = 'report-analytics.svg'
    SCAN_EYE = 'scan-eye.svg'
    SERVER = 'server.svg'
    SERVER_2 = 'server-2.svg'
    SETTINGS = 'settings.svg'
    SQUARE_ROUNDED_PLUS = 'square-rounded-plus.svg'
    STACK = 'stack.svg'
    STACK_2 = 'stack-2.svg'
    STACK_3 = 'stack-3.svg'
    TRANSFORM = 'transform.svg'
    XBOX_X = 'xbox-x.svg'
    ZOOM_CANCEL = 'zoom-cancel.svg'
    ZOOM_EXCLAMATION = 'zoom-exclamation.svg'
    ZOOM_REPLACE = 'zoom-replace.svg'
    ZOOM_SCAN = 'zoom-scan.svg'



class FilledIcon(Enum):
    """The filled Tabler icons HeLab uses; each value is its SVG's file name in ``tabler/filled/``."""

    POINT = 'point.svg'


@functools.cache
def svg_text(icon: OutlineIcon | FilledIcon, color: str) -> str:
    """The icon's SVG with ``color`` set as pytablericons set it."""
    kind, attribute = ("outline", "stroke") if isinstance(icon, OutlineIcon) else ("filled", "fill")
    ElementTree.register_namespace("", "http://www.w3.org/2000/svg")
    root = ElementTree.fromstring((TABLER_DIR / kind / icon.value).read_text(encoding="utf-8"))
    root.set("width", str(SIZE))
    root.set("height", str(SIZE))
    root.set(attribute, color)
    if root.get("stroke-width") is not None:
        root.set("stroke-width", str(STROKE_WIDTH))
    return ElementTree.tostring(root, encoding="unicode")


def render(icon: OutlineIcon | FilledIcon, color: str) -> QImage:
    """The icon in ``color`` as a 24 px image with a transparent background."""
    renderer = QSvgRenderer(QByteArray(svg_text(icon, color).encode("utf-8")))
    if not renderer.isValid():
        raise ValueError(f"Tabler icon {icon.name} ({icon.value}) is not a valid SVG")
    image = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return image

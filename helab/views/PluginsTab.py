"""Settings → Plugins: the installed plugins (``helab.plugins.registry``), each with a box that turns it on.

Reads the installed packages' metadata when the window opens and imports nothing of a plugin's: no plugin code
runs in HeLab's window. Installing and removing one is done outside HeLab, with uv."""
from __future__ import annotations

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QCheckBox, QLabel, QScrollArea, QVBoxLayout, QWidget

from helab.headless.access import AGENT_PLUGIN
from helab.plugins import registry
from helab.utils.accessible import identify
from helab.utils.app_dirs import app_folder
from helab.utils.colours import AMBER
from helab.views.AgentAccess import AgentAccessPanel, words
from helab.views.plots.script_tree import read_script_folders

INTRO = ("Plugins are installed packages that add a command to HeLab. They run in a process of their own, never in this "
         "window, with your account's permissions: turn on only what you trust.")
NONE = "No plugins are installed."


def details(item: registry.Installed, error: str) -> str:
    """A plugin's second line: where it comes from, its command, and what stopped it last."""
    text = f"{item.package} {item.version} · helab {item.id}"
    return f"{text}\nLast run failed: {error}" if error else text


class PluginsTab(QWidget):
    """The tab. ``save`` writes the boxes as they are (Settings' Save)."""

    def __init__(self, settings: QSettings) -> None:
        super().__init__()
        self.boxes: dict[str, QCheckBox] = {}
        self.details: dict[str, QLabel] = {}
        self.agents: AgentAccessPanel | None = None
        content = QWidget()
        rows = QVBoxLayout(content)
        rows.addWidget(words(INTRO))
        self.items = registry.installed()
        for item in self.items:
            box = identify(QCheckBox(item.id), f"plugin_{item.id}_{item.package}", f"Turn on the plugin {item.id}")
            box.setEnabled(not item.problem)
            line = words(f"{item.package} {item.version}: can't run, {item.problem}" if item.problem
                                else details(item, registry.last_error(app_folder(), item.id)))
            if item.problem:
                line.setStyleSheet(f"color: {AMBER}")
            line.setIndent(24)
            self.boxes[item.key], self.details[item.key] = box, line
            rows.addWidget(box)
            rows.addWidget(line)
            if item.id == AGENT_PLUGIN and not item.problem and self.agents is None:
                self.agents = AgentAccessPanel(read_script_folders())
                rows.addWidget(self.agents)
        self.nothing = words(NONE)
        self.nothing.setVisible(not self.items)
        rows.addWidget(self.nothing)
        rows.addStretch()
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(content)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(area)
        self.load(settings)

    def load(self, settings: QSettings) -> None:
        """Show what the settings say is on."""
        on = registry.turned_on(settings)
        for item in self.items:
            self.boxes[item.key].setChecked(item.key in on and not item.problem)
        if self.agents is not None:
            self.agents.load()

    def save(self, settings: QSettings) -> None:
        """Turn on what is ticked. One that isn't installed now keeps its choice."""
        shown = {item.key for item in self.items}
        ticked = {key for key, box in self.boxes.items() if box.isChecked()}
        kept = registry.turned_on(settings) - shown
        if kept | ticked != registry.turned_on(settings):
            registry.turn_on(settings, frozenset(kept | ticked))
        if self.agents is not None:
            self.agents.save()

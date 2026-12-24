"""What a plugin is made of (``Plugin``) and what HeLab gives it (``Host``). Standard library only."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from helab.headless.session import Headless, Limits

PLUGIN_API = 1
"""The version of this interface. It changes when a plugin written for the one before would break; new optional
fields and methods don't change it."""


class Host(Protocol):
    """HeLab's side, given to a plugin's command.

    Attributes:
        version: HeLab's version.
    """
    version: str

    def data_folder(self) -> Path:
        """The plugin's own folder in HeLab's app folder, made if it isn't there. HeLab puts nothing in it and
        removes nothing from it."""
        ...

    def enabled(self) -> bool:
        """Whether the person still has the plugin turned on: a command that runs on asks now and then, and ends when not."""
        ...

    def headless(self, limits: Limits | None = None) -> Headless:
        """Runs analyses without the window (``helab.headless``). Close it, or use it in a ``with``."""
        ...


@dataclass(frozen=True)
class Plugin:
    """One plugin.

    Attributes:
        id: Its ID, the same as its entry point's name: lower-case letters, digits and ``-``.
        title: Its name for people.
        main: Its command: gets the arguments after ``helab <id>`` and the ``Host``, and returns an exit code.
        api: The ``PLUGIN_API`` it was written for.
    """
    id: str
    title: str
    main: Callable[[Sequence[str], Host], int]
    api: int = PLUGIN_API

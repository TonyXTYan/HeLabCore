"""The record of what agents asked for: a line of JSON for each call in ``<data>/logs/agent-<date>.jsonl``."""
from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import threading
from typing import Any

LONGEST = 2000


class CallLog:
    """Appends to today's file. Never stops a call: a line that can't be written is a warning in HeLab's own log."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._lock = threading.Lock()

    def write(self, client: str, tool: str, given: dict[str, Any], outcome: str, size: int, result: str = "") -> None:
        """One call: who asked, what, with which input, and how it ended (``ok`` or an error's code)."""
        now = datetime.now().astimezone()
        kept = {name: value if len(str(value)) <= LONGEST else f"{str(value)[:LONGEST]}… ({len(str(value)):,} characters)"
                for name, value in given.items()}
        line = json.dumps({"time": now.isoformat(timespec="seconds"), "client": client[:100], "tool": tool, "input": kept,
                           "outcome": outcome, "characters": size, **({"result_id": result} if result else {})},
                          ensure_ascii=False, default=str)
        try:
            with self._lock:
                self.folder.mkdir(parents=True, exist_ok=True)
                with (self.folder / f"agent-{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8", errors="replace") as file:
                    file.write(line + "\n")
        except OSError as error:
            logging.getLogger("helab.agent").warning("An agent's call couldn't be logged: %s", error.strerror)

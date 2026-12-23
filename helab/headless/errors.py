"""Why a headless run couldn't be made: a code for programs and a sentence for people. Standard library only."""
from __future__ import annotations

from typing import Any, Literal, Mapping

Code = Literal["bad_request", "settings", "not_found", "no_data", "still_writing", "too_large", "cache", "links", "failed",
               "cancelled", "timed_out", "out_of_memory", "crashed", "barrier", "updating", "offline"]
"""What kind of failure it is. ``failed`` is the analysis's own error."""


class HeadlessError(Exception):
    """A run that couldn't be made. ``message`` names no folder's place, only names.

    Attributes:
        code: The kind (``Code``).
        message: One or two sentences for a person.
        details: Further facts as plain values (valid names, a script's traceback).
    """

    def __init__(self, code: Code, message: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code: Code = code
        self.message = message
        self.details = dict(details or {})

    def to_json(self) -> dict[str, Any]:
        """The error as a child process sends it."""
        return {"code": self.code, "message": self.message, "details": self.details}

    @staticmethod
    def from_json(value: Mapping[str, Any]) -> HeadlessError:
        """The error a child process sent."""
        return HeadlessError(value.get("code", "failed"), str(value.get("message", "")), value.get("details") or {})

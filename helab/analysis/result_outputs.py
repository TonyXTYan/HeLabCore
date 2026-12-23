"""Any analysis's outputs (``helab.analysis.outputs``): a script's own (``DatasetAnalysis.result_outputs``), else
the bundled ones' (``helab.analysis.bundled_outputs``). No Qt."""
from __future__ import annotations

from typing import Any

from helab.analysis.bundled_outputs import OUTPUTS
from helab.analysis.outputs import Output, checked
from helab.scripts.base import DatasetAnalysis


def outputs_of(script: DatasetAnalysis, analysis_id: str, action: str, data: Any) -> tuple[Output, ...]:
    """What a completed run of ``script`` found, checked; () for a script that gives none. Raises what the
    script's hook raises, or ``OutputError`` for outputs that break their rules."""
    given = checked(script.result_outputs(action, data))
    if given or not type(script).__module__.startswith("helab."):
        return given
    bundled = OUTPUTS.get(analysis_id)
    return checked(bundled(action, data)) if bundled is not None else ()

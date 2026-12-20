"""Editable examples for the Scripts menu, available in source and frozen builds."""

FUNCTION = '''from helab.scripts.quick import quickplot


@quickplot("Mean arrival time", xlabel="Shot number", ylabel="Mean T (ms)")
def mean_time(shots):
    """Mean arrival time for each non-empty shot."""
    return [(s.id, float(s.t_seconds.mean()) * 1000) for s in shots if s.t_seconds.size]
'''

CLASS = '''from pathlib import Path

import numpy as np

from helab.analysis.selection import SHOT_SPECS, select_shots
from helab.scripts.base import DatasetAnalysis
from helab.scripts.quick import series_plot


class MeanArrivalTime(DatasetAnalysis):
    def get_metadata(self):
        return self.create_metadata(
            "Mean arrival time", "Mean T for each non-empty shot", "Quick Scripts",
            __file__, analysis_id=f"example.{Path(__file__).stem}.mean_time", version="1",
        )

    def get_actions(self):
        return ["Plot"]

    def parameters(self, action_name):
        return list(SHOT_SPECS)

    def compute(self, action_name, context):
        # Worker thread. Columns are time (s), X (m) and Y (m).
        rows = []
        for number in select_shots(context.view, context.parameters):
            context.check()
            events = context.view.shots[number]
            if len(events):
                rows.append((number, float(events[:, 0].mean()) * 1000))
        return np.asarray(rows, dtype=float).reshape(-1, 2)

    def render(self, result, parent=None):
        # GUI thread. Replace this with your own widget for a custom display.
        return series_plot(result.data, "Shot number", "Mean T (ms)", parent)
'''

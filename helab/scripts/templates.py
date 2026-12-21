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

MATLAB = """% selected.csv columns: shot ID, time (s), X (m), Y (m)
% shots.csv includes empty shots as [shot ID, event count].
data = readmatrix("selected.csv");
ids = unique(data(:, 1), "stable");
values = zeros(size(ids));
for k = 1:numel(ids)
    values(k) = mean(data(data(:, 1) == ids(k), 2)) * 1000;
end
writematrix([ids values], "curve.csv");
labels = fopen("labels.txt", "w");  % (fprintf, not writelines: MATLAB before R2022a too)
fprintf(labels, "Shot number\\nMean T (ms)\\n");
fclose(labels);
"""

WOLFRAM = """(* selected.csv columns: shot ID, time (s), X (m), Y (m)
   shots.csv includes empty shots as {shot ID, event count}. *)
data = Import["selected.csv", "CSV"];
groups = GatherBy[data, First];
series = ({First[First[#]], 1000.0 Mean[#[[All, 2]]]} &) /@ groups;
Export["curve.csv", series, "CSV"];
Export["labels.txt", "Shot number\\nMean T (ms)", "Text"];
"""

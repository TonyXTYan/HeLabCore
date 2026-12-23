# Write an analysis script

You can write a small Python function for a single curve or a `DatasetAnalysis`
class for a custom plot. Both run on the data shown in the current tab.
For a local `.m` or `.wls` file, see [Run MATLAB or Wolfram Language](#run-matlab-or-wolfram-language).

## Try one file

1. Open the [three synthetic shots](../getting-started/example.md).
2. In Scripts, use the arrow beside **Load Scripts…**. Choose **New Script… (function)**
   or **New Script… (class)** and save to a new local file. HeLab tries to open a
   text editor. You can also edit the file in your usual IDE.
3. HeLab loads the new file straight away, because the template is its own. To use
   an existing file, choose **Load File…** from the same menu: review the file and
   its imports before you accept the trust prompt.
4. In the **Quick Scripts** group, click **Plot**. Both templates show 100, 120
   and 110 ms. Set **Shots** to **range** and **From shot** to 2 for the last
   two points.
5. Enable **Reload when a script is saved** in that menu or click **Reload**
   after editing. The automatic option applies to all loaded local script folders.
   It runs future edits without another prompt. Network shares use manual reload.

A single-file choice lasts until you remove it or quit HeLab. Files chosen in the
same directory reload together and share one removal action. Only selected files
are entry points. They can still import other code. To switch between individual
files and a whole folder, remove the current entry from the menu first.

### Write a function

```python
from helab.scripts.quick import quickplot


@quickplot("Mean arrival time", xlabel="Shot number", ylabel="Mean T (ms)")
def mean_time(shots):
    return [(s.id, float(s.t_seconds.mean()) * 1000) for s in shots if s.t_seconds.size]
```

The function runs on a worker thread and returns numeric (x, y) pairs in plot
order. HeLab draws the curve on the GUI thread. Each selected shot has an `id`
and read-only NumPy arrays `t_seconds`, `x_metres` and `y_metres`. Shots arrive in
ascending ID order. Return an empty list for no points. When no shots are selected,
HeLab shows an empty plot without calling the function.

Try replacing the return line with `return [(s.id, len(s.t_seconds)) for s in shots]`
and changing the vertical label to `Events`. With all shots selected, expect 12,
24 and 18. Give the decorator an explicit `analysis_id` and `version` for a shared
analysis. The default ID uses the filename stem and function name.

## Run MATLAB or Wolfram Language

These optional scripts need a working local installation and any required
licence. Python scripts and built-in plots work without either runtime.

1. Open [the example data](../getting-started/example.md). Use the arrow beside
   **Load Scripts…** and choose **New MATLAB Script…** or **New Wolfram Script…**.
   Save the template in a local folder. **Load File…** opens an existing
   `.m` or `.wls` script that follows the same file conventions.
2. Review the code. The command runs with your user permissions. HeLab reads the
   saved file when you click **Run on current tab**. Editing or opening a file,
   starting Live and switching tabs do not trigger a run.
3. Leave **Executable** blank for automatic detection or browse to the full
   path of the [MATLAB executable](https://www.mathworks.com/help/matlab/ref/matlabwindows.html)
   or [wolframscript](https://reference.wolfram.com/language/ref/program/wolframscript.html).
   HeLab remembers the choice on this computer after a successful run.
4. Click **Run on current tab**. Expect mean arrival times of 100, 120 and
   110 ms. Set the first shot to 2 and run again for 120 and 110 ms.
   **Cancel** stops the job. A failed run leaves the previous curve visible.

The window takes the active tab's loaded data and the inclusive shot range
at each click. Zero in either box means the first or last available shot.
The script and input files go into a fresh temporary working directory.
Write a self-contained script. HeLab copies only the selected file, under the
name `helab_analysis.m` or `helab_analysis.wls`. Do not rely on neighbouring
files, an open desktop session or a notebook. Save your edits in the original
file before running again.

| File | Contents |
| --- | --- |
| `selected.csv` | One row per event with shot ID, time (s), X (m), Y (m) |
| `shots.csv` | Shot ID and event count, including shots with zero events |
| `curve.csv` | Required output with one finite numeric X,Y pair per row, in display order |
| `labels.txt` | Optional UTF-8 output with the X and Y labels on two lines, including units |

CSV files use commas and no header. At least one selected event is required.
The limits are 1 MiB of source, 2 million input events and 100,000 output points
within 8 MiB. Keep labels within 512 bytes. A run stops after its **Time limit**
(10 minutes unless you change it, 30 s to 24 h; MATLAB alone can take 10–30 s to
start). HeLab remembers the limit of the last completed run.
External jobs run one at a time. The window shows the last successful curve
and a short hash of its source. Keep your original scripts and data for later use.

## Load and reload your scripts

Keep your scripts in a folder of your own, anywhere on your computer.

1. In the Scripts panel, click **Load Scripts...** and choose the folder.
2. Pick your script's group in the **Group** drop-down. Each script is listed with a button for
   each of its actions (the first two).
3. Select a folder in a tab and let its data show, then click the action's button.

HeLab imports every `.py` file directly in the folder (not its subfolders), in name order. One
file may hold several scripts. A file with no script in it that your scripts import is a helper
module: put shared code there and `import` it as usual. Your scripts can also import the
packages HeLab itself runs with, such as NumPy, SciPy and Matplotlib.

Each folder has its own helper modules. If two folders both hold a `calibration.py`, the scripts of
each use the one beside them, in whatever order the folders load. A script can also import a helper
that isn't beside it from another folder in the list, if only one of them has it; if several do,
the import fails and names them. Don't name a helper after a Python or installed module
(`random.py`, `numpy.py`): the installed one is imported.

HeLab remembers the folder and loads it again at each start, once the window has shown. A folder
on a network share, or one HeLab was loading when it last stopped, waits for **Reload** instead,
and an amber line under the buttons says so.

After you edit a script, click **Reload**: HeLab imports the folder's scripts and helper modules
again, and open plots of them run again on the new code. If any of their runs is still computing,
the button reads **Reload (waiting)** until it ends. To reload whenever you save a file, turn on
**Reload when a script is saved** in the menu on the arrow beside **Load Scripts...**. That menu
also lists your script folders, each with **Reload** and **Remove from the list**.

A file that doesn't load is listed at the end of the scripts, under
`⚠ N script files didn't load`: hover over its line for the traceback, or double-click it for a
window with the details. Fix it and click **Reload**. A plot whose script didn't reload keeps
running the code loaded before, and says so in amber.

Before HeLab imports a folder (at start, on **Reload** and from **Load Scripts...**), it test-imports
the folder in a separate process, so a script that hangs or crashes at import can't stop HeLab;
meanwhile the button reads **Reload (checking)**. A folder whose test import doesn't finish within
10 s, or ends the process, isn't imported: it is listed with the reason, for example
`didn't load: its import didn't finish within 10 s`. **Code at the top level of your script runs
twice** (once in the test, once for real), so keep it to imports and definitions, and do the work in
the script's methods.

## A complete example

Try this script with the [three synthetic shots](../getting-started/example.md).
It plots mean arrival time against shot number with PyQtGraph, the same
drawing library used by the default counts plot.

```python
"""Mean arrival time per shot: an example HeLab analysis script."""
from dataclasses import dataclass
from typing import Any, List, Optional

import numpy as np
import numpy.typing as npt
import pyqtgraph as pg
from PyQt6.QtWidgets import QWidget

from helab.analysis.backends import set_title
from helab.analysis.empty import empty_pane
from helab.analysis.follow import LivePolicy
from helab.analysis.parameters import ParameterSpec
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.analysis.selection import SHOT_SPECS, select_shots
from helab.scripts.base import DatasetAnalysis, ScriptMetadata

MIN_EVENTS = ParameterSpec(
    "min_events", "Minimum events", "int", 10, (1, 1_000_000), group="Mean T",
    tip="Shots with fewer events than this are left out.")


@dataclass(frozen=True)
class MeanT:
    shots: npt.NDArray[np.int64]
    mean_t: npt.NDArray[np.float64]  # seconds after the trigger
    skipped: int


class MeanArrivalTime(DatasetAnalysis):
    def get_metadata(self) -> ScriptMetadata:
        return self.create_metadata(
            name="Mean arrival time",
            description="Mean T of each shot's events, against shot number",
            group="My scripts",
            file_path=__file__,
            analysis_id="mylab.mean_arrival_time",
            version="2",
        )

    def get_actions(self) -> List[str]:
        return ["Plot"]

    def parameters(self, action_name: str) -> List[ParameterSpec]:
        return [*SHOT_SPECS, MIN_EVENTS]

    def live_policy(self, action_name: str) -> LivePolicy:
        return LivePolicy(every_shots=5)

    def compute(self, action_name: str, context: AnalysisContext) -> MeanT:
        # Worker thread: no Qt here, and the view's arrays are read-only.
        minimum = int(context.parameters[MIN_EVENTS.name])
        shots: list[int] = []
        means: list[float] = []
        skipped = 0
        for shot in select_shots(context.view, context.parameters):
            context.check()  # stops here if the user cancelled the run
            events = context.view.shots[shot]  # (n, 3): T in s, X and Y in m
            if len(events) < minimum:
                skipped += 1
                continue
            shots.append(shot)
            means.append(float(events[:, 0].mean()))
        return MeanT(np.array(shots, dtype=np.int64), np.array(means, dtype=np.float64), skipped)

    def render(self, result: AnalysisResult, parent: Optional[QWidget] = None) -> QWidget:
        data: MeanT = result.data
        if not len(data.shots):
            return empty_pane("No selected shot meets the minimum event count", parent)
        plot = pg.PlotWidget(parent)
        plot.setBackground("w")
        plot.setLabel("bottom", "Shot number")
        plot.setLabel("left", "Mean T (ms)")
        plot.showGrid(x=True, y=True, alpha=0.3)
        plot.plot(pen=pg.mkPen("#285aaa", width=1), symbol="o", symbolSize=6,
                  symbolBrush="#285aaa", symbolPen=None)
        draw(plot, result)
        return plot

    def update(self, widget: QWidget, result: AnalysisResult) -> bool:
        # Keep the user's zoom on a rerun. Redraw from scratch for an empty result.
        if not isinstance(widget, pg.PlotWidget) or not len(result.data.shots):
            return False
        draw(widget, result)
        return True


def draw(plot: Any, result: AnalysisResult) -> None:
    data: MeanT = result.data
    curve, = plot.listDataItems()
    curve.setData(data.shots, data.mean_t * 1e3)
    note = f" · {data.skipped} below minimum" if data.skipped else ""
    set_title(plot, f"{result.input.short()} · {len(data.shots)} shots{note}")
```

What each part does:

- **`get_metadata`** names the script. `name` is what the Scripts panel and the plot show,
  `group` the section it is listed under. `analysis_id` is a stable ID that never changes, even
  if you rename the script; bump `version` whenever the output changes. Every result records
  both, with a hash of the script's file.
- **`get_actions`** lists the actions, each a button in the Scripts panel. HeLab passes the
  action's name back to every other method as `action_name`.
- **`parameters`** declares the plot's settings, shown in the Settings panel. A `ParameterSpec`
  gives the key, the title, the kind (`"float"`, `"int"`, `"bool"`, `"choice"` or `"text"`), the
  default, and optionally limits, a unit suffix, a tooltip and a `group` (its section). In
  `compute`, `context.parameters` holds a value for every parameter you declared, checked and
  clamped to its limits.
- **`compute`** does the numerical work and returns anything `render` can draw; a small dataclass
  works well. It reads the data only from `context.view`, a `DatasetView`: `view.shots` maps each
  shot number to its events, an (n, 3) array of T (s after the trigger), X and Y (m), in
  ascending shot order. `view.events(shots)` joins chosen shots into one array.
- **`render`** builds the plot's widget from the result; `result.data` is what `compute`
  returned. The vertical axis shows milliseconds, so `draw` multiplies seconds by 1,000.
- **`update`** (optional) shows a newer result in the plot already drawn. Return `False` to have
  `render` draw it anew instead.

!!! note "Your script isn't an importable module"
    HeLab runs a script's file rather than importing it, so after loading it isn't in
    `sys.modules`: `typing.get_type_hints()` can't resolve a script class's string annotations
    (those `from __future__ import annotations` makes). Dataclasses work either way.
    Helper modules are in `sys.modules`, under a longer name of their folder's own: use `import` or
    `importlib.import_module("calibration")` rather than looking there.

## Give the numbers, not only the plot

The plot is for people in front of HeLab. To let anything else read what your script found (an analysis run
without a window, an AI agent), add `result_outputs`. It gives named columns with their SI units:

```python
from helab.analysis.outputs import Column, PlotHint, ResultTable


def result_outputs(self, action_name, data):
    return [ResultTable("mean_t", (Column("shot", data.shots), Column("mean_t", data.mean_t, "s", "mean arrival time")),
                        meaning="One row per shot", plot=PlotHint("shot", ("mean_t",)))]
```

Beside tables there are images on a grid (`ResultGrid`), interactive figures in
[Plotly's figure format](https://plotly.com/python/figure-structure/) (`ResultFigure`) and any other plain values
under a type name of your own (`ResultValue`). `quickplot` gives its series by itself. See
[outputs](../reference/api/outputs.md).

## Threads and shared data

- **`compute` runs on HeLab's analysis worker thread.** Don't create or touch Qt widgets there,
  and don't read files or watch folders: everything the run needs is in `context`.
- **`render` and `update` run on the GUI thread.** Keep them quick: do the heavy work in
  `compute`.
- **The view's arrays are shared and read-only.** HeLab and other plots use the same arrays, and
  NumPy refuses to write to them. Call `.copy()` on an array before changing it.
- **Let a long run stop.** Call `context.check()` between steps or in long loops: it ends the run
  when the user cancels it. Or test `context.cancelled()` and return early.
- If you choose Matplotlib, use `matplotlib.figure.Figure` and avoid `pyplot`.
- **Errors don't stop HeLab.** If `compute` or `render` raises, the plot says it failed and why
  (a plot already showing a result keeps it, with the error above it); if another method raises,
  HeLab logs it and goes on.

## Choose shots with the shared Shots settings

Adding `SHOT_SPECS` from `helab.analysis.selection` to your parameters gives your plot the same
**Shots** section as HeLab's own plots: all shots, the last N or a range of shot numbers, from a
first shot. `select_shots(context.view, context.parameters)` returns the chosen shot numbers in
ascending order, and HeLab records them as the shots the run used.

## Follow Live

While [Live](live.md) watches a folder, its plots run again on the newest shots. A run is never
cancelled for new data: shots that arrive meanwhile wait, and the next run takes them all. By
default a plot runs again on every new shot. A slow analysis can ask for fewer reruns from
`live_policy`: `LivePolicy(every_shots=5, min_delay=10.0)` reruns once five new shots have come,
and no sooner than 10 s after the last run ended. Each plot's **Live** settings (**Follow Live**,
**Rerun every N new shots**, **Wait after a run**) start from your policy and can change it.

`context.live` is `True` for a rerun that follows Live, so a costly analysis can do less then.
A view can have no shots at all (Live started before the folder's first shot), so make sure
`compute` and `render` handle empty data.

## More in the API reference

The [API for script writers](../reference/api/index.md) documents every hook and helper:

- [the script contract](../reference/api/script.md): `DatasetAnalysis`, `ScriptMetadata` and the
  optional hooks, such as `describe_run` (the plot's source lines), `minimum_size` and
  `parameter_warnings`;
- [the dataset view](../reference/api/dataset-view.md): `DatasetView` and its shot times;
- [outputs](../reference/api/outputs.md): `ResultTable`, `ResultGrid`, `ResultFigure` and `ResultValue`;
- [run context and results](../reference/api/results.md): `AnalysisContext` and `AnalysisResult`;
- [parameters](../reference/api/parameters.md): `ParameterSpec`, including SI units and
  settings that show only under one choice;
- [shot selection](../reference/api/selection.md): the Shots, View range and newest-shot settings;
- [fits](../reference/api/fits.md): the fit helpers HeLab's own plots use.

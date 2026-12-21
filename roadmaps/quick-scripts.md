# Quick Scripts

**Status · 2026-12-21.** A and B are built in Python (`8e845e5`, #15): **Load File…**,
**New Script… (function)** and **New Script… (class)** in the Scripts panel, and the
`quickplot` decorator (`helab/scripts/quick.py`). C remains an idea. The plan below is
kept as written on 2026-12-20.
All three are independent of pack installation. See the [roadmap index](_readme.md).

Today [Load Scripts…](../docs/how-to/write-a-script.md) imports the Python files
directly inside a chosen folder. Local folders already support optional reload on
save. The proposed workflow lets someone try one file alongside unrelated scripts.

## A · Load a single file and edit it live

1. Choose **Load File…** for an existing `.py` file or **New Script…** to save a
   `DatasetAnalysis` template and open it in an editor. Keep folder loading available.
2. Review and trust the selected file before import. Load only that entry point.
   It can import helpers, but HeLab must never scan and execute neighbouring files
   just because they share its directory. Python imports can execute arbitrary code.
3. Run an action against the current tab. No manifest, repository or project is required.
4. Offer reload on save for trusted local development files. Reuse the existing
   import check, wait for current work to finish and rerun affected plots with their
   compatible settings. Show the traceback and label the last working version if an
   edit fails to import. Keep manual reload available.

Try an editor that replaces the file when saving, a changed helper, a syntax error
followed by a fix, and an unrelated sibling file that would fail if imported. Verify
that the sibling never runs. Decide separately whether trust persists across restarts.

## B · Write a small Python function

Offer a second template for an author who wants to compute one series without
writing a class. One possible interface for discussion is shown below.

```python
# As proposed; the built signature is quickplot(title, *, xlabel, ylabel, group, analysis_id, version)
@quickplot("Mean arrival time")
def mean_time(shots):
    return [(shot.id, shot.t_seconds.mean() * 1000) for shot in shots]
```

The template should declare axis labels and units. HeLab supplies the selected
shots, runs the calculation off the GUI thread and draws the returned values.
Reuse the normal analysis runner, error reporting and reload behaviour. Keep the
exact signature, return type and choice of plotting backend open.

Compare A and B on the [bundled example](../docs/getting-started/example.md).
Both should return 100, 120 and 110 ms for shots 1–3 within 0.001 ms. Repeat with
a subset in source and packaged builds.

## Project and result identity

A quick script can be available across tabs. With [one active project per tab](lab-packs/03-optional-packs.md#one-active-project-per-tab),
each plot uses its own project selection and settings even when another tab has
focus at save time. Record the script and helper hashes used by each run. Keep
older results identifiable when the file changes. A useful script can later be
shared with a project or lab or included in a [paper snapshot](lab-packs/07-paper-packs.md).

## C · Interactive workspace (draft only)

Explore a MATLAB-style Python workspace with preloaded `x`, `y`, `t` and `shots`.
Variable lifetime, tab isolation, units and replay of interactive steps remain open.
Running actual MATLAB, Wolfram Language or Julia code is a separate
[language adapter proposal](analysis-job-runner.md#candidate-language-adapters).

# 6 · Validate the standalone example

## Repeatable checks

- Run `pytest tests/test_first_plot.py tests/test_spec_datas.py` with the
  development environment active. The tests cover startup, file selection,
  auto-load off, cache-only mode, the regular plot runner, the ZIP, profile
  import and script failure and recovery. Repeat with `HELAB_SHOW_GUI=1` to
  exercise the native Qt platform.
- Build the manual with and without `HELAB_DOCS_OFFLINE=true`. Compare each
  `getting-started/HeLab-example.zip` with the archive built by
  [the standalone command](04-public-example.md).
- For a local build with the offline manual, run
  `python native/check_example.py PATH_TO_EXECUTABLE` from the active build
  environment. This checks the packaged data, numerical values and script
  import twice. The regular Qt tests exercise the Plot action and inspect
  its results. The frozen probe alone does not show that a window rendered.

Expect counts **12, 24, 18** and mean times **100, 120, 110 ms** to within
0.001 ms. With the shot range 2–3 only the last two times remain. With all
shots and a minimum of 20 events, only shot 2 remains.

## Additional trials

Record each installation and platform separately. These are proposed checks,
with no release commitment.

| Installation | Standalone trial | Optional group trial |
| --- | --- | --- |
| Extracted release | Offline first plot, bundled help, normal quit | Load the documented script, check available imports and reload |
| Tagged Python environment | Confirm tag, run from outside the clone, restart | Check dependencies, update and restore without altering group files |
| Editable source | Confirm checkout path and run the same plot | Change a helper, reload and compare result identity |

Try macOS, Windows and Linux where available. A headless test cannot establish native
window behaviour. Keep a fresh settings and cache directory for each trial, then run
a separate upgrade trial with representative existing preferences.

## Cases worth measuring

- Compare counts and physical units with a known synthetic input, then compare the
  same input with group defaults disabled and with one explicit override.
- Measure first and repeated script imports separately. Include a cold Matplotlib
  font cache, check the GUI probe timeout and verify that the action actually runs.
  A successful folder probe alone does not show that a script registered or plotted.
- Try an unreadable folder, unexpected profile, incompatible script and broken helper.
  Check that built-ins remain usable and the user can recover without losing settings.
- If a pack loader exists, test rejection before trust, path traversal, conflicting
  IDs and interrupted updates. Confirm that a data folder cannot activate code.
- Follow the README on a fresh machine. Verify the versioned help site, version menu
  and offline fallback against the installed release.

## Possible future trials for drafts 3, 5 and 7

- Open the same synthetic shots in two tabs with one project each. Run the same
  [Quick Script](../quick-scripts.md) with shots 2–3 in one and shot 2 in the other.
  Expect 120 and 110 ms in the first plot and only 120 ms in the second. Save an
  edit while the other tab has focus. Check both selections survive reload.
- Clear the first tab’s project and try standalone analysis. Check that the second
  tab is unchanged. Repeat with different profile revisions on suitable raw inputs
  and compare both results after a restart.
- Update the lab profile, then remove the revision a project requested. Check
  whether a user can distinguish a missing dependency from a deliberate change.
- Give a second researcher only the [paper example](07-paper-packs.md) and its
  documented prerequisites. Try a matching run, a changed input and a missing
  helper. Compare the reported differences with what actually changed.

Record OS, build, input and script versions, effective settings, expected and observed
values, timings and any reruns. Label untested cases explicitly. Decide the supported
matrix and release criteria only after reviewing the evidence.

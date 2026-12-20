# Draft 6 · How we might evaluate the ideas

**Proposed checks, no results or release commitments.** Use this matrix to design
small experiments as the other drafts change. Record each combination separately.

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

Record OS, build, input and script versions, effective settings, expected and observed
values, timings and any reruns. Label untested cases explicitly. Decide the supported
matrix and release criteria only after reviewing the evidence.

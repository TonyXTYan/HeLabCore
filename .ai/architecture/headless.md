# Analyses without a window (`helab/headless/`)

`Headless.run(RunRequest(folder, analysis, action, settings))` loads a run, runs one analysis and gives its
numbers with units, its figures, a picture and the record of what was run, with no window and no
`QApplication` in the caller. The [agent server](../../roadmaps/agent-server.md) is its first user; the design,
with the reasons, is there. Two promises: **the window's numbers** and **nothing is changed**.

```text
caller (session.Headless) ── JSON lines ──▶ reader (HeLab's code only)  ── <shot>.npy + run.json ─┐
        │                                                                                         ▼
        └────────────────── JSON lines ──────────────────────────────▶ compute (any script) ◀── the copy
```

| Module | What |
|---|---|
| `session.py` | `Headless`, `Limits`, `RunRequest`, `Outcome`; `Child` (one process: ask, wait, watch time, RAM and disk, end) |
| `settings.py` | `read_run_settings`: the shared settings, read in the caller as the window reads its own, sent as JSON |
| `folder.py` | `read_folder`: the run's data root, inherited constants and TXY list, from the store opened read only |
| `reader.py` | the reading process: `io_ops.loading.load` with the store read only, shots into the private folder |
| `compute.py` | the computing process: `ScriptsManager`, `AnalysisQueue`, outputs, the picture |
| `barrier.py` | what keeps both from changing anything (below); standard library only |
| `lines.py`, `errors.py` | the JSON lines over the standard streams; `HeadlessError` (a code for programs, a sentence for people) |

The frozen app runs them as `HeLab --helab-headless reader|compute CONFIG` (`main.py`, after the script probe).

## The window's numbers

What the window and a headless run share, so they can't drift apart:

- **Loading**: the same `load`, with `cache_options["reading"]`: `CacheStore(reading=True)` opens the database
  `mode=ro` (it never makes, migrates or repairs a store; a missing or older one is an error), no save guard
  is taken, and `helab_txy.find` reads the converted-TXY index with `provenance.read_shots_only`, marking
  nothing as used. Convert on read works as in the window; what it converts isn't kept.
- **The TXY choice**: `utils/txy_choice.load_options`, which `FolderCache.with_txy` calls too.
- **Constants**: Settings' lab values and the folder's, nearest folder up to the data root first. The store must
  know the marker's UUID at that place, or the run stops.
- **Settings of the analysis**: `parameters.checked` is strict (an unknown name, a wrong type or choice is an
  error; a clamped number is noted), then the runner's own `effective`.
- **Always a new plot's first run**: a plot that kept a box from its earlier runs, or whose first run filled boxes in
  (an order's spacing), has other settings. The answer's `settings` are what was used.

A setting, constant or TXY list that is there but can't be read stops the run and says which. It never falls back
to a default: a wrong fall distance gives a plausible wrong velocity.

**Result ID** (`result_cache.result_id`, 12 hex): the analysis and its file, settings in use, shots with sizes and
dates, constants, environment. **Numbers SHA-256** (`outputs.digest`): the outputs at full precision. Plot info shows both
while it is open (`AnalysisInstance._identity_line`), so a person can check a headless result by eye.
`tests/test_headless_parity.py` compares every bundled analysis with the real main window.

## Outputs (`helab/analysis/outputs.py`)

An analysis's `compute` returns whatever suits its plot. `result_outputs.outputs_of` turns it into plain, checked
pieces: `ResultTable` (columns with SI units and meanings), `ResultGrid`, `ResultFigure` (Plotly's figure JSON, no
Plotly import) and `ResultValue` (any JSON under a type name of its own). Bundled analyses are described in
`bundled_outputs.py`, outside their files, whose SHA-256 keys saved results. A user's script defines
`result_outputs(action_name, data)`; `quickplot` gives its series. Figures are drawn from the tables when a script gives none
(`PlotHint`). A new bundled analysis gets a row in `OUTPUTS` (a test counts them).

The picture is the script's own drawing, offscreen. Where the first library is Plotly, Matplotlib draws it (Plotly
needs a local web server); a plot only Plotly can draw gives a note instead.

## Nothing is changed

1. The reader runs no script. The compute process runs any, on the copy, and is told the run's name, never its place.
2. Both have a private environment (`private_environment`): HeLab's folders, settings, home and temp folder are in the
   session's own folder. Without it, importing `helab.utils.constants` would make and move folders. The compute
   process also gets none of the caller's variables but a short list, so no keys or tokens.
3. The operating system refuses writes outside (`close_in`, `wrapped`), and the audit hook (`install_guard`) says so in
   words for what goes through Python:

| System | How | Not covered |
|---|---|---|
| Linux 6.2+ (x86-64, ARM64) | Landlock and a seccomp filter (`call_filter`: no new process, socket, `io_uring`, shared memory or keys; nothing done to another process, limits and signals through `fcntl` included; no change of a file's mode, dates or attributes), set by the process on itself before any thread or NumPy import | what can be seen of a file without reading it: that it is there, its size and dates; the names of connected drives |
| macOS | started through `sandbox-exec` with a profile (`sandbox_profile`; only the services in `_MAC_SERVICES`: others start programs or write preferences for whoever asks) | the same; lowering another program's priority, which slows it |
| Windows | low integrity level and a one-process job | reads and the network; a network drive's server decides about writes |

A compute process reads the software alone, by a list of what is allowed (`readable_here`), never of what isn't: Python's own
`lib` and packages, HeLab, the system's libraries, fonts and time zones, a few files of `/etc` by name. Not the rest of `/etc`,
`/usr`, `/opt`, `/Library` or any drive, nor another program's environment. A library that needs one more file gets that file on the
list. `test_a_script_reads_nothing_but_the_run_and_the_software` plants files in all these places (most of them on GitHub's
computers only).

The reader (HeLab's code alone) has no such level on Windows, only the job: a low process writes to every folder marked low,
and the reader needs the disk cache's, which can hold the only copy of an archived run's raw pulses. `usual_label` gives a
cache folder its usual level back (a trial version had marked it) before the first process starts.

- The reader may write beside the databases it reads, because SQLite may make a `-shm` there; the hook still refuses Python's own
  writes there.
- Without the system's barrier (an old Linux), a script folder doesn't run (`need_barrier`), bundled analyses do.
- What a script leaves is data: read after its process has ended, without pickle, up to a size, and never through a
  link, which could stand for a file only the caller may read. An array's header must fit the bytes that follow it and the table
  or grid it belongs to, and figures are refused by what they would take in RAM (`_arrays`, `_fits`, `MAX_READ_BYTES`).
- A script folder gets a compute process of its own, ended after the run; bundled runs share one. Each gets a new
  folder that `mkdir` makes: a script could have put a link in the last one's place.
- Limits: time, silence while loading, RAM (HeLab's stop for analyses, Settings › Cache), disk (`MAX_LEFT_BYTES`).

While its processes live, a session holds a normal instance lock, so the cache folder isn't moved under it
(`cache_locks.startup`) and nothing starts during an update. Its folder is `<temp>/headless/<pid>-<8 hex>`, removed at
`close` or, after a crash, by the next session once that PID is gone (`remove_left`).

## Plugins (`helab/plugins/`)

A plugin is an installed distribution with an entry point in the group `helab.plugins`, pointing at a `Plugin`
(`api.py`: ID, title, `main(arguments, host)`, the `PLUGIN_API` it was written for). `main.py` gives `helab <word> …` to
`registry.run` when `word` is an installed plugin's ID, after `convert` and `cache`; any other word starts the app, as before.

- `registry.installed` reads package metadata and imports nothing. The window (Settings › Plugins, `views/PluginsTab.py`) uses
  only that, so no plugin code runs in it.
- On is `<id>@<package>` in `plugins_enabled`: another package that takes the ID later is off. An ID two packages claim, one
  of HeLab's own words (`RESERVED`) or a malformed one never runs.
- A failure (import, wrong type, another `PLUGIN_API`, an exception) is one line on standard error, exit code 1, a traceback in
  the log and `<app folder>/plugins/<id>.error.txt`, which Settings shows and the next good run removes. Nothing goes to standard
  output, which a plugin may need for a protocol.
- The updater keeps HeLab's own extras: `INSPECT` names an extra when all its requirements are in the old venv, and `build_venv`
  installs `-e .[<extra>]` with `requirements-<extra>.lock`. A change of that lock alone rebuilds only a venv that has the extra.

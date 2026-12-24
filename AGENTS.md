# HeLab Agent Notes

HeLab (Helium Experiment Lab Analysis Board) is a PyQt6 desktop app for real-time analysis of a
helium BEC experiment's delay-line-detector data. It browses data folders, loads and caches TXY
files, follows new shots live and runs pluggable analysis scripts as interactive plots.

`TonyXTYan/HeLabCore` (this repository) is where HeLab is developed and released, and the only
repository the in-app updater takes updates from (`helab/updates/github.py`'s `REPOSITORIES`).

**This file holds the rules every change follows, plus a map**, for people and coding agents
alike (`CLAUDE.md` points here). The detail of each area is in
[`.ai/architecture/`](.ai/architecture/README.md). Keep this file under 30 KB: some agents read
only its first 32 KiB. A new feature adds at most a line here (an invariant, or a pointer); its
mechanics go in its architecture file.

The design notes in `.ai/architecture/` and `roadmaps/` were written while HeLab was developed
and still cite internal item IDs (`Q12.3`, `A9.1`, `M58.1`), session notes (`sessions/…`), memory notes
(`.ai/memory/…`), TODO lists and commit hashes or `agent/` branches from before this repository's
history began; none of those is in this repository. Read them as labels; the text around them
carries the decision.

## Contributing

- **Branches and PRs.** Work on a branch and open a pull request into `main` (no `dev/v<version>` branches
  are in use; a release is a PR that bumps `helab/_version.py`). CI must be green on macOS, Windows and Ubuntu before merging.
- **Commit messages:** a concise subject and a body that says what changed, why, and how it was
  checked, separated by a blank line.
- **Tests and types first.** Run the suite and the type checks below before asking for review; a
  test that passes only on a retry (`RERUN`) is a bug to explain, not noise.
- **Where things go:**

| What | Where |
|---|---|
| A feature or plan | [`roadmaps/_readme.md`](roadmaps/_readme.md), with a plan in `roadmaps/<feature>.md` |
| A bug, gap or flaky test | [`roadmaps/known-issues.md`](roadmaps/known-issues.md) or a GitHub issue |
| How an area works (names, mechanics, behaviour) | [`.ai/architecture/<area>.md`](.ai/architecture/README.md) |
| A rule every change must follow | this file |
| Scratch | `.ai/temp/`, `.ai/local/` (gitignored) |

## Setup and commands

Python 3.11 to 3.14 are supported (`pyproject.toml`, which holds the package's details; `setup.py` repeats `>=3.11` for installed updaters). 3.13 is the default: the release is built
with it. One `requirements.lock`, compiled for 3.11 (`--universal`), serves all four; it pins NumPy,
SciPy and contourpy separately for 3.11 (their last 3.11 releases) and nothing else differs. 3.11 has
no `sqlite3.Connection.setconfig`, so store reads there use `mode=ro` (`helab/utils/sqlite_read.py`). Use uv, as in the README's "Install from source":

```bash
uv python install 3.13
uv venv --seed --python 3.13 venv && source venv/bin/activate   # Windows: venv\Scripts\activate
uv pip install -r requirements.lock -e .   # pinned; requirements.txt lists direct deps (README: updating dependencies)
```

`venv/` may be a symlink to `venv.nosync/` (out of iCloud sync on macOS); both are gitignored.
Tests that need real detector data (`tests_sample_data/`, `HELAB_TESTDATA`) skip without it
(README, "Testing").

```bash
helab                          # or: python -m helab   (macOS venv/bin/helab, Windows venv\Scripts\helab.exe)
helab convert --watch FOLDER [--once] [--output temp|cache|beside|cache-forced|beside-forced]   # headless TXY converter
helab cache dump FILE.hlb | export FILE.hlb|--folder FOLDER --to npz|mat|csv   # read only
pytest -n 12 --reruns 5 --reruns-delay 1   # full suite; at most the machine's cores (CI: -n 4)
pytest tests/test_foo.py       # one file
mypy helab/ --strict && mypy tests --strict && pyright helab tests   # helab_agent too where its extra is installed
mypy helab/ --strict --platform win32 && pyright --pythonplatform Windows helab tests   # as on Windows
python native/build.py                    # optional: the cython converter backend (C compiler)
pyinstaller HeLab.spec --clean -y          # HeLab.app on macOS (bundle ID au.edu.anu.he-bec-lab)
uv pip install -r requirements-docs.lock && ruff check && mkdocs build --strict -d .ai/temp/site   # the manual (developer only; preview: mkdocs serve)
```

Pass pyright explicit paths: bare `pyright` also scans `dist/` and anything else in the checkout.
`helab/scripts/legacy_plotly/` is excluded from type checks. Windows: if pytest crashes in
cleanup with `WinError 5` on `pytest-current`, give each concurrent run its own
`--basetemp=.ai/temp/pytest-<name>`. Logs: `<app folder>/logs/helab-<pid>.log` (macOS
`~/Library/Caches/HeLab/logs/`, Windows `%LOCALAPPDATA%\HeLab\logs\`; Help › Show log folder).

## Tests and typing (rules)

- **Tests never touch real data** (Tony, 2026-10-20). Conftest sets `HELAB_TEST_SOURCE_GUARD`,
  under which helpers refuse any source path on a mount, share, cloud folder or
  `constants.DEV_POTENTIAL_DATA_PATHS` outside the temp folder and this checkout; the refusal
  fails the test. A test of mounts uses paths that don't exist.
- **Never import helab before pytest has loaded `tests/conftest.py`**: `helab.utils.constants`
  reads the cache, temp and app folder overrides (`HELAB_DIR_*_OVERRIDE`,
  `HELAB_APP_DIR_OVERRIDE`) once at import, and conftest refuses to run otherwise. A script
  that imports helab outside pytest sets those three variables first.
- Never run `-n` without `--reruns` and `--reruns-delay`. **Report every test that needed a
  RERUN**, quoting the summary's "rerun reasons", rather than calling the run clean, and list it
  in known-issues until its cause is found.
- Strict typing everywhere. `tests/test_typing.py` runs mypy (strict and not) and pyright inside
  pytest, so a type error fails the suite.
- Tests named `*.disabled` are skipped on purpose; find out why before reviving one.
- Tests must not create native settings stores (conftest gives each test its own ini through
  `app_settings()`), and must not leave a `QWebEngineView` alive.
- **Done means:** the touched tests and the type checks pass for a small change; the full
  parallel suite plus the three type checks pass before a handoff, a landing or a push, with
  any RERUN reported.
- CI runs the suite on each OS as three jobs, "Tests (1/3)", "Tests (2/3)" and "Tests (3/3)"
  (`--test-group`), beside a "Converter backends" job (the converter tests with cython built); read
  every job.
- Seams, fixtures and harness details (read gates, I/O traces, `store_free`, `no_source_io`,
  offline tests, CI timeouts): [testing](.ai/architecture/testing.md).

## Codebase rules (invariants)

Each rule names the area file with the detail.

**I/O and threads** ([io-and-browsing](.ai/architecture/io-and-browsing.md)):
- The GUI process never touches source folders or the disk cache store. Source-folder and store
  work runs in isolated `helab/io_helper.py` processes (operation modules in `helab/io_ops/`),
  started by `IOService` (`helab/utils/io_service.py`), or in the headless `helab convert`
  process, or in a headless run's reader ([headless](.ai/architecture/headless.md)). The GUI has no worker pools besides the one analysis worker thread (`AnalysisRunner`,
  no source I/O) and the short startup log tidy.
- HeLab writes nothing into source folders except the user's `.helab-root` markers and, where
  the user turns it on per folder or asks for it on the command line (Q12.4: a typed command overrides the folder's setting), converted
  `d_txy_helab_<tag>_<N>.txt` (`<tag>` the profile's, Q18.4; temporary name, then rename; Q9.7,
  Q18.6). Never modify raw `d*.txt` or an existing TXY. Copy to… (Tony, 2026-12-23) writes only a new
  folder the user named, through its own staging folder beside it, and never replaces anything
  ([archives](.ai/architecture/archives.md)).
- Rendering never reads disk or submits I/O: models, badges, tooltips and summaries read memory
  only (`SnapshotFileSystemModel`).
- Never let the GUI thread wait on cancellation, deadlines or a helper. Queues and concurrency
  stay bounded and requests deduplicated. A shared job leaves `FolderCache.jobs` as its answer is
  delivered (`loaded`, `live_unchanged`, `ANSWERS`), never only at `done`: a request joined after
  the answer would wait for good.
- No dialog, box or menu is `exec()`ed inside a delivery (IOService's `_tick`, a plot's run end):
  code a result reaches opens it through `gui_delivery.outside` (conftest's `no_modal_in_delivery`).
  Local folders and files open with `file_manager.show` (detached), never `QDesktopServices.openUrl`.
  A call that can block in `helab/views` or `helab/models` is listed, with its reason, in
  `tests/data/gui_thread_allowed.txt` (`tests/test_gui_thread_calls.py`).
- A helper holds its slot **until its exit is confirmed** by the reaper's exit flag; never free
  a slot on message delivery. A retry never runs beside the attempt it replaces.
- Timeouts measure time **without progress** (helpers send heartbeats).
- Files still being written (modified within the settle time: Settings › General, default 5 s,
  2–60 s, sent with every request as `settle_seconds`; dated in the future; or changing while read)
  are never read, cached, fingerprinted or counted in signatures.
- Every automatic status scan goes through `FolderCache.submit`, which honours the scan-failure
  flag; only a fresh successful scan clears it.
- `helab/io_ops/` never imports `helab.io_helper` (it runs as `__main__`). A name tests patch is
  called as `module.name` from other modules, never imported by value (list in the area file).
- Helper events are the typed contract in `helab/io_ops/events.py` (standard library only);
  add a kind there, and `tests/test_helper_events.py` checks both sides.
- The frozen helper entry points in `helab/main.py` (`--helab-io-helper`, `--helab-script-probe`, then `--helab-headless`;
  after `freeze_support()`, before the `convert` dispatch) run before imports that start GUI services,
  caches or Dash; neither imports them.
- One HeLab app per computer: `main()` takes `running.lock` in the app folder
  (`cache_locks.take_running`) before anything opens; a second start says so and exits 1 (Q39.1,
  A39.3; [app-runtime](.ai/architecture/app-runtime-and-ui.md)). `helab convert` doesn't take it.
- While HeLab's updater holds `update.lock`, nothing of HeLab starts but the start it makes
  (`cache_locks.update_in_progress`; the app and `helab convert` take their own lock first;
  [release-and-ci](.ai/architecture/release-and-ci.md)).

**The disk cache** ([cache-store](.ai/architecture/cache-store.md),
[data-roots](.ai/architecture/data-roots.md)):
- Only helpers, `helab convert` (a headless process without the GUI) and, read only, `helab cache` and
  a headless run's reader open the store (`DIR_CACHES/store-v4`, `CacheStore`; store-v3 only through `LegacyStore`, read only, and
  only under the hidden `store_v4=false` fallback as the live store); the GUI sends
  `store_options()` with each request. A read answers found / missing / error, and an error is
  never "nothing saved".
- Disk caching needs a data root (a hidden `.helab-root` at or above the folder; keys
  `root://<uuid>/<relative>`). Without one the folder is RAM only, with no fallback to path keys.
- Every store write checks the save guard its job took when it started (generations, epochs,
  `job_seq`), so a running save can't bring back removed data or overwrite newer data.
- A table or column added within `store-v3` or `store-v4` is added to older stores by
  `cache_store._migrate` (store-v4: `store_v4.migrate`) on every writable open, never only in
  `SCHEMA`.
- **HeLab never removes the user's data, cached datasets, records, folder flags, constants or
  presets without asking.** Housekeeping is the exception, and only what is listed here:
  - the sweep deletes retired dataset and layer files, and what a save that never finished left (`tmp-` files, and
    files still with their `unsaved-` mark; store-v4's `raw/` and `txy/` too) once over an hour old. Any other file no row
    names stays: its row may be what was lost. A store whose records are missing, empty or damaged is renamed whole
    to `store-v<N>.kept-<date>-<time>-<4 hex>` (`store_aside`), which HeLab never removes;
  - pending saves and results expire after `PENDING_MAX_AGE` (1 h);
  - startup deletes the old diskcache folders and log files beyond the kept count;
  - session-only lists drop their oldest entries;
  - an update that rebuilt the venv deletes the venv kept before the previous one
    (`<venv>.previous-<UTC>`) once the new version has started (`updater.DELETE_OLDER_VENV`, Q68.8); the
    updater's own `venv.new`/`venv.failed`/`pycache-<token>`, a pip update's `source-<token>.git` and
    requirement files, and at start its copies, requests, marks and those leftovers over an hour old and update
    logs beyond 20 (`launch.tidy`);
  - the RAM budget evicts datasets and releases plots (never closes them);
  - a beside conversion deletes its own leftover temporary TXY in that source folder, names
    matching exactly `io_ops.convert.partial()` (`.d_txy_helab_<tag>_<N>.txt.<16 hex>.partial`),
    regular files over an hour old, never through a link (Q12.7, Q18.6);
  - resuming or discarding a folder copy deletes only inside that copy's own staging folder
    (`.<name>.helab-moving` holding its `.helab-move-<id>` mark; `io_ops.transfer.owned`);
  - every conversion with shots to convert deletes, by the same rules, its own leftovers in
    HeLab's `converted-txy/` folder (under the cache or temp folder): `io_ops.convert.own_partial()`
    (the TXY's temporaries, and those old builds gave their JSON records and `folder.json`). The
    index's `-wal`/`-shm` are SQLite's; an index set aside (`index-{damaged,newer}-<UTC>-<8 hex>.sqlite`)
    is never removed by housekeeping (Settings › Cache's Clear removes damaged ones, never a newer
    HeLab's);
  - a headless session removes its own temporary folder, `<temp>/headless/<pid>-<8 hex>`, and those of sessions whose
    process is gone.

  Any other removal is the user's choice, asked first, and sends `removed` (Q3.3).
- Read the cache folder with `cache_dir()`, never `DIR_CACHES`: it can move while HeLab runs.
- HeLab's converted-TXY provenance is one SQLite file per base (`converted-txy/index.sqlite`),
  opened only by helpers and `helab convert`; its row goes in before the TXY's rename; missing or
  damaged, shots only convert again (Q26.2).
- Byte sizes go through `number_format.byte_size(n, kind)` (`kind` "disk" or "ram", required):
  disk sizes and rates SI (kB/MB/GB) on macOS and Linux and KiB/MiB/GiB on Windows, RAM in GiB
  everywhere (Q26.1).

**Settings** ([settings](.ai/architecture/settings.md)): open QSettings only through
`app_settings()` (helpers: `cache_setting.open_settings`). Every key HeLab reads is a row in
`helab/utils/settings_defaults.py`, read through `read_setting`. Read numbers untyped (PyQt's
`type=int` is 32-bit). The `store_v4` row is on from v0.0.8 (landed before the PR, Tony 2026-11-03); off is a hidden fallback to
store-v3, planned for one release (Q50.14) and still present in v0.0.10a1.

**Analysis and plots** ([plots-and-scripts](.ai/architecture/plots-and-scripts.md),
[dld-analyses](.ai/architecture/dld-analyses.md)):
- The script contract (`helab/scripts/base.py`) and the Qt-free analysis modules import no Qt,
  plotting library or `helab.utils.constants` (`PURE` in `tests/test_headless_imports.py`; a new
  `helab/analysis` module is listed there as pure or Qt).
- Datasets share read-only NumPy arrays; analysis code that changes an array calls `.copy()`.
- Basic plots v1's plot files (`helab/scripts/standard/`) stay byte for byte: their SHA-256 keys saved
  results (`tests/test_basic_plots_v2_v1_frozen.py`); changes go to v2 (`helab/scripts/standard_v2/`).
- `compute` runs on the worker thread, `render` and `update` on the GUI thread. A hook that
  raises is logged and HeLab goes on.
- MATLAB and Wolfram files run only on explicit request in the external script window. Never auto-run them on save or Live.
- A reload of the user's scripts never runs while a `compute` of them is queued or running
  (`AnalysisRunner.in_flight`), and never touches HeLab's bundled analyses or installed modules.
- Each user script folder's modules import under a package of the folder's own, never from `sys.path` or under a
  bare name, so folders' helpers can't clash (`helab/scripts/folders.py`).
- A user script folder is test-imported in a separate process before each import (`helab.scripts.probe`,
  `script_tree.FolderProbes`, Q49.3 (b)); the real import stays on the GUI thread.
- Saved results are NumPy arrays plus JSON (`result_codec`), never a pickle.
- Matplotlib uses `matplotlib.figure.Figure`, never `pyplot`. A PyQtGraph log axis takes
  `PlotDataItem`s. Avoid PyVista and VisPy.
- The DLD port shows T in ms and X/Y in mm with "," grouping whatever the locale; Basic plots v1
  keeps s and m with SI prefixes. Never rotate XY (one exception: Plane projections' custom planes, Tony 2026-11-10).
- The script-facing API's public names have Google-style docstrings: ruff's D1 checks the modules
  `ruff.toml` lists (`ruff check`, CI's Docs job), and a module the manual's API reference renders is
  added there. Docstrings are public text: no person's name, internal ID or `.ai/`/`roadmaps/` path.

**Headless runs** ([headless](.ai/architecture/headless.md)): `helab/headless/` gives the window's numbers
(`tests/test_headless_parity.py`) and changes nothing: scripts run in the compute process only, on a copy, closed in by
the operating system; a setting or constant that can't be read stops the run, never a default in its place.
What the window and a headless run both need is one shared function, never two. A new bundled analysis describes its
outputs with SI units in `helab/analysis/bundled_outputs.py`, not in its file (saved results are keyed by its SHA-256).

**Plugins** ([headless](.ai/architecture/headless.md#plugins-helabplugins)): found by package metadata only; no plugin
code is ever imported in the window's process; off until the person turns them on, by ID and package.

**Agent server** ([headless](.ai/architecture/headless.md#agent-server-helab_agent)): `helab_agent/` imports only
`helab.headless` and `helab.plugins`. What agents may read (`headless/access.py`) is written by the window alone; no reply
holds a path; a tool never writes but in the plugin's own folder. Here MCP means microchannel plate: say "the protocol".

**The converter** ([converter](.ai/architecture/converter.md)): `helab/convert/` is Qt-free (its
modules are listed by hand in `PURE`; a new one is added there). Every converter backend gives
`reference`'s output byte for byte (the cases in `tests/data/convert/`, and the real sample set
in `tests_sample_data/` when it is present). Fixtures compared byte for byte sit under a
`.gitattributes` `* -text`, or Windows CI's autocrlf rewrites them
([testing](.ai/architecture/testing.md)). A TXY choice is a priority list (`txy_sources`); a list
that is one of the four modes keeps that mode's saved form and identity exactly.

**UI** ([app-runtime-and-ui](.ai/architecture/app-runtime-and-ui.md)): keep Qt's normal
main-window resize and repaint handling (no `setUpdatesEnabled(False)` on the window).
Navigation stays available during I/O. No vertical padding around panel blocks; status rows are
one line, with detail in tooltips. Every interactive control has an accessible name and a stable ID
(`helab/utils/accessible.py`, `identify`; test-enforced: `tests/test_accessible_names.py`). Never
connect a lambda (or `partial`) that captures its sender when Qt made the sender (`findChildren`,
`tabBar()`, `widgetForAction`): a garbage collection empties it; use a bound slot and `sender()`.
Never connect a Python callable (lambda, function, `partial`) to a Qt object's `destroyed`: cleanup
that needs Python uses `weakref.finalize` (`tests/test_destroyed_connections.py`).

**Versions and releases** ([release-and-ci](.ai/architecture/release-and-ci.md)):
- `helab/_version.py` is the only version source (PEP 440, no `v`).
- Never generate `_build_info.json` in the source package.
- The version bump goes on the PR branch.
- Never modify a published release or move a tag.
- HeLab never changes its own code while it or a helper runs: only the updater
  (`helab/updates/updater.py`, a standard-library copy run by the base Python) changes a checkout or a pip
  install's venv, after
  HeLab, its helpers and its locks are gone; never from an SSH or elevated session.

## Code map

| Package / module | What | Detail |
|---|---|---|
| `helab/main.py`, `helab/__main__.py`, `helab/entry.py` | entry; frozen helper dispatch first; `entry.main` is what the installed `helab` runs | [release-and-ci](.ai/architecture/release-and-ci.md) |
| `helab/io_helper.py`, `helab/io_ops/` | helper process: browse, scanning, loading, save_held, live, convert (`helab_txy`: HeLab's TXY in loads; `txy_cache`: a load's disk cache, store-v3's dataset or store-v4's views and TXY layers, and store-v4's convert on read), raw_fill (caching v2), icons, markers, admin, results, listings, trace_check; `infra`, `stores`, `fingerprints`, `metadata`, `summary`, `identity`, `events` | [io-and-browsing](.ai/architecture/io-and-browsing.md) |
| `helab/archive/`, `helab/io_ops/transfer.py`; `helab/views/folder_copies.py`, `CopiesWindow.py` | copying run folders: the index (SHA-256), reading back from the disk, task records; the helper's staged copy; the app's copies, Copy to… and Window › Copies | [archives](.ai/architecture/archives.md) |
| `helab/updates/` | update check, the updater (`updater.py`, standard library only), checkout and pip installs (`install.py`), `github.py`'s `REPOSITORIES` | [release-and-ci](.ai/architecture/release-and-ci.md) |
| `helab/convert_cli.py`, `helab/cache_cli.py` | `helab convert --watch` (headless converter); `helab cache dump\|export` (caching v2's `.hlb` files and TXY layers, read only; [format](docs/hlb-format.md)) | [converter](.ai/architecture/converter.md), [cache-store](.ai/architecture/cache-store.md) |
| `helab/utils/io_service.py` | `IOService`: lanes, slots, pausing, offline gate | [io-and-browsing](.ai/architecture/io-and-browsing.md) |
| `helab/utils/folder_cache.py` | `FolderCache`: session memory, jobs, RAM budget, presets and results state, store identity | [cache-store](.ai/architecture/cache-store.md) |
| `helab/utils/cache_store.py`, `cache_paths.py`, `data_roots.py`, `cache_move.py`; `store_v4.py`, `legacy_store.py`, `hlb.py` | the store, location keys, markers, cache-folder move; store-v4 (on from v0.0.8; `store_v4=false` falls back to store-v3; planned for one release, still present in v0.0.10a1), store-v3 read only, the `.hlb` container | [cache-store](.ai/architecture/cache-store.md), [data-roots](.ai/architecture/data-roots.md) |
| `helab/utils/file_kinds.py` | `FILE_KINDS`: raw `d<N>.txt`, TXY `d_txy_forc<N>.txt`, HeLab's `d_txy_helab_<tag>_<N>.txt` (a new format is a new entry) | [cache-store](.ai/architecture/cache-store.md) |
| `helab/models/SnapshotFileSystemModel.py` | the tree model (memory only) | [app-runtime-and-ui](.ai/architecture/app-runtime-and-ui.md) |
| `helab/views/` | main window, `FolderExplorer` and `explorer_live.py` (Live, auto-convert), `explorer_convert.py` (conversions from Folder details and Convert this folder…, the converter's share and Q38.1 questions), `txy_list.py` (the TXY list editor), `live_launch.py` (one launch folder), `ActivityWindow.py` (Window › Activity: every task, its history and actions; model `helab/utils/activity.py`), `FolderInfoWindow.py` (File › Folder info…: one folder's cache, results, flags and choices; model `helab/utils/folder_info.py`), Folder details, Settings tabs (`ConverterTab.py`: TXY converter), dialogs | [app-runtime-and-ui](.ai/architecture/app-runtime-and-ui.md), [live](.ai/architecture/live.md), [converter](.ai/architecture/converter.md) |
| `helab/views/plots/` | `PlotWorkspace`, docks, settings panel, presets, arrangements, cached results, each plot's TXY row (`txy_source.py`) | [plots-and-scripts](.ai/architecture/plots-and-scripts.md) |
| `helab/analysis/` | analysis core, mostly Qt-free (`QT` in `tests/test_headless_imports.py` lists the rest): `DatasetView`, runner, parameters, selection, fits and other numerics, presets, result cache | [plots-and-scripts](.ai/architecture/plots-and-scripts.md), [dld-analyses](.ai/architecture/dld-analyses.md) |
| `helab/headless/` | analyses without a window: the session, the reader and compute processes, the barrier | [headless](.ai/architecture/headless.md) |
| `helab/plugins/` | installed packages that add a command (`helab <id>`): finding, turning on, running | [headless](.ai/architecture/headless.md#plugins-helabplugins) |
| `helab_agent/` | `helab agent`: lets an AI agent on this computer analyse allowed runs (extra `agent`) | [headless](.ai/architecture/headless.md#agent-server-helab_agent) |
| `helab/convert/`, `native/` | the TXY converter (Qt-free): `raw`, `profile`, `reconstruct` and `backends/` (numpy the default; cython ships; reference; rust, numba, mlx for developers only, A9.1), `txy`, `fastio`, `split`, `pipeline`, `provenance` (the converted-TXY index), `raw_layer` and `txy_layer` (caching v2: raw pulses; TXY segments, `.hlb` kind `txy`), `user_profiles`, built-in profiles as JSON; harness `samples`, `check`, `timing` (their `dev/txy/` driver scripts are not in this repository); compiled backends' sources in `native/`; TXY sources' four modes `helab/utils/txy_sources.py` | [converter](.ai/architecture/converter.md) |
| `helab/scripts/standard/`, `standard_v2/`, `helab/scripts/dld/` | Basic Plots v1 (pinned) and v2; the DLD Front Panel Port | [plots-and-scripts](.ai/architecture/plots-and-scripts.md), [dld-analyses](.ai/architecture/dld-analyses.md) |
| `helab/utils/settings_store.py`, `settings_defaults.py`, `lab_parameters.py` | settings | [settings](.ai/architecture/settings.md) |
| `helab/utils/app_log.py`, `gui_watchdog.py`, `events.py`, `dash_server.py` | logging, stall dumps, notifications, the Plotly server | [app-runtime-and-ui](.ai/architecture/app-runtime-and-ui.md), [plots-and-scripts](.ai/architecture/plots-and-scripts.md) |
| `docs/`, `mkdocs.yml`; `helab/utils/user_manual.py` | the user manual (MkDocs Material, API reference by mkdocstrings); Help › User manual's targets | [release-and-ci](.ai/architecture/release-and-ci.md), [plots-and-scripts](.ai/architecture/plots-and-scripts.md), [app-runtime-and-ui](.ai/architecture/app-runtime-and-ui.md) |
| `tests/conftest.py` | isolation: data guard, private store, settings, folders | [testing](.ai/architecture/testing.md) |
| `.github/workflows/` | CI: 3.13 on macOS, Windows, Ubuntu; 3.11, 3.12 and 3.14 too on PRs (required) | [release-and-ci](.ai/architecture/release-and-ci.md) |

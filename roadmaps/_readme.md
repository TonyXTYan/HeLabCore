# HeLab Roadmap

The product overview, priority list and index of the feature plans in this folder.
Horizons describe sequencing, not promised dates. Feature scope and implementation
details remain drafts until resolved during design.

See [known issues](known-issues.md) for problems and workarounds. Older entries refer
to session records and manual checklists from before the split. Those files are outside
this repository.

How to use it:

- Add new items under the right heading with the date added (YYYY-MM-DD).
- When an item is done, tick it and add the commit hash, then move ticked items
  to **Done** at the next tidy-up.
- Keep each item to one or two lines; link substantial features to a document
  in this folder. Keep priority/completion here rather than duplicating task lists.

## Ideas under discussion

- 2026-12-23 · [Agent server, the first plugin](agent-server.md): headless runs with the window's numbers, a
  one-command plugin interface, and a local server for AI agents that can write its own scripts. Agreed; being
  built in four pull requests.
- 2026-12-21 · [Run archives](archives.md): index a run, pack it into zip in the app, copy or move it
  to archive drives with verification, point to it, and read zip, tar, 7z, ISO, rar and DMG as folders.
  Building since 2026-12-23 ([status](archives.md#status)).
- 2026-12-21 · [Large runs](large-runs.md): runs bigger than RAM, a lazy shot store and analyses that
  declare per-shot, chunked or in-memory. Design only, for Tony's review.
- 2026-12-21 · [Versioning and the first lab release](v1.0.0/README.md)
  — draft X.Y.Z convention, `0.1.0` as the first stable release (Tony, 2026-12-22), a possible path to
  1.0.0 and [packaged update trials](v1.0.0/lab-trials.md).
- 2026-12-20 · [Standalone use and optional lab, project and paper packs](lab-packs/README.md)
  — 2, 4 and 6 in progress. Draft 3 uses one optional project per tab. 5 and 7 remain drafts.
- 2026-12-20 · [Other analysis languages](analysis-job-runner.md#candidate-language-adapters)
  — manual MATLAB and Wolfram Language trial in progress. Julia and other adapters remain drafts.

## Historical planning for v0.0.9

v0.0.8a1 went to `main` by PR on 2026-11-04 (pre-HeLabCore PR #11, squash `a0c7f5c`, tag `v0.0.8a1`), the first
release with zips; Tony published it the same day as a full GitHub release, not a pre-release, on purpose (GitHub's
"Latest"; A59.2), and its manual was published with that release. Its open checks are
below, not waited for. Work for v0.0.9 branched from `dev/v0.0.9` (agents: `agent/<task>`,
[workflow](agent-workflow.md)) and landed back there; `dev/v0.0.9` went to `main` by PR, with the version bump on
that branch. Since v0.0.9a1 no `dev/v*` branch is in use: work branches from `main` and returns to it by PR.

**Set for v0.0.9 (items still open were not done in v0.0.9a1 or v0.0.10a1):**

- [ ] The store-v3 fallback ends ([caching v2](caching-v2.md#stages-each-needs-tonys-go)). V-3 happens by itself
  (`LEGACY_READ_UNTIL = (0, 0, 9)` in `helab/utils/cache_store.py`); V-2 and SO-1 are still open in v0.0.10a1. V-2's hidden
  `store_v4=false` fallback is removed (Q50.14); `LEGACY_READ_UNTIL` 0.0.9 stops store-v3 reads, so it is
  neither read, counted nor asked about (V-3, Q50.15); Settings › Cache's Older cache (store-v3) row offers only
  Clear… (SO-1), beside Make room's Clear old stores….
- [ ] Zensical for the manual (A58.1, Q56.1 (b)): once its versioning is native or mike's Zensical fork is on PyPI,
  before Material for MkDocs' end of life (2027-05-05).
- [x] Release notes that link their tags, with a Full Changelog link and GitHub's generated notes (A59.1), and the
  no-stable front page reworded to name the newest pre-release as the latest download (A59.2 (b), Tony
  2026-11-04), before v0.0.9's PR. Done by Quick Fixes 10, landed `20dd672` (CI 41770471113); the Full Changelog
  compares with the previous published full GitHub release (Tony, 2026-11-04), so v0.0.9 with v0.0.8a1. The job's
  first real run is v0.0.9's release (M60.2). The same batch: `helab --help` (A56.7), Folder details' read stopped
  early (A58.2), the built-in profiles' descriptions and the profiles list's columns (A56.4); A60.1, A60.2 left.
- [ ] CodeQL alert #4 (`py/bind-socket-all-network-interfaces`, `helab/utils/dash_server.py`'s
  `_listened_on_all`), left open by Tony as a reminder.
- [ ] Tony's open checks (`MANUAL_TODO.md`):
  - store-v4's (Q50.18): M44.1 and M47.1 on screen, M47.2 (with Q51.1's extra listing) and M42.1 on a lab PC;
  - v0.0.8's: M48.1–M48.3 (converter UX), M49.1, M49.2 (Live Scripts), M55.1–M55.4 (TXY lists), M56.1–M56.3
    (the manual; M56.2), M58.1–M58.3 (the follow-ups), M60.1, M60.2 (Quick Fixes 10);
  - v0.0.7's: on a Mac, M1.4-2 to M1.4-4, M1.5, M1.6-3, M1.8, M1.9 and M36.1–M36.4, and by hand the splitter
    drags and floated plots opening a step apart; the review of M1.4-1 and M1.7's physics; the lab PC pass
    (M1.1–M1.10 on Windows, with Live during an acquisition, M1.3).
- [ ] Open questions (`DECISIONS_TODO.md`): Q58.1 and Q58.2 (the try-import's wording and
  time limit; proposed as built), Q14.4 (a folder's status counting HeLab's TXY; to ask again).

- [x] The Activity window (Q62.1–Q62.5; Tony, 2026-11-04; [plan](activity-window.md)): every background task
  (loads, saves, Live, conversions launched from the GUI, cache upkeep, analysis jobs, script probes) with its
  details and status, Cancel / Retry / Pause, and this session's history; Window › Activity or a click on the
  status bar. Landed `5af4a89` (the Activity Window floor; Q63.1–Q63.4 decided; M63.1, M63.2 for Tony).

- [x] The Folder info window (LR-5; Tony, 2026-11-05; [plan](folder-info.md)): everything HeLab holds about one
  folder (store contents with the only copies, saved results, flags, TXY list, constants, scan history, converted
  TXY, data root), read only, beside the folder's existing actions, plus per-folder Clears (Q67.6); right-click, Folder
  details, File menu. Landed `03f801e` (the Folder Info floor, Ledger + Reviewer Tally; M67.1, M67.2 for Tony).

- [x] Basic plots v2 (LR-10, LR-12, LR-13; Tony, 2026-11-05; `sessions/2026-11-05-claude-basic-plots-v2/brief.md`):
  all four plots in a v2 with a Shot ID / Shot time x axis (fallback times marked), new XY, XT and YT 2D histograms,
  and one "Basic Plots" group with its versions as tree nodes; also the New button (LR-2), plot settings' long texts
  (LR-3) and Plot info (LR-4); v1 pinned. Landed `559baa5` (the Basic Plots v2 floor, Vista + Reviewer Lens; Q66.1–Q66.10
  decided, Q66.11–Q66.12 open; M66.1 for Tony).

- [x] App updates (Tony, 2026-11-05, live run; [plan](app-updates.md)): stage 1, the update check (notify only),
  for source checkouts and frozen builds alike; then stage 2's self-update for source checkouts (git + uv,
  [plan](app-updates.md#stage-2-self-update-button)): an Update and restart button that quits HeLab, updates
  the checkout and starts it again. Source first (Q65.1 (b)); "Update from" defaults to the branch it runs
  from, releases to choose; a compiled build checks and shows releases only (Q65.3). Landed `ba22460` (the App Updates floor, Relay + Reviewer
  Sentry; Q68.1–Q68.12; M68.1–M68.3 for Tony); the frozen self-update stays below (A68.1).

- [x] Plane projections (Tony, 2026-11-10, terminal; [plan](plane-projections.md)): a Basic plots v2 plot of the
  events' velocities in 3D with up to four planes at any angle (XY, XT, YT the presets), each plane's histogram of
  the events flattened onto it beside it; Plotly and Matplotlib. Built on `dev/v0.0.9`; M71.1 for Tony.

**Focus beyond these: Tony to choose** (candidates under Near term).

**Carried over from v0.0.8:**

- [ ] Quick Fixes 7's last items (block 38): A38.1, A38.2 and M38.1 (whether the lab share can add a file without
  replacing one); Q38.1–Q38.3 are done (Done, v0.0.8a1).

**Carried over from v0.0.7:**

- [ ] The TXY converter, stage 3 (calibration) and stage 5 (replacing MATLAB), after v0.0.7 (Q9.9);
  stages 1, 2 and 4 are done (Done, v0.0.7a1). The post-2025 plate findings feed stage 3 (a 180°
  orientation from July 2026, Q25.1; an opt-in burst veto, Q25.5). Caching v2's stage 5 (raw files drive status, counts
  and signatures) follows stage 5. Open: Q6.7, Q6.9–Q6.11, Q12.6, Q14.4, Q25.2, Q25.4
  ([plan](txy-converter.md#open-decisions)) (2026-10-29).
- [ ] Distributed results compute: one machine computes analysis results and other HeLabs use
  them without repeating the work. It builds on the [headless runner](headless-analysis.md)
  and the [network extension](network-runners-and-web.md#cross-machine-result-sharing).
  **Postponed** until the converter works well (Q6.2, Tony 2026-10-28).

**Carried over from v0.0.6:**

- [ ] Parallel agent workflow on Maestri floors (cloud agents kept open): pilot
  the first floor with the setup hook (setup (`maestri-setup.md`)), then
  the pytest `pythonpath` guard, a hard-coded settings-defaults table (also for
  Restore default and tooltips in the release) and per-checkout share/isolated
  profiles, with `HELAB_SETTINGS_OVERRIDE` ([plan](agent-workflow.md)) (2026-10-15).
  The settings factory (`app_settings()`) landed in pre-HeLabCore PR #7 (2026-10-21).
  Floors piloted; the pytest `pythonpath` guard (`50fa36b`) and the settings-defaults
  table with `read_setting` (`0f4df65`) landed from `agent/ci-robustness-2` (merge
  `51c0ee2`, 2026-10-22). Left: Restore default and default tooltips, the profiles.

- [ ] Unsupervised smoke runs: menu-bar actions, an in-app save-screenshot command,
  accessibility labels, a debug/smoke menu, then a `--smoke` control channel (design first),
  so a model drives the smoke pass (M1.1–M1.10) without taking the cursor. Approved by Tony 2026-10-28 (Q5.2)
  ([plan](smoke-automation.md)) (2026-10-28). Everything but `--smoke` landed in v0.0.7 (Smoke ready
  `4ad8ac5`, Runner Tools `0316bae`); left: `--smoke` (not built in v0.0.8).

- [x] Release repos: develop and release on `TonyXTYan/HeLabCore` only; it is the only update source
  (`helab/updates/github.py`'s `REPOSITORIES`, `67cd482`, 2026-12-18). The earlier plan for a second,
  lab-only release repo was dropped ([plan](app-updates.md#release-repos-proposed-2026-10-13-tony-to-confirm))
  (2026-10-13; superseded 2026-12-18).

- [ ] Build size: exclude unused packages (pyarrow, mypy), replace
  pytablericons/pygame, and decide on QtWebEngine ([plan](build-size.md))
  (2026-10-13). Step 1 done: the macOS zip holds only `HeLab.app` with its
  symlinks (275 MiB instead of 2152 MiB, checked on the PR #5 build).

- [ ] Data roots follow-ups: smaller items (Remove .helab-root… in the tree,
  every location in the duplicates window, NFS/AFP caching, label rename)
  (list (`sessions/2026-10-16-claude-data-roots/follow-ups.md`)) (2026-10-18).

## Known issues

Bugs, gaps and flaky tests, open and recently fixed: [known issues](known-issues.md).

## Near term: useful analysis from loaded data

- [ ] Decouple browser/cache, dataset, analysis and UI responsibilities so
  agents can develop separate features in supervised, isolated worktrees
  without changing current behaviour. Feature-driven: the dataset view first,
  then splits where work collides ([plan](refactoring.md)) (2026-10-13;
  revised 2026-10-15). Milestone 1 (dataset view) and the two-floor pilot
  done (2026-10-19). Milestone 2 mostly done (pre-HeLabCore PR #7, 2026-10-21): `io_ops`,
  `views/plots`, the Qt-free analysis core, `PlotWorkspace`, `LiveController`; left: the
  explorer's load logic, `FolderCache`'s stores, `_on_event`.

- [ ] Explain when disk-cache failure skips automatic status checks and offer
  a manual check (2026-10-08).
- [ ] Add small anonymized TXY fixtures with known counts/arrays, including
  interrupted and malformed writes (`sessions/2026-10-08-codex-roadmap-review/notes.md`) (2026-10-08).
- [ ] Empty folders in lighter grey; hidden folders that contain data in black
  (from the old README list).
- [ ] [Quick Scripts](quick-scripts.md) (2026-12-20) — A (load and edit individual Python files, with
  templates) and B (`quickplot`) built in `8e845e5` (#15). An interactive workspace (C) stays a draft.
- [ ] Shared analysis job runner for GUI/agents: language adapters, ownership,
  results, validated reuse and optional versioned script bundles; plain files
  remain usable. Local runner first, open to remote later
  ([plan](analysis-job-runner.md)) (2026-10-13; revised 2026-10-15).
- [ ] Complete the dataset → parameters → background script → results workflow,
  with folder-following views, pinning, progress, cancellation and errors
  ([plan](analysis-workflow.md)) (2026-10-08; revised 2026-10-14).
- [ ] Analysis result caching: RAM results (R1), then disk-cached one-off
  results with exact-match reuse (R2); Live stages follow
  ([plan](result-caching.md)) (2026-10-15). R1 done (2026-10-19), R2 done (2026-10-23).
- [ ] One Settings panel follows the active plot (click, focus, tabbed or
  floating dock; chooser raises a plot; settings pages as tabs via
  `ParameterSpec.page`). Quick version on Ground (Tony, 2026-10-19); hardened
  2026-10-19 (signals instead of an event filter, many plots, tab rule, tab
  close by identity, activation sources, typed numbers). Left: the on-screen
  checks (MANUAL_TODO) and a pin to keep one plot's settings shown.
- [ ] Transfer fractions plot (port of Momentum_Bells_test's `monitor_momentum.m`):
  orders auto-found in T, manual centre/spacing filled from the detection. Quick
  version on Ground; hardened 2026-10-20 (detection edge cases with "order 0
  unsure" and "moved", clipped manual windows, typed values kept across reruns,
  From-shot wording, counts checked against a Python `fraction_calc`); a
  Reference spacing (15 ms) guides auto's spacing, so a bump 5 ms from order 0
  no longer gives 5 ms (2026-10-20); the DLD port's Transfer fractions uses the same
  detection and Reference spacing (R-19, `f7d06e6`…`6fac7df`, merge `0ee6ca2`, 2026-10-22). Left:
  detection on real Bragg/magnetic data (MANUAL_TODO); a hot spot near the XY
  box's edge without MATLAB's `dld_xy_rot` (to investigate; new detector since);
  draggable windows on the T histogram; the averaged-vs-detuning view (Tony,
  2026-10-19/20).
- [ ] How auto detection should find orders 0, ±1, ±2 (it also covers a first run
  at high transfer, where +1 can be taken for order 0): Tony to describe; not built
  (2026-10-20).
- [ ] Show the analysis worker beside I/O: status-bar counts and Folder
  details' activity, each job with script, input, revision, time and Cancel;
  later remote/CLI workers in the same list (Tony, 2026-10-19). The [Activity window](activity-window.md) lists each analysis job with Cancel (landed `5af4a89`); the status-bar counts and Folder details' activity don't count them yet, and remote/CLI workers come later.
- [ ] Packaged builds: record bundled scripts' SHA-256 at build time (in
  `_build_info.json`), since PyInstaller leaves no `.py` files to hash
  (2026-10-19).
- [ ] Standard analyses: per-shot counts, T/X/Y distributions (v1 done
  2026-10-19; in s and m with SI prefixes, while the DLD port's plots use ms/mm) and shot
  selection ([plan](analysis-workflow.md#standard-analyses)) (2026-10-08).
- [ ] Features from the old MATLAB DLD front panel. Built 2026-10-20 (F0, D1–D10,
  D12, D14, D15 placeholder), on `agent/dld-front-panel-port`: constants at
  three levels (Settings → Lab parameters, folder constants, plot overrides) with
  bounded fits ± SE; fits, Bose/bimodal condensate fits and BEC properties on the
  T/X/Y histograms; density images; mean X/Y against T and the T spectrum; shot times
  from the raw files; Shot trends with an opt-in low-count notification in Live;
  hot-spot masks with a placeholder finder; Release time and Velocity distributions;
  g² and back-to-back Correlations. T in ms and X/Y in mm everywhere (Tony, 2026-10-20). Next: D13's
  per-shot halo centring, then the plan's
  left-to-do list; raw-pulse diagnostics after the TXY converter port. 33 open
  decisions, each built as proposed, and on-screen and real-data checks
  ([plan](dld-front-panel-port.md#open-decisions),
  `sessions/2026-10-20-claude-dld-coordinator/register.md`,
  manual to-do (`MANUAL_TODO.md`)) (2026-10-20).
- [ ] Export results and figures with their data source and analysis settings
  ([plan](analysis-workflow.md#export)) (2026-10-08).
- [ ] Headless analysis runner sharing GUI jobs/results; add its CLI afterward
  for batch and agent use ([plan](headless-analysis.md)) (2026-10-13).
- [x] Update check (notify only): compare the running version with published
  GitHub releases, from source checkouts and frozen builds alike
  ([plan](app-updates.md#stage-1-notify-only)) (2026-10-13). Done in `ba22460` (above).

## Medium term: repeated lab work

- [ ] Live monitoring: load new settled shots and update chosen analyses
  locally first, in stages L1–L5 ([plan](live-monitoring.md#stages)) (2026-10-08;
  staged 2026-10-15). New shots stay in RAM; the disk cache is written every
  N shots (configurable) and when monitoring stops or HeLab quits
  ([decided](live-monitoring.md#dataset-cache-writes-while-monitoring)) (2026-10-13).
  L1–L3 done (2026-10-19): plots follow Live. L4 auto-convert done 2026-10-29 (`6454b4a`,
  `c718c71`); converter stage 5 replaces MATLAB.
- [ ] QC script catalogue and safe derived-file repairs, kept in HeLab's cache
  folder; migrate the current status scan as its first provider
  ([plan](quality-control-and-repair.md)) (2026-10-14; revised 2026-10-15).
- [ ] Save analysis presets and reopen analysis workspaces
  ([plan](presets-and-workspaces.md)) (2026-10-08). Stage 1 done (2026-10-23,
  `agent/presets-reopen`): script and one-folder arrangement presets, plots
  reopening at start, Settings → Cache › Presets…; the full workspace file is
  still open.
- [ ] Compare folders or experimental runs using consistent settings
  ([plan](run-comparison-and-batch.md#run-comparison)) (2026-10-08).
- [ ] Version drift across lab PCs: show which HeLab version and PC converted a folder or saved a
  result, and note when the acquisition PC runs an older release than this one (Tony,
  2026-10-29; with caching v2's [versioning](caching-v2.md#versioning) and the self-update below).
- [ ] Self-update button for source checkouts (git + uv; done in `ba22460`) and frozen builds
  (verified download, separate updater, rollback), then a lab self-check
  ([plan](app-updates.md#stage-2-self-update-button)) (2026-10-13).

## Long term: reproducible scientific workflows

- [ ] Network extension, after local Live/results: connect machines for
  metadata and result access, then remote Live updates and later remote jobs;
  start the mobile web with a view-only recent-results page
  ([plan](network-runners-and-web.md)) (2026-10-13; revised 2026-10-14).
- [ ] Batch analysis across multiple runs with per-run outcomes and cancellation
  ([plan](run-comparison-and-batch.md#batch-analysis)) (2026-10-08).
- [ ] Integrate experiment metadata with shot/run data
  ([plan](reproducible-workflows.md#experiment-metadata)) (2026-10-08).
- [ ] Reuse sequences of analyses and extend the local result record for
  full reproducibility
  ([plan](reproducible-workflows.md#analysis-sequences-and-result-records)) (2026-10-08).
- [ ] Add specialist analyses driven by agreed lab needs and scientific definitions
  ([plan](reproducible-workflows.md#specialist-analyses)) (2026-10-08).

## Unchosen ideas

- [ ] Cache folder listings to reduce source I/O: expand shows the saved listing
  at once, then one folder stat skips the scandir when the folder is unmodified
  (like the cache-first data check). Shares persisted listings with
  [cache-only browsing](cache-only-browsing.md) (2026-10-09).

- [ ] More file kinds: measure raw `d*.txt` sizes, and load/cache other data formats.
  The cache rebuild keeps file kinds table-driven for this
  ([plan](cache-storage-and-settings.md#file-kinds)) (2026-10-10).

- [ ] Dataset format without pickle (JSON header + Blosc-compressed raw buffers, possibly
  Blosc2), for safety and numpy-version independence. Kept as pickle for now
  ([plan](cache-storage-and-settings.md#decisions-tony-2026-10-10)) (2026-10-10). Planned in
  store-v4 as pickle-free `.hlb` files ([caching v2](caching-v2.md)), not yet approved.

- [ ] Lower a load's peak memory: the helper compresses the saved `.npy` artifacts
  for the cache instead of holding a second copy of every shot (2026-10-10).

- [ ] Plot-area hints when no plot is open: usage tips, or a daily motivational
  quote. Usage tips done on Ground (`CentralHint.TIPS`, a new one every 30 s
  while shown, click for the next; keep them current as features change); the
  quote stays unchosen (2026-10-09; tips 2026-10-19).

- [ ] Lock the tree view during a recursive status check? (from the old README
  list; may no longer be needed).

## Done

v0.0.10a1 (`main` `69bc6c5`, #12, 2026-12-20; tag `v0.0.10a1`), with what landed since:

- [x] Pip update mode for a HeLab installed with pip or uv from a release tag (`d0ee17c`, `71922dc`, #9).
- [x] `TonyXTYan/HeLabCore` is the only update source (`67cd482`, #11).
- [x] A release draft keeps its tag; the manual's site can be deployed by hand (`55448f6`, #10).
- [x] After the release: a first plot without lab data (`fa37b48`, #14) and Quick Scripts A and B
  (`8e845e5`, #15).

v0.0.9a1 (`main` `bd065fe`, #8, 2026-12-18; tag `v0.0.9a1`): Python 3.11 to 3.14 (`compat/python-range`,
`compat/python-3.11`, #3, #5) and the TXY reader fixes (#4, #6). The ticked items under Historical planning
for v0.0.9 shipped in it.

v0.0.8a1 (`main` `a0c7f5c`, pre-HeLabCore PR #11, 2026-11-04; tag `v0.0.8a1`, published as a full release; open
checks under Historical planning for v0.0.9):

- [x] Release v0.0.8 as the alpha `0.0.8a1` (Q47.5): the version bump on `release/v0.0.8a1` (`f0bb9f9`); Codex's
  reviews of the PR fixed (C-1–C-3 landed `79dae49`; C-4 with C4-1 and C4-2 `82ce6dd`; its last review, on
  `ae7efad`, found no major issue); the PR squash-merged to `main` (`a0c7f5c`), `dev/v0.0.9` cut from it with
  `dev/v0.0.8`'s history merged in (`25f3ae6`). CI tagged `v0.0.8a1` and drafted the release with its three zips,
  the first since 0.0.7a1's stamp fix; Tony published it as a full release (A59.2) and the manual's site deployed
  (docs-site run 41749646827). Q50.18's checks weren't waited for (under Historical planning for v0.0.9).
- [x] Caching v2, stages 0–4, and on (Q28.1, Q45.x, Q47.x, Q50.x, Q51.1; [plan](caching-v2.md)): store-v4 with
  raw layers and TXY layers per profile hash, convert on read, the cache policy globally and per folder, the purge
  per kind plus Everything, Make room's order and Clear old stores…, the store-v3 question (Keep, Ignore, Clear),
  `helab cache dump|export` and the [`.hlb` format](../docs/hlb-format.md) (Q42.5, Q44.2). Landed `ad86bd3`
  (stage 0, checkpoint 2), `c2d0ece` (checkpoint 3), `1cd586c` (stage 2), `1d91897` (A47), `d4f28f3` (stage 3),
  `8071c04` and `9f92daf` (stage 4); switched on `92f9d1a` (Q47.4; V-2, V-3, V-5) (2026-10-31 to 11-03). Stage 5
  waits for MATLAB's retirement.
- [x] TXY priority lists (Q53.1–Q53.3, Q55.1–Q55.9; [plan](txy-priority.md)): "External (MATLAB converter)";
  ordered lists globally, per folder and per plot with a per-shot fallback, the `Conversion` entry, Live's "Convert
  with <tag>" offer and Convert this folder… (landed `9bf99ff`, 2026-11-03).
- [x] Converter UX (A37.1, Q48.1–Q48.6): a raw read stopped early is named (the Live line, Folder details,
  `helab convert`, the raw layer's `stop_line`), with a notification once per file (Q48.2); TXY and shares (Q39.2,
  A39.5) with Q38.1's Retry or HeLab's cache or temp folder; `--output beside-forced` replaces `--yes` (Q48.3).
  Landed `ed7bcf9`, Q48.2 and Q48.3 with the follow-ups (`72ab47a`).
- [x] Live Scripts (block 49, Q49.1–Q49.3): Reload and auto-reload on save, open plots rerun on the new code,
  remembered script folders, load errors in the Scripts panel; a plot's TXY choice saved (A47.5, Q14.2 = Q23.4);
  script folders test-imported in a separate process first (Q49.3 (b)). Landed `971f4af`, its follow-ups `f534ede`,
  `823589a`, `566eed6`, the test import `72ab47a`
  (`sessions/2026-11-02-claude-live-scripts/design.md`).
- [x] Documentation (Q54.1–Q54.4, Q56.1–Q56.3, Q58.3): docstrings on the script API kept by ruff's D1 (A54.1); the
  user manual (MkDocs Material, an API reference by mkdocstrings, bundled with offline search, Help › User manual),
  its site one version per published release (DM-1 (a)); Zensical later (Q56.1 (b), A58.1). Landed `b0e3aac`, its
  follow-ups `72ab47a`.
- [x] One running HeLab per computer (Q39.1, A39.3; `0335768`, Quick Fixes 8); `helab convert --watch` may run
  beside it (Q43.2).
- [x] The v0.0.7a1 area review's findings, every one landed: io by IO Fixes (`471966b`, with A39.2), plots by Plot
  Identity (`e3f94d9`), cache by caching v2's stage 0 (`ad86bd3`), app-1, app-2, convert-1 and convert-2 by Quick
  Fixes 8 (with A39.1, `c201c01`, and A39.4, `915aff5`); Q43.1's Reset popup (A43.3, `c9e64e6`) and Q43.4's wording
  (A43.4, `4940a81`).
- [x] Quick Fixes 7's decided items (block 38): Q38.1 (Converter UX, `ed7bcf9`), Q38.2 (A39.2, `471966b`), Q38.3
  (A39.4, `915aff5`).
- [x] Tests and CI: three test groups per OS with a session timeout and junit.xml (Quick Fixes 9), the
  Plotly/QtWebEngine worker deaths fixed (`b0eb914`), the release archive checked on every 3.13 build (A39.1) and
  the script probe in the frozen app, a strict Docs job, the fixed-mount seam (`ab0b306`).

v0.0.7a1 (`main` `e03c32a`, pre-HeLabCore PR #10, 2026-10-31; no tag or GitHub release, see below;
open checks under Historical planning for v0.0.9):

- [x] Release v0.0.7 (Q9.9: converter stages 1, 2 and 4 plus the smoke pass): the version bump to the
  pre-release `0.0.7a1` on the PR branch, the PR squash-merged to `main` (`e03c32a`), `dev/v0.0.8`
  cut from it (Q27.3). The Mac smoke pass ran in part on `6dec236`
  (`sessions/2026-10-30-claude-smoke-final-mac/results.md`); the rest is open under
  Now. Main's release job stopped before tagging (run 41110274554: the macOS zip's build stamp is
  now a symlink, which the check read as JSON; followed since, `tests/test_release_recovery.py`), so 0.0.7a1 has
  no tag and no draft. Tony, 2026-10-31: no hotfix to `main`; the fix is on `dev/v0.0.8`, and v0.0.8's
  release is the first with zips.
- [x] The TXY converter port, stages 1, 2 and 4 (Q6.12; [plan](txy-converter.md)): HeLab converts raw
  `d<N>.txt` to `d_txy_helab_<tag>_<N>.txt` byte for byte as MATLAB's `tdc_autoconverter`
  (`matlab-2019`: 303 of the 309 sample shots, the other 6 proved reference faults). Stage 1, the
  reference cross-checked against MATLAB run headless (`d26e196`); stage 2, the backends: NumPy the
  default, Cython optional, the reference kept, numba, MLX and Rust out of the build (`3bd791c`,
  Q11.2, `134e2ec`); stage 4, in HeLab: `helab convert --watch` and Live's auto-convert, tagged names,
  four source modes, one launch folder, damaged raw files (`02cda86`, `c718c71`) (2026-10-29).
- [x] `converted-txy/index.sqlite`, one converted-TXY index per base, with Q19.5 and A19.1 (Q26.2,
  Q27.4, Q27.5; landed `460360b`, 2026-10-30).
- [x] Byte sizes by OS (A26.1, Q26.1; landed `8bf810f`).
- [x] Runner aids for the smoke pass: Smoke ready (accessible names and stable IDs, the Debug menu's
  runner items, Save Window Screenshot, Dump State, `--geometry`; landed `4ad8ac5`) and Runner Tools
  (milestone log lines, the dev `.app` stub; landed `0316bae`) (2026-10-30).
- [x] UI polish (block 33; landed `c104502`, 2026-10-30).
- [x] Saved results off by default (Q27.1).
- [x] HeLab's test data: the private Hugging Face dataset `TonyXTYan/HeLab-TestData` (tag v1) in CI
  (`ffe346c`) and as the `testdata` submodule, with Live and convert tests on it (`1afc90c`)
  (Q31.4, block 37; 2026-10-31).
- [x] Release v0.0.6a1 (Tony, 2026-10-28: Q1.1–Q1.3, Q6.1): merged to `main` (`9c477c2`) and tagged
  `v0.0.6a1`, released on a Mac smoke pass by computer use
  (`sessions/2026-10-28-claude-smoke-mac/results.md`) and Tony's own use. Its draft
  has no assets (the release job's lookup missed GitHub's `untagged-…` name; fixed in `d36a20e`);
  Tony leaves it as it is (Q8.1), as the `v0.0.5a1` draft.

v0.0.6a1 (`main` `9c477c2`, 2026-10-28; native checks in `MANUAL_TODO.md`):

- [x] Status-message audit: load-phase labels for `merged`/`updated` sources
  (2026-10-08; Quick Fixes 2, `8de9ea6`, `93fb3dd`, 2026-10-26).
- [x] Refresh applies other tabs' finished status checks without source I/O
  (2026-10-08; cache-only C1, `9c75340`, 2026-10-26).
- [x] First analysis: interactive 3D scatter with auto-crop; the crop rule awaits Tony's check
  on real data ([plan](analysis-workflow.md#first-analysis-3d-scatter-decided-2026-10-15)) (2026-10-15; v1 2026-10-19).
- [x] Open plots count toward the RAM budget: 50 % status bar, 75 % window, 80 % release least
  recently shown plots, never closed (Tony, 2026-10-19/20; landed 2026-10-20).
- [x] Floating plot settings travel with the plot's window (Tony, 2026-10-19; landed 2026-10-20).
- [x] Cache-only browsing: File › Work Offline (C0–C3, merge `9bb1ff7`)
  ([plan](cache-only-browsing.md)) (2026-10-08; done 2026-10-26).

v0.0.5a1 (`main` `5a8ae6f`, 2026-10-19; native checks in `MANUAL_TODO.md`):

- [x] Cache rebuild: SQLite records + compressed dataset files, editable disk and
  RAM budgets, large-folder warning, per-folder flags, cache-folder move, rebuilt
  Settings → Cache tab; sessions S1–S11 ([plan](cache-storage-and-settings.md#sessions))
  (2026-10-10; `fe5a5b7`…`eafcf4b`).
- [x] App version and build info, Help → About, explicit CI tagging and draft
  releases ([implementation](app-versioning.md#implemented-workflow-authoritative)) (2026-10-12).
- [x] Folder details panel, shorter status bar, load elapsed time and time left
  (2026-10-10, `3af4fea`).
- [x] Data roots: disk caching keyed by a hidden `.helab-root` marker (UUID),
  RAM only without one; SMB share and local-volume locations; Same folder / Copy
  for duplicates with warnings; Place .helab-root (right-click and File menu,
  Windows `C:\` allowed); Settings → Data roots with Show, Copy path, Clear
  cached data, Forget, Delete and Review; store `store-v3`
  ([plan](data-roots.md), stages (`sessions/2026-10-16-claude-data-roots/plan.md`)) (2026-10-16…18).
  It replaces the SMB-key remount fix (investigation (`sessions/2026-10-15-codex-status-remount/notes.md`)).
- [x] Folders without a disk cache get their status from browsing (session
  failure history only) (2026-10-18).
- [x] Resize repaint freeze: no main-window repaint suppression; pytest covers
  painting and scan cancellation (fix (`sessions/2026-10-11-codex-resize-during-scan/notes.md`)) (2026-10-11).
- [x] Disk-cache eviction no longer drops records to make room (`fd4e020`,
  `ef4c0ca`); reads never mean "nothing saved" on contention (S1)
  (audit (`sessions/2026-10-10-claude-cache-audit/notes.md`)) (2026-10-10).
- [x] Settings → Cache edits apply, Clear doesn't block the GUI (rebuilt Cache
  tab, `52201ca`) (2026-10-10).

Ticked items from the old README TODO list, kept for reference:

- [x] Automatic status check of folders in view (View menu and Settings).
- [x] Cancel a recursive status check; choose the recursion depth.
- [x] Strict typing (mypy and Pyright, run inside `pytest`).
- [x] Unit tests, run by CI on macOS, Windows and Ubuntu.
- [x] PyInstaller builds on git tags; pip caching in GitHub Actions.
- [x] File reading off the GUI thread (`IOService` and helper processes).
- [x] Slow `hasChildren()` at the root (replaced by `SnapshotFileSystemModel`).

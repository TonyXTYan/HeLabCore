# Known issues

Bugs, gaps and flaky tests, open and recently fixed. Moved here from the
[roadmap overview](_readme.md) on 2026-10-21 (Tony). Features and their priorities stay in
the overview; manual checks stayed in a separate checklist (`MANUAL_TODO.md`, not in this repository).

How to use it:

- Add an item with the date found (YYYY-MM-DD), where it shows (OS, CI or a lab PC) and
  what is known of its cause. Link evidence in the pull request or GitHub issue.
- A test that needed a `RERUN` is an item until its cause is found. "Flaky" is not a cause.
- When an item is fixed, tick it, add the commit and move it to **Fixed**. Drop fixed
  items at the next release's tidy-up.

## App

- [ ] **HeLab froze overnight on the TDC PC (2026-11-09, 00:47, Live idle, the PC unattended) until force
  quit**: `GUI stalled for 5.68s` was the log's last line, with no repeat 30 s later and no stacks in
  `console-19092.txt` (last written 2026-11-06). Most likely (inferred, not reproduced) the watchdog's
  `faulthandler` dump went into the console tee's pipe while its pump was stuck writing to the PowerShell
  console (why, with nobody at the PC, is unknown); the pipe full, the dump waited holding the GIL and every
  thread stopped. Fixed so it can't recur (stacks to the log through a regular file; the tee never waits
  on its terminal), but **the first 5.68 s's cause is unknown**: the next stall's stacks will be in the log.
  The GUI threads audit (block 73, merged `0930096`; GT-23) lists candidates: the mount table read every 10 s while a
  raw-only share folder is shown (GT-7 (b), A73.2); a held console-file write (GT-3, fixed: the tee writes its
  file from a thread, and the watchdog's lines reach the log within 1 s); `low_hits_threshold` (A73.4); a display
  or monitor power change re-laying-out every window (speculative). M73.3 checks the next one.
  The same logs showed Python's own console output (the log at DEBUG) lost on a Windows console once the tee
  started (fixed with it), and a false stall dump at every start (the watchdog armed before the event loop ran;
  fixed: 60 s before its first beat). Earlier stalls there (2026-11-06, 2.6 s and 3.5 s) came as Live loaded a
  new shot, the GUI thread in `explorer_live.low_hits_threshold` (a settings read every 80 ms animation tick).

- [ ] **The RAM budget box clips its text** (Settings → Cache): Qt's `QAbstractSpinBox.sizeHint`
  measures at most 18 characters, and "16.0 GiB (1/8 of 128 GiB)" is 25 (it was 23 as "17.2 GB (1/8
  of 137 GB)", clipped too; widths 131 and 135 px offscreen). A `sizeHint` override on
  `RamBudgetSpinBox` measuring the longest of its texts would fix it (byte units floor, block 32).

- [ ] **Lab data: a corrupted MATLAB TXY** in
  `dld_output_cheerypicked/20260722-tight-trap-1000Hzsampling/d_txy_forc183.txt` (two programs
  wrote it at once), and July 2026 TXY from the 2023 lab edit beside AutoConvert's (Q25.3). HeLab's
  own conversion is unaffected; reconvert those shots from raw. The test data's copy (nested
  `20260722-tight-trap-1000Hzsampling`, shot 183) lost bytes too (line 465 holds 4 values; 7 hits are
  missing): `tests/test_convert_testdata.py` lists it in `FAULTS` as an archive fault, which must still
  differ (Side's `ffe346c`). A fault in MATLAB's archive, not HeLab.
- [ ] **A user script that blocks only in HeLab's own process can still freeze HeLab once**: one that acts on
  the GUI's `QApplication` or widgets, deadlocks against the GUI thread's import lock, or changed between its test
  import and the import. Script folders import on the GUI thread, and the remembered folders load at every start.
  Since Q49.3 (b) (`fdd895c`, Follow-ups, landed `72ab47a`), each folder is first test-imported in a separate
  process, which skips a folder that hangs (`input()`, a network call, a long loop at module level) or crashes at
  import. A share is never loaded at start, and the loading marker (`<app folder>/scripts-loading.json`) makes
  the next start skip the folders with an amber line and Reload, so a start that works always follows. A slow
  cloud folder the mount table calls local (iCloud, Dropbox or OneDrive placeholders) is still loaded, now with
  the test import first, so a placeholder that stalls the import meets its 10 s limit (Prismo's M3, Live
  Scripts, 2026-11-03).

- [ ] **A cached dataset over ~2.1 GB can't be saved.** `pack_dataset` (`helab/utils/cache_store.py:459`)
  compresses a whole folder in one Blosc call, and python-blosc 1.11.4 caps a call at 2,147,483,631
  bytes (store-v4 design note, 2026-10-29). Store-v4's chunked `.hlb` files fix it in caching v2's stage
  2; store-v4's `datasets` keep the limit through stage 1 (Q42.3; Caching v2's A~2). Until then a folder
  that large stays RAM only (check what the save reports). Stage 2 (landed `1cd586c`) ends it in store-v4:
  loads and Live save append-only TXY segments, never a dataset; store-v3, the default while the switch is
  off (Q45.11), keeps the limit.
- [ ] **Dataset files are pickles** (`DATASET_FORMAT = "blosc-pickle-1"`, `pickle.loads` in
  `unpack_dataset`, `cache_store.py:466-473`), unlike saved results (NumPy + JSON). A cache folder
  someone else can write to could run code in HeLab's helpers. Store-v4's pickle-free `.hlb`
  containers fix it (design note, 2026-10-29): since stage 2 (`1cd586c`) store-v4 writes no dataset, though
  it still reads stage 1's `datasets` rows and store-v3's under Keep to seed layers (Q45.4, Q45.5).

- [ ] The tab's startup default-folder resolve (`QTimer.singleShot(0)` in `FolderExplorer.__init__`)
  can run after an early `open_to_path` (a preset applied, or a path typed, before the event loop
  turns) and move the tab to the default folder; online, a preset then says "Live not started: another
  folder was selected". C-30's "treat the startup resolve as the tab settling" wasn't done. A small
  guard in `_resolve_default` (skip it once the tab has navigated) would do (Quick Fixes 4, A~1;
  behaviour users see, so not changed there).
- [ ] Folders with over 100,000 entries record a scan failure.
- [ ] Helpers' private folders go to the system temp folder (`tempfile.mkdtemp` in `IOService`),
  not HeLab's temp folder (`DIR_TEMPS`, Settings → General). Since converter stage 4 the temp
  folder is used: HeLab's converted TXY when the output is `temp` or the folder has no data root
  (`folder_cache.py`, `convert_cli.py`), and numba's cache (Q18.1), so the setting stays; moving
  helper folders into it is what's left (2026-10-15; updated 2026-10-29).
- [ ] SMB audit leftovers (2026-10-20): a Windows-suited "seen twice" interval
  (Windows caches attributes 10 s); details scans for visible rows only; icons kept
  across Refresh; the startup "database is locked" on a fresh store (also seen as a warning, "Clean up
  disk cache failed … database is locked", in the full suite's output: a test's private store-v3, Caching
  v2 checkpoint 3; not a failure or a RERUN); refuse a
  network or synced temp folder at startup, as the cache folder is.
- [ ] With the default of one background lane, folder details and status checks
  (including manual ones) wait for the selected load. As planned; revisit if
  it feels slow.
- [ ] When a tab's shown data is dropped while it is shown (a folder status check finds
  the folder mismatched, or its cache is cleared), the tab keeps its arrays and later
  plots on screen; a load finding missing shots clears them (Tony, 2026-10-14). Since
  plotting, a plot whose data differs from the tab's (its shots, their files and origins:
  `DatasetView.held` / `held_of`, plots-1; by shot numbers for a plot with its own TXY choice) says
  "Showing previously loaded data" (`_update_plot_source_label`); not checked: a cache clear (which
  keeps the tab's dataset, so the label stays) and the tab's own arrays (2026-10-28).
- [ ] Live's line counts shots waiting with reason `cleared` (A19.2: Clear converted TXY ran during that
  conversion) as stuck until the next check, and their tooltip ends "A waiting file is checked again only
  when it changes", which is wrong for `cleared`: the next check converts them. Transient (one check
  interval). Fix: leave `cleared` out of `stuck()` in `explorer_live.py`, with its own line or none; not
  adding it to `CONVERT_SETTLING`, which would list them as being written (Caching v2 stage 0, Assay's
  S0-2, 2026-10-31).
- [ ] On Windows the Dash server can bind 127.0.0.1:8050 beside a dual-stack `[::]:8050` listener (an IPv4
  wildcard probe and a `[::]` V6ONLY probe both bind); whether that program then loses its 127.0.0.1
  connections is unverified. `test_dash_server.py`'s ipv6 case is skipped on Windows (CI 41160242383,
  41161383176). IPv4 wildcard listeners are found on every OS (`DashServer._listened_on_all`, plots-4).
  Needs a Windows machine: try `SO_EXCLUSIVEADDRUSE` on HeLab's socket, checking it still gets its port
  back after a restart (TIME_WAIT) (Plot Identity, 2026-10-31).
- [ ] With a server clock more than 2 s off ours, a change in the same mtime step right after a
  listing (FAT and some shares keep 2 s) isn't seen by the quick check until the folder's next
  change (the next shot) or a Retry / Refresh (R-1's residual, agreed with the reviewer)
  (2026-10-22).
- [ ] An identity probe (`cache_admin identity`) waits its turn in the local lane (2 processes).
  Behind long local work it starts late, and only its no-progress timeout is capped, so quitting
  waits that long (Quit now skips it) (Result Cache R2, 2026-10-23).
- [ ] Mixed versions: an older HeLab's Clear all and root clear don't remove saved listings or
  bump `gen_listings`, and its re-key leaves them at the old key; the next listing re-saves them,
  so harmless (cache-only, 2026-10-26).
- [ ] Windows cache moves on a venv install (unsure, not seen): a venv's `python.exe` is a
  redirector that runs the real interpreter as a child; killing it (`_reap`) ends the child only
  through its job object, so the child may hold files a moment after `wait()` returns, and a move's
  rename could hit WinError 32 now and then (lab PCs, CI). The move's verify and recovery catch it,
  but the user sees a failed move. Frozen builds don't have this (Codebase Review 2, 2026-10-26).

- [ ] From the computer-use smoke pass on Tony's Mac (built app at `41a6a7d`, 2026-10-28;
  `sessions/2026-10-28-claude-smoke-mac/results.md`):
  - HeLab exited without a crash report while loading 20260727-RingBEC (1,007 TXY, 22.5 M
    rows) from the share, at about 14:04–14:06 (pid 79750). Its log is on that Mac,
    `~/Library/Caches/HeLab/logs/helab-79750.log` (last line "Disk cache cleanup" at 14:04:22);
    the retry loaded fine. Cause unknown.
  - Release time took 932.8 s on that folder (35 s on a 519-shot folder), and the process
    reached ~7.3 GB RSS with Velocity distributions running beside it. It needs progress or an
    ETA, or a cap on the bootstrap for big folders.
  - File › Quit sometimes left the process running, so two instances ran at once. It was seen
    when the click landed before the menu opened; cause still unknown (perhaps a click that quit
    nothing, after which the runner started a second HeLab). Since Smoke ready (`4ad8ac5`) a HeLab
    whose windows have closed ends within 1 s (`quit_watch`), and the quit window shows what quitting
    waits for; a click that quits nothing isn't covered. The quit watch could itself wait on logging's lock
    before its exit: fixed in `531d35e` (GT-2, merged `0930096`: it logs from a thread, at most 1 s, and
    `crash_file.exit_after` ends a hung teardown).
  - Saving an arrangement preset kept plot 19's unsaved Log Y. Possibly intended; Tony to judge.

- [ ] **A changed raw file's old hits can be cached as the new file's** (2026-12-22, any OS, HeLab's own conversions).
  A save keys a shot by its raw file's size and date at save time (`txy_cache.entry_keys`), not by those the hits
  came from. So if a `d<N>.txt` grows or is replaced between a read and the save (the writer pauses over 5 s at a
  line end during a shot, or a shot number is reused in one folder), the old hits are kept under the new file's
  key, and later sessions show them as checked, after Refresh too. Raw files written once and never changed, as
  they should be, aren't affected, nor is MATLAB's TXY. Workaround: right-click the folder › **Clear loaded data
  cache**, then load it. Fix: key a shot by the raw version its hits were read from, else leave it unsettled.
- [ ] **"Re-centre each shot" makes a false g² peak on a scattering halo** (2026-12-22; Correlations, off by
  default, though its tip and the baseline note suggest it). The centre of n atoms on a shell of radius R has an
  error R/√(3n) per axis, which smears the pairs between shots but not those within one: uncorrelated atoms then read
  g²(0) ≈ √(1 + R²/(3 n w²)) for a shell of rms thickness w (simulated, R = 30 mm/s, w = 2 mm/s: 1.66 ± 0.03 for 40
  atoms a shot, 1.04 ± 0.01 for 1,000). Back-to-back it can hide a real peak. Workaround: leave it off for halos; it
  suits a single dense cloud. Fix: say so in the tip and note, or centre on a fitted sphere.
- [ ] **Refresh within 10 s of a check, after changing the TXY priority, keeps the old choice's data**, marked as checked
  (2026-12-22, any OS; also the reload after Convert this folder). `FolderCache` answers from RAM inside its
  freshness window without comparing the choice. Workaround: wait 10 s, then Refresh. Fix: never answer from RAM when
  the choice differs or a conversion has ended since.
- [ ] **"g²(0)" is the height of the fitted peak wherever its centre is** (2026-12-22, Correlations). Pairs from a
  source moving at 5 mm/s give "g²(0) = 2.29" where g² at 0 is 0.93 and the peak is at +9.9 mm/s, and noise at a few
  accidental pairs per bin can be reported as a peak. Workaround: read the drawn curve and the record's fitted centre
  before quoting the title. Fix: hold a collinear peak's centre at 0 (g² is even there), print a back-to-back one's,
  and report a peak only where it beats a flat line.
- [ ] **The g² peak fit reads high with few pairs per bin** (2026-12-22, Correlations). Bins are weighted by their own
  observed errors, which favours the low ones: at about 8 accidental pairs per bin a true 1.95 reads 2.2 to 2.3 and the
  baseline 0.86 to 0.90 (simulated); from about 30 it is unbiased. Workaround: fewer bins or more shots. Fix: weight by the
  expected counts, iterated.
- [ ] **The error on g²(0) can print as 10⁹ or more** (2026-12-22, Correlations, sparse data). It is the plain SD
  over resampled shots of (b + A)/b, so one resample whose baseline b fits near 0 dominates it. Workaround: more
  shots or fewer bins. Fix: half the 16 to 84 % range.
- [ ] **"Bimodal TF + Bose" can drop a clear condensate and print the thermal fit's temperature with a small error**
  (2026-12-22, Basic plots; not a default model). The check of μ/k_BT uses the trap frequencies and QE, unconfirmed by
  default: with a trap of 25/15 Hz read as 500/50 Hz, a 50 nK cloud with N0/N = 0.41 prints 7.5 nK (simulated; amber
  notes, reduced χ² near 80). Workaround: set the folder's trap frequencies and the QE first, and don't use a
  temperature whose fit has a large χ². Fix: withhold it, or show both fits, when the decision is unsure.
- [ ] **X and Y temperatures read low once the cloud reaches the detector's edge** (2026-12-22). The Gaussian fit
  doesn't know the plate cuts the profile: on an 80 mm plate 1 µK reads 0.89 µK and 2 µK reads 1.34 (simulated), with no
  warning at 1 µK. Workaround: use T, which is right. Fix: a detector radius constant and a note, later a
  truncated profile.
- [ ] **A plot's own TXY choice is lost at a restart and in arrangement presets** (2026-12-22, any OS):
  `arrangement.capture` leaves out `txy` and `txy_keep`, so the plot reopens on the tab's TXY with no note.
  Workaround: choose it again after a restart; script presets keep it. Fix: copy the whole saved plot.
- [ ] **After a plot's own TXY fails to load, its data line and Rerun name the new choice over the old data**
  (2026-12-22, any OS). The record (Plot info, the tooltip) is right. Workaround: check Plot info, or choose the TXY again.
  Fix: label the data shown, and have Rerun load the chosen TXY first.
- [ ] **An update killed while it rebuilds the environment leaves new code on the old packages** (2026-12-22, git
  checkouts, only when `requirements.lock`, `pyproject.toml` or `setup.py` changed). The next start doesn't say so, and the updater answers
  "already on that version". Workaround: `uv pip install -r requirements.lock -e .` in the checkout. Fix: build before
  moving the code, with a marker that makes the next start finish it.
- [ ] **HeLab's TXY written beside the raw files counts as current by date alone** (2026-12-22; only folders set to
  write there). A raw file replaced by one with an older date keeps the old hits. The date rule is deliberate
  (Q18.4). Workaround: delete that shot's `d_txy_helab_…` file and convert again. Fix: where this computer converted it,
  compare the raw file's size and date too.
- [ ] **Updating drops packages you added to HeLab's environment** (2026-12-22): in a checkout without saying so; in
  a pip install, one installed as editable, though the update page says it is kept. Workaround: install them
  again after the update. Fix: keep the editable ones, and name the dropped ones before updating.
- [ ] **A folder constant, flag or TXY choice saved while the computer's clock was ahead beats every later one**
  (2026-12-22, rare). The newest `set_at` wins, so the dialog takes the new value but the store keeps the old one until
  the clock passes it. Workaround: none in HeLab before then. Fix: stamp a choice just after the one it replaces, as
  presets do.
- [ ] **The folder load limit doesn't count the save's peak** (2026-12-22): packing a folder for the disk cache takes
  about 4 times its TXY (356 MB peaked at 1,434 MB), so a load allowed at 25 % of the RAM could need about all of it
  (extrapolated). Workaround: a lower **Folder never loads above**, or Don't cache for very large folders. Fix: compress in
  chunks.
- [ ] **A share that hangs stops a Clear or a purge by age** (2026-12-22, inferred): `cache_clear` and `cache_purge` list
  the folders one after another, so a server that stops answering ends either at the no-progress timeout, before
  everything it found has been removed. Workaround: disconnect that share and run it again (its runs are then listed as not connected). Fix: skip a
  folder that times out.
- [ ] **One raw or TXY file too big for memory stops its whole folder** (2026-12-22, `helab convert` and Convert this
  folder): with a 3 GB `d5.txt` among four good shots, none is converted. Workaround: move that file out. Fix: a size
  limit, and fail only its shot.
- [ ] **An open Plotly plot fills the log in about 17 hours** (2026-12-22, any OS): its local server logs every
  request, so the older lines, a freeze's among them, are rotated away. Workaround: close Plotly plots
  overnight. Fix: log only that server's warnings.
- [ ] **Live mixes MATLAB's and HeLab's TXY shot by shot without a warning when they differ** (2026-12-22). The per-shot
  rule is documented (Q50.1), but where the MATLAB converter in use isn't the one HeLab's profile follows, counts step by
  13 to 16 % between such shots. Workaround: set the folder's TXY to one source only. Fix: an amber "mixed TXY" note.
- [ ] **The question after choosing "TXY only" can hold up loading until it is answered** (2026-12-22, Settings ›
  Cache): it opens inside a helper's delivery, so nothing else is delivered meanwhile. Workaround: answer it. Fix:
  `gui_delivery.outside`.

## Tests and CI

- [ ] **`test_activity_actions.py::test_iosevice_reports_each_requests_end_once` needed a RERUN** (2026-12-22,
  Windows, PR #27's CI). It passed on the second try. Cause unknown.
- [ ] **`test_folder_cache.py::test_load_timeout_retry_resumes_files_for_shared_subscribers` needed a RERUN**
  (2026-12-23, Windows py3.12, PR #28's CI). The test's timing: it queues five messages and calls `_tick()` twice, but a
  tick stops after 8 ms, so a slow runner leaves some unread. Making a tick stop after two messages gives the same
  failure on `main` before #28. Fix: tick until the queue is empty.
- [ ] **`test_zip_benchmark.py::test_a_killed_helpers_test_zips_are_cleaned` needs a RERUN on most Windows runs** (since
  PR #36, 2026-12-24; for one, `main`'s CI 51520349472, Tests 3/3, `d85eb10`): `assert event["gone"]` is False, then it
  passes. The clean-up right after the kill couldn't delete the test zip. Probably Windows still had it open for a moment:
  a venv's `python.exe` is a launcher, and `process.kill()` ends that one first (inferred, not checked). In the app such a
  zip stays noted and is deleted at a later try. Fix: clean again for a few seconds in the test.
- [ ] **`test_zip_folders.py::test_nothing_outside_a_zip_is_listed_or_read` needs a RERUN on some Ubuntu runs** (since PR #33,
  2026-12-24, one case a run, a different one each time; for one, `main`'s CI 51449703356, `11bd323`). The test's own: coverage looks up
  the path of a Python file that is first imported during the test (`encodings/cp437.py`), and the test counts that as a
  file read outside the zip. Fails alone on Linux with `--cov=helab` and passes without it. Fix: import that codec before counting.
- [ ] **Four tests needed one RERUN each** in the CI of PRs #40 and #41 (2026-12-24), causes not looked into:
  `test_headless_parity.py::test_the_quick_analyses_match_the_window` (Windows, `main`'s CI 51473962841, `cb64755`: a
  `waitUntil` of 20 s in its setup), `test_folder_summary.py::test_basic_scan_submission_uses_configured_concurrency[3]` (macOS
  py3.11, 51462394381: 4 requests, not 3), `test_gui_responsiveness.py::test_file_has_three_attempts_and_next_file_gets_a_fresh_budget[True]`
  (Windows py3.12, 51462394381: `(1, 15.0) == (3, 30.0)`; perhaps the 8 ms tick of the entry above) and
  `test_txy_priority.py::test_a_first_entry_still_being_written_leaves_the_shot_out` (Windows py3.12, 51467692615: the
  load began over 5 s after the file was written, or took it for settled).
- [ ] **A test process crashed in `test_pyqtgraph_and_matplotlib_draw_at_most_their_dots[every bin-Matplotlib]`**
  (2026-12-22, Windows, main's CI for `ad52b63`). It passed on the second try, and the log shows no cause.
- [ ] **`tests/test_basic_plots_v2_hist2d.py` prints "RuntimeError: wrapped C/C++ object of type FigureCanvasQTAgg
  has been deleted"** (2026-11-09, macOS, local; the tests pass, no RERUN). Matplotlib's queued `_draw_idle`
  fires after qtbot deleted a `MatplotlibPane` that `update` had just redrawn
  (`test_every_library_draws_and_updates_in_place`'s Matplotlib cases). It predates the XY, XT, YT merge (the
  three-plot version prints it too). Likely fix: cancel the canvas's pending idle draw when the pane closes, or
  process events before the test ends.

- [x] **The PR-only compatibility jobs (Python 3.11, 3.12, 3.14) fail** (soft; HeLab requires 3.13). Fixed
  2026-12-16 (HeLabCore, Python range PR): 3.11 dropped (no `sqlite3.Connection.setconfig`); pygame replaced by
  Qt's SVG renderer; every Python installs the one lock, which is what broke 3.12 (`test_typing`: PyQt6 6.12's
  stubs; `test_txy_files`: pandas 3.1). 3.12 and 3.14 are required on PRs. PR #11's CI
  41648018025 (`f0bb9f9`), as on v0.0.7's PR (41104589243): 3.14's every job fails installing pygame (no 3.14
  wheel: "SDL.h file not found"); 3.11 and 3.12 Tests fail widely, mostly `test_cache_move` (116), `test_store_v4`
  (77), `test_typing` (33), `test_store_v3_question` (15). New since v0.0.7: 3.11's Converter backends fail 3
  (`test_convert_helab`'s cache-move and WAL tests). Not looked into; the required 3.13 jobs were green with no
  RERUN.
- [x] **Python 3.11 wasn't supported** (2026-12-16, HeLabCore). Two causes, both fixed 2026-12-16 (3.11 PR):
  `sqlite3.Connection.setconfig` (3.12+), which stops a read checkpointing a WAL store on close, and NumPy 2.5 /
  SciPy 1.18, which need 3.12. 3.11 reads stores with `mode=ro` instead (`helab/utils/sqlite_read.py`): tested on
  3.11 with SQLite 3.45 and 3.53, a normal `query_only` connection closing last rewrote `records.sqlite` and
  deleted the `-wal`, `mode=ro` left both byte for byte, and `immutable=1` missed committed WAL rows
  (`tests/test_sqlite_read.py` keeps the check, the 3.11 path on every Python). `legacy_store` drops its
  `mode=rw` fallback on 3.11, so a WAL store-v3 without its `-shm` in a read-only folder isn't read there. The lock
  pins NumPy 2.4.6, SciPy 1.17.1 and contourpy 1.3.3 (their last 3.11 releases) for 3.11 alone; every 3.12+ pin
  is as before. Before: 60 failures on 3.11, about 50 of them `setconfig`.
- [x] **pandas was held below 3.1** (2026-12-16, HeLabCore Python range PR). pandas 3.1.2's `read_csv` raises
  `ValueError: could not convert string to float: '\x00\x00\x00\x00'` on a TXY with NUL bytes in it (an
  interrupted write), so the whole shot failed. pandas 3.0.6 was worse in one case: it cut a field at its first NUL,
  so `0.2,0.0\x00\x00,0.005` (a number written as far as `0.0`) read as a complete, wrong row. Fixed 2026-12-16
  (NUL-tail PR): `io_ops/infra.txy_frame`, used by both readers (`infra._read_txy_file`, `txy_cache.txy_array`),
  turns every line holding a NUL into `,,` (three NaN, dropped and flagged as before) and the cap is gone; lock
  pandas 3.1.2. `test_txy_files.py::test_a_line_with_nul_bytes_reads_as_one_nan_row` (9 cases) fails on the old
  reader under pandas 3.0.6 and 3.1.2 and passes with the fix.
- [x] **Data cached before the NUL fix kept its cut numbers** (2026-12-16, Codex and Copilot on the NUL-tail and
  3.11 PRs). Checked under pandas 3.0.6: `2.25\x0079,2,3` read as the row (2.25, 2, 3) and `0.2,0.0\x00\x00,0.005`
  as (0.2, 0.0, 0.005), in a shot not flagged problematic; a NUL at a line's end left NaN there, flagged as
  now. The fix changes what a file reads as without changing its fingerprint (size, mtime), so a disk cache,
  data held from a cached read, and a disk-cached analysis result made before it kept those rows. Fixed
  2026-12-16 (PR #6): a saved dataset's or store-v4 view's `info` records the reader (`txy_reader`,
  `infra.TXY_READER` = 2). A cache without it serves a cached read as before (unchecked, as always), but its
  quick check doesn't apply and the next load reads every shot again from its TXY file, held shots too unless a
  load of this session read them (`memory_check`), and saves them, store-v4's layer entries replaced even where
  the shot's key and flag are unchanged (`Access.write(replace=)`). The result cache's environment names the
  reader, so a result saved before is shown as outdated ("txy_reader ? → 2") and run again. A cached read of an
  older reader's data says which reader made it (the loaded event's `txy_reader`, `Provenance.txy_reader`), and
  a result made from it offline is keyed by that reader, so it is never found for the data read again under the
  same fingerprints (Codex on PR #6; `test_result_cache_keys.py`). Each folder is
  read in full once after the update. `test_txy_loading.py::test_a_cache_an_older_txy_reader_saved_is_read_again_once`
  (store-v3 and store-v4) fails without the fix.
- [x] **Four tests failed at teardown on Python 3.12 or 3.14 only** (`test_folder_icons`, `test_live_check`,
  `test_gui_responsiveness`, `test_test_isolation`): `no_real_data`'s teardown globbed the refusal folder while the
  test's failing `os.stat`/`os.scandir` fakes were still patched in, and `Path.glob` calls them on 3.12 and 3.14 but
  not on 3.13. Fixed 2026-12-16 (Python range PR): the teardown lists the folder with the real `os.listdir`.
- [x] **The folder cache lost the order of quick events on Windows with Python 3.12** (17 tests, PR #3's first
  CI): there `time.monotonic()` is `GetTickCount64`, 15.6 ms ticks, so a job created just before a Clear had the
  same time as the Clear and its late result restored the badge (`job.created < cleared_at` was false). 3.13
  reads `QueryPerformanceCounter`. Fixed 2026-12-16: the folder cache stamps with `utils/order_clock.stamp()`,
  monotonic but strictly increasing; tests name folders with `uuid4` instead of `time.monotonic_ns()`, which
  repeated. Reproduced on Linux by flooring the clock to 15.625 ms: 17 failed before, all passed after.
- [x] **The in-app updater would refuse every update to the 3.12-and-up lock except on 3.12** (found 2026-12-16
  by the Codex review of PR #5, reproduced with `test_updates_updater`'s temporary repository): `updater.python_minor`
  reads the `--python-version` in uv's lock header as the one Python a version runs on, and the universal lock's
  is the oldest it covers. The updater runs from the checkout it updates, so released ones (up to 0.0.8) would
  have refused on 3.13 and 3.14. Fixed 2026-12-16 (Python range PR): the lock is compiled with `--no-header`, and
  the updater refuses only a version whose `setup.py` `python_requires` is newer than the running Python (a lock
  with a header still pins its one Python, as up to 0.0.8). The test with this checkout's own lock and `setup.py`
  as the new version fails on the old lock.
- [ ] `test_quit_confirms.py::test_quitting_with_nothing_to_save_closes_within_a_second` reran once on Windows,
  Ground CI 41578243240 (Tests 2/3, job 125726739543, `dcc02d8`, 2026-11-03): `assert (673.46 - 672.26) < 1.0`,
  quitting took 1.2 s; passed on rerun. The first Ground run with store-v4 on by default (the switch-on landed
  `92f9d1a`); "Disk cache inventory: Cancelled" was logged just after. Unchecked whether store-v4's quit path
  (the inventory, `raw_fill`) adds the time or the runner was busy. Again on Windows, Ground CI 41597667363
  (Tests 2/3, job 125788785096, `413b2a0`, 2026-11-03): reran twice, `assert (674.56 - 671.49) < 1.0`, quitting
  took 3.07 s; passed on the second rerun. Again on Windows, Ground CI 41750756742 (Tests 2/3, job 126315040588,
  `25f3ae6`, dev/v0.0.9's first run, 2026-11-04): `assert (911.83 - 910.77) < 1.0`, quitting took 1.06 s;
  passed on rerun. Again on Windows, `agent/quick-fixes-10` CI 41762330085 (Tests 2/3, job 126352703916, `feb9985`,
  2026-11-04): `assert (692.18 - 691.02) < 1.0`, quitting took 1.15 s; passed on rerun. All four on Windows Tests
  2/3 since store-v4 went on.
  Again on Windows: Ground CI 42031225750 (Tests 2/3, job 127257995304, `90d8d9b`, 2026-11-06), passed on rerun.
- [ ] `test_quit_confirms.py::test_the_watch_ends_a_process_left_running_with_its_exit_code` reran once on Windows,
  Ground CI 42621021439 (Tests 2/3, job 129172975176, `0de469b`, 2026-11-09): `assert [] == [3]` at line 37, the
  quit watch (`quit_watch.exit_soon`, grace 0.05 s) hadn't called its exit within the test's 5 s `join`; passed on
  rerun. First sighting. The bug review of `f844c0f..0de469b` (RV-7) found it slow, not blocked: the worker's
  own thread dump shows the watch inside `still_running()`'s `traceback.format_stack` (its "still running"
  warning came 8 s after the test started), and no console-tee thread alive; conftest turns the tee off in test
  processes, and the tests that start one do it in child processes. Fixed in `bfe4009` (`join(30)`; merged
  `fc58b51`): close once a few Windows CI runs pass without it.
- [ ] `test_updates_updater.py::test_a_moved_tag_is_refused` passed the 100 s `faulthandler_timeout` in a local full
  run on Ground (`fc58b51`, `-n 12`, 2026-11-10): "Timeout (0:01:40)!" with the test in `subprocess`'s
  `_execute_child`, starting `git` (`_git`, line 79, from `detach_at_tag`); it then passed, no RERUN. A `git` start
  that took over 100 s under load; first sighting, cause unchecked.
- [ ] `test_updates_updater.py::test_releases_mode_checks_out_the_tag_and_restarts_into_it` reran once on macOS py3.14,
  `fix/lock-look-clash` CI 50966000504 (Tests 2/3, `7f705c7`, 2026-12-22): its worker gw0 died ("node down: Not properly
  terminated") in the `lab` fixture, in `subprocess`'s `_execute_child` starting `git` (`_git`, from `commit`), before
  the updater ran; passed on gw4. The worker had Qt WebEngine and analysis threads running. Cause unknown; perhaps
  the same place as the entry above.
- [ ] `test_updates_launch.py::test_a_helab_the_updater_started_shows_that_updates_outcome_on_this_start` reran once
  on Windows, `review/v0.0.9-0de469b` CI 42757504516 (Tests 3/3, job 129635247309, `58abfdb`, 2026-11-10):
  `waitUntil timed out in 15000 milliseconds` at line 234 (the "updated to …" notice); passed on rerun. First
  sighting; that branch doesn't touch App updates. Cause unchecked.
- [ ] `test_presets_window.py::test_a_live_off_preset_turns_live_off_in_a_real_tab` reran once on Ubuntu, Ground
  CI 41597667363 (Tests 3/3, job 125788785411, `413b2a0`, 2026-11-03): `waitUntil timed out in 30000 milliseconds`;
  passed on rerun. That job ran runner image ubuntu-26.04 20261021.618. Cause unchecked.
- [ ] `test_txy_sources.py::test_a_load_whose_last_used_mark_times_out_still_returns_its_shots` reran once on
  Windows CI 41561765280 (Tests 3/3, job 125673863803, `agent/v4-switch-on` `23134c0`, 2026-11-03):
  `assert took < 5.0` failed at 5.52 s (the load with the converted-TXY index held by another writer, which must
  not wait out the index's 10 s busy timeout); passed on rerun. **Not timing slack:** dev/v0.0.8's own CI at
  `9f92daf` (run 41490153371, job 125430855984, switch off) reran it at 10.408 s, the index's 10 s busy timeout
  rather than the 200 ms wait the test pins (found by Vault, 2026-11-03; that run's RERUN wasn't recorded at the
  time). So on Windows some open of the converted-TXY index during a load isn't bounded by the 200 ms wait, and a
  load can stall ~10 s while a conversion holds the index: `helab_txy`/`provenance`, not caching v2's code.
- [ ] `test_convert_helab.py::test_watch_converts_new_shots_and_stops_on_ctrl_c` reran once on macOS CI
  41561765280 (Converter backends, job 125673863875, `23134c0`): `helab convert --watch` ended with -2 (killed
  by the SIGINT) instead of 0 ("Stopped"); passed on rerun. The SIGINT reached the process when Python's default
  handler wasn't the converter's (before it was set, or after it was reset); unchecked. Vault: the loop catches
  `KeyboardInterrupt` around `convert_folder` and the sleep, nothing in helab resets SIGINT, 15/15 local passes,
  none in dev's last 8 runs; the watcher's cache options carry `store_v4`, so the switch-on can reach it. Again
  on Ubuntu CI 41622979011 (Converter backends, `agent/followups` `fdd895c`, "rerun reasons": `AssertionError:
  assert -2 == 0` from `wait(20)`), passed on rerun; that branch changed only `--output`'s parsing. Next
  step: put the watcher's stderr in the assertion message.
  Again on Ubuntu CI, `agent/folder-info` 41998150471 (Tests 3/3, job 127146449450, `4dd31db`, 2026-11-05), passed on
  rerun. Again on Ubuntu py3.11, `feature/update-progress` CI 50984888693 (Tests 3/3, `22eb260`, 2026-12-22): -2 again,
  passed on rerun and 12 of 12 alone on macOS.
  Again on Ubuntu: Ground CI 42031225750 (Tests 3/3, job 127257995388, `90d8d9b`).
  Again on macOS: Ground CI 42486811905 (Converter backends, job 128750416374, `61f5832`, 2026-11-08), `assert -2 ==
  0` from `wait(20)`; passed on rerun.
- [ ] `test_live_plots.py::test_each_plot_keeps_its_scripts_minimum_size[Scatter3D]` reran once on
  Windows CI (run 40808815122, `agent/txy-followups` `ec1338a`, group 1/2), no reason in the log (a
  worker crash?); passed on retry. Also a macOS local worker crash (gw2, `agent/txy-index` `0f69731`,
  2026-10-30). Likely the QtWebEngine crash below. Again: gw2 on `agent/plot-library-crash` CI 41483861898
  (`34e6452`, Windows Tests 1/2, job 125409160738; no faulthandler output, a native crash), passed on retry.
  Possibly the empty-argument `QApplication` of the Plotly deaths (Fixed below, `b0eb914`; its 3D scatter is a
  Plotly web view); unchecked: if it recurs on a branch with `b0eb914`, it isn't, and its worker's file order
  is the next thing to read (Quick Fixes 9).
- [ ] **QtWebEngine crashes xdist workers** (the Plotly and Scatter3D entries here):
  `test_accessible_names.py::test_every_script_and_each_library` crashed its worker once in a local
  full run (2026-10-30, `agent/smoke-ready`), passed on rerun; macOS's crash report gives the
  mechanism the other entries lacked: **SIGTRAP (EXC_BREAKPOINT) on a QtWebEngineCore thread** (a
  Chromium check failing, frames all in QtWebEngineCore under an NSRunLoop source), not Python or
  HeLab's code. That test now closes each web-view plot once walked (at most one renderer open).
  A second mechanism, now fixed (below): a SIGSEGV on the main thread when a Plotly plot's dock was
  deleted; some of these worker crashes may have been it. A third, fixed too (below, `b0eb914`): a
  `QApplication` made with no program name, which made QtWebEngine end the process at the first web view.
  Watch whether they recur after `c104502`.
  They do: `test_accessible_names.py` crashed its worker on Ground CI 41100591971 (Windows Tests 1/2, job
  124217404251, gw0, `371751d`), PR CI 41095142656 attempt 1 (macOS Tests 1/2, `8ccc0be`) and PR CI
  41104589243 (macOS Tests 1/2, job 124231159424, `92c532b`); each passed on rerun (2026-10-31). Those
  `test_accessible_names` deaths are not the empty-argument cause: no such fixture ran on those workers before
  them (Quick Fixes 9), so the SIGTRAP stays open. (The `[values2-Plotly-TxyHistograms]` abort once listed here
  was that cause: Fixed below.)
- [ ] `test_raw_fill.py::test_files_not_settled_wait_and_a_fill_yields` reran once on Windows, Ground CI 42765698387
  (Tests 1/3, job 129661620867, `70df9e6`, 2026-11-10): `assert (4, 0) == (3, 1)` at line 118, the shot written
  with the current time saved instead of waiting; passed on rerun. First sighting. Likely the runner: the test
  writes `d4.txt` with `mtime=time.time()` and expects it unsettled under a 5 s settle time, so a fill that
  starts over 5 s later finds it settled. Unchecked; a fix would date it in the future or patch the clock.
- [ ] `test_gui_responsiveness.py::test_timeout_retry_releases_dead_helper_slot_while_artifact_reader_is_blocked[2]`:
  `waitUntil timed out in 3000 milliseconds` at line 292 (the `finally`'s wait for the killed fake
  helpers to exit after `service.shutdown()`), on Windows CI run 40803552596 (`agent/txy-ship`) and
  once locally on macOS; passed on retry. Again on Windows: Ground CI 40861772277 (`9f0b21f`) and
  `agent/txy-index` CI 40874212130; Ground CI 40988453930 (`c492242`, Windows Tests 1/2) and 41000437956 (`43cb202`);
  the `[1]` case on Windows, `agent/ui-polish` CI 41005221588 (same line); `[2]` on Ground CI 41164525298
  (`82c9db3`, Windows Tests 1/2, job 124429158185); `[1]` on Ground CI 41374704252 (`0406a1d`, Windows
  Tests 2/2, job 125052359778); `[1]` on `agent/caching-v2` CI 41375836115 (`84ccaeb`, Windows Tests 2/2,
  job 125055805809); `[1]` on Ground CI 41443833629 (`a0bc26d`, Windows Tests 2/2, job 125272121356);
  `[1]` on `agent/caching-v2` CI 41446828628 (`4c7199d`, Windows Tests 2/2, job 125282060253) and CI
  41459782803 (`fa7884f`, Windows Tests 1/2, job 125325725282). A candidate: 3 s under load. Quick Fixes 9's
  guess (not checked): an earlier test's helper start entering this test's process-wide `Popen` fake, which
  A46.1 (`6fa8cd9`, `this_tests`) would stop; all three sightings above ran without A46.1, so keep it open
  until CI runs with it say. None in Quick Fixes 9's Ground runs since A46.1 (CI 41455114540 to 41493818761, all
  job logs read).
  Again in a local full run on macOS (2026-12-22, `[2]`).
- [ ] `test_plot_backends.py::test_2d_plots_draw_with_every_library[values1-Matplotlib-CountsPerShot]`: worker
  gw1 crashed on `agent/txy-index` CI 40883472651 (job 123480992297); passed on retry. Split from the Plotly
  cases' entry (Fixed below): no web view here, so not their cause. Cause not found.
- [ ] `test_root_discovery.py::test_volume_check_alone_refreshes_hints_without_visiting_markers`:
  xdist worker gw2 crashed on macOS CI 40866574094 attempt 1 (job 123422851726, `agent/txy-index`
  `9691873`; `INTERNALERROR> AssertionError: (…, <WorkerController gw2>)`, exit code 3, no RERUN);
  attempt 2 passed; it also reran on macOS in CI 40879735789 (job 123467827712). The test patches
  `os.lstat` for the whole process; an unraisable reached pytest's hook, whose `tracemalloc_message`
  ran coverage's `canonical_filename` → `os.path.realpath` → the patched `lstat` → `Failed` inside the
  hook. Fix: patch the name the code under test calls (`data_roots`' or `infra`'s), or `gc.collect()`
  before patching. The collected object may have been one of the tests' leaked connections (fixed,
  `46f481f`, below); the patch-the-name fix still stands.
  Again on macOS: `agent/app-updates` CI 42026547431 (Tests 1/3, job 127242189697, `235859d`, 2026-11-05), setup and
  teardown, "visited a source folder" from its process-wide `os.lstat` patch; passed on rerun.
- [ ] `test_folder_cache.py::test_scan_reports_cached_children_without_loading_or_probing_them`: reran
  once on Windows CI 40894080358 (job 123518429856, `agent/txy-index` `1b71c37`): `assert scanned ==
  [str(root)]` at line 1155, with a `helab_io_…` temp folder first. Its process-wide `os.scandir` patch
  caught `IOService.release`'s `shutil.rmtree` on the "HeLab-artifact-cleanup" daemon thread
  (`io_service.py:963`), the same trap as the fixed `test_folder_summary` entry below. Fix: record
  only the test thread's calls (`threading.get_ident()`) or paths under `tmp_path`.
- [ ] `test_folder_summary.py::test_cached_scan_age_and_failed_refresh_retain_counts` fails across
  midnight UTC: 3 RERUNs on Windows CI 40975825607 (job 123803535756, `agent/txy-index` `c6277f0`):
  `assert '2026-10-29' in 'Last successful status scan: 2026-10-30 00:00:19 …'` at line 286. It takes
  the expected date from a timestamp ~35 s before the scan the tooltip shows. Fix: the date of the time
  the tooltip shows, or a frozen clock.
- [ ] `test_folder_summary.py::test_visible_scans_follow_scrolling_without_prefetching_offscreen_folders`:
  `all(...)` False at line 868 over the pending scan requests, once in a local `-n 12` full run
  (2026-10-31, Ground `dev/v0.0.7` `01ce35f`, Quick Fixes 7 round 6); passed on rerun. Cause not found.
- [ ] `test_presets_window.py::test_applying_a_live_preset_in_a_real_tab_starts_live_once_listed`:
  `waitUntil timed out in 30000 milliseconds` at line 104, Windows Tests (1/2), PR CI 41087162687 (job
  124171347360, `b836b56`, 2026-10-31); passed on rerun. Cause not found.
- [ ] `test_root_gui.py::test_the_gui_never_writes_the_saved_file_itself`: xdist worker gw0 crashed
  once on macOS CI (run 40790093719, `agent/quick-fixes-5` `ed0635c`, job 123172940859, 2026-10-29);
  passed on its rerun. Again: gw2 on Ground CI 41161254527 (Windows Tests 2/2, job 124419124616,
  `f128623`; "node down: Not properly terminated", a stack at line 449), passed on gw4. Again: gw3 on
  `agent/caching-v2` CI 41386150963 (`df17761`, Ubuntu Tests 2/2, job 125087377900), passed on retry. Again on
  `agent/activity-window` CI 41810647028 (`de386d2`, macOS Tests 1/3, job 126508807739), passed on retry; its
  faulthandler stack shows a likely cause: `ManualMarkerDialog._result`'s modal `QMessageBox.warning`
  (`DataRootDialogs.py:235`), shown for the cancelled marker save during the test's `service.shutdown()`. Fix
  proposed by the Activity Window floor: close the dialog before the shutdown in the test, or show the warning
  without a modal loop (`open()`), as the converter's questions do.
- [ ] `test_io_lanes.py::test_tab_switch_moves_work_to_background_and_requeued_load_reuses_ram_shots`:
  `KeyError: 'memory'` at line 262 (the requeued load's payload had no RAM shots), macOS Tests (3/3) on
  Ground CI 41660788301 (job 126003261256, `3ab75b2`, 2026-11-03); passed on rerun. Likely cause, not
  confirmed: the test puts three messages and calls `IOService._tick()` once, and a tick stops after
  8 ms, so on a slow runner the `shot` message can still be queued when the tab switches. Probable fix:
  tick until `service.messages` is empty.
- [ ] `test_gui_responsiveness.py::test_stalled_process_keeps_heartbeat_and_shutdown_responsive`:
  `assert 0.2199… < 0.2` (line 228) on macOS CI (run 40764414177), passed on retry.
- [ ] `test_gui_responsiveness.py::test_real_helper_loads_data_and_refresh_replaces_changed_data`: Windows CI
  41758844145 (`agent/quick-fixes-10` `be2f0e5`, Tests 3/3, job 126341477058, 2026-11-04), one RERUN, passed on
  rerun. The `waitUntil` (15 s) at line 788 timed out once, with real helper processes. That job took 12 min 43 s;
  the other Windows groups took about 7–10 min, so a slow runner is likely. The branch didn't touch the test's
  path. Cause not yet found.
- [ ] Tests that `chdir` while helpers can start: a helper inherits the working folder, which its
  `helab.utils.constants` lists as a developer's data folder (`DEV_POTENTIAL_DATA_PATHS`), so the source
  guard refuses it outside the temp folder and the checkout. `test_window_icon_is_found_from_any_launch_folder`
  now leaves `tmp_path` right after building the window (Quick Fixes 4), which narrows the window but
  doesn't close it. Fix: A13.1.
- [ ] A test that closes a real main window leaves the app-wide IOService closed in
  `io_service._service`, its retired requests never forgotten (timer stopped), until the next
  `get_io_service()` replaces it; and a live app-wide service (and its FolderCache) lasts the
  worker's run, so its timers and helpers can work against later tests' private stores. Tests
  should start each with a fresh or quiesced app-wide service, but a closed one must not simply be
  reset: wait for its old helpers' exits first (`cache_busy()`), or their store may still be open
  (found by `agent/quick-fixes-3`, Feeler's review, 2026-10-27).
- [ ] macOS CI on `dev/v0.0.7` (run 40679555921, job 122786573479, `7b82c9d`, 2026-10-28) was
  cancelled at ~20 min (earlier macOS jobs took 5–6 min):
  `test_correlations.py::test_fifty_shots_of_two_thousand_events_take_seconds` reran 5× then
  failed; `test_folder_summary.py::test_disk_cache_summary_tracks_shared_save_completion[cache_saved]`
  reran 3× (cause found and fixed by Quick Fixes 5, below in Fixed); `test_correlations_plot.py::test_back_to_back_pairs_peak_at_zero_with_the_trap_origin`
  and `test_analysis_gui.py::test_another_library_draws_the_plot_again_without_a_rerun` reran once
  each. Four "Timeout (0:01:40)!" dumps (one in `test_g2_zero_error_matches_its_scatter`) and
  crashed workers gw0 and gw1. The same tree (`e75a105`) passed every job in run 40679110506
  minutes earlier, so a slow runner with timing-sensitive, compute-heavy tests is likely; cause
  not found.
- [ ] **matplotlib's font cache build passes the 100 s `faulthandler_timeout`** on a fresh CI runner,
  killing the xdist worker ("node down: Not properly terminated", then "worker crashed"; it passes on
  rerun, the cache built). Windows: Ground CI 41031678338 (`da76ced`, Tests 1/2, job 123982721538, gw0),
  `test_accessible_names.py::test_every_script_and_each_library` at line 375 switching Counts per shot to
  Matplotlib: the main thread in `font_manager._load_fontmanager` → `addfont` (the first `matplotlib.figure`
  import, from `backends.mpl_figure`), GUI stalls logged at 24, 54 and 84 s. macOS: the `agent/txy-packaging`
  entry below (`_get_macos_fonts`). So that test's worker crashes are not all QtWebEngine's or the fixed
  Plotly SIGSEGV. Candidate fix: build the font cache before the tests (a CI step importing
  `matplotlib.font_manager`, or once in conftest at session start).
- [ ] macOS CI on `agent/txy-packaging` (run 40765484151, `e2f3e14`, 2026-10-28): the test job was
  cancelled at its 20-min limit on both attempts, so neither printed its summary or rerun reasons
  (job logs read 2026-10-29 with `gh api …/actions/jobs/<id>/logs`). Attempt 1 (job 123091397883):
  `test_analysis_gui.py::test_another_library_draws_the_plot_again_without_a_rerun` reran after
  its worker gw0 crashed ("node down: Not properly terminated"), following a 100 s faulthandler
  dump with the test at line 581 inside matplotlib's font cache build
  (`font_manager._get_macos_fonts`); `test_convert_helab.py::test_heartbeats_while_computing_stop_after_the_budget`
  reran once. Attempt 2 (job 123103873970): the same font-cache dump in the same test, which then
  passed; `test_convert_helab.py::test_a_hung_backend_stops_sending_heartbeats` reran twice;
  `test_correlations.py::test_g2_zero_error_matches_its_scatter` reran after worker gw3 crashed;
  `test_live_plots.py::test_a_following_correlations_plot_counts_only_new_shots_and_skips_its_bootstrap`
  reran 5× and then **failed** (reason lost; cause found and fixed 2026-12-23: an earlier test of the same
  worker had closed a Correlations plot with the same number, so nothing was kept for this one). The two heartbeat tests' cause was found and fixed
  later (Quick Fixes 5, Fixed below); the packaging floor then moved the compiled backends to
  their own job, after which macOS tests took 4–11 min again. The other two: cause not found.
  For `test_another_library…`, also in the 2026-10-28 run below, a slow runner building
  matplotlib's font cache is likely.
- [ ] `test_live_testdata.py::test_convert_watch_converts_a_run_as_it_arrives`: the watcher stopped converting,
  pytest-timeout's "Timeout (0:01:40)" dump showing the test in `wait_for` (line 240) waiting for `helab convert
  --watch` to convert a shot, then the worker died ("node down: Not properly terminated"), on Windows CI
  41459782803 (`agent/caching-v2` `fa7884f`, Tests 1/2, job 125325725282); passed on retry. It takes 6–10 s in
  every other run read that night (15 runs on three OSes); caching v2's stage 3 can't reach it (the watcher runs
  `convert_cli` and `io_ops/convert.py` in store-v3, which import nothing stage 3 changed). Cause not found: the
  watcher's log isn't kept when the worker is killed. Next step: fail `wait_for` with the watcher's log before
  pytest-timeout (Vault's handoff, 2026-11-03).
- [ ] `test_left_widgets.py::test_a_teardown_that_raises_still_deletes_the_web_views`: line 80's `assert "3
  passed, 2 errors"` failed because the inner run printed `.E.E.E` (its third test, `test_after_it`, also errored
  at teardown), on Ubuntu CI 41459782803 (`agent/caching-v2` `fa7884f`, Tests 2/2, job 125325725389); passed on
  retry; the rerun reasons cut the rest of its output. The inner run is PyQt6 QtWebEngine views and the test
  conftest only, no HeLab I/O. Likely the QtWebEngine teardown flakiness of the "QtWebEngine crashes xdist
  workers" entry; not pinned (Vault's handoff, 2026-11-03).
- [ ] `test_dash_server.py::test_stop_frees_the_port`: `assert 56278 == 56276`, once in a local full run on the
  Live Scripts floor (2026-11-03, other floors' suites running on the same Mac); passed on rerun. `free_port()`
  picks a port and the server binds it later, so another process can take it in between and the server falls
  back to the next free port (earlier sessions saw it too: 2026-10-20, -21, -22). Again in a local full run on macOS
  (2026-12-22, `61212 == 61210`). Fix: bind and hand the open
  socket over, or retry with a new port when `start()` returns another (Live Scripts' A~6).
- [ ] **Ubuntu CI 41468043383 attempt 1** (`agent/live-scripts` `74b79b3`, Tests 1/2, job 125354149828, cancelled at
  its 20-min limit, 2026-11-03): `test_cache_admin.py::test_failed_listing_history_write_keeps_the_listing_guard`
  failed 6 times on gw0 from 15:08:18 (about 5 s an attempt, 0.4 s normally), then gw1 from 15:08:52 failed every
  test left to it 6 times at about 35 s an attempt, each its `WAIT = 30_000` for a save that never completed
  (`test_result_cache_badge`'s save test; `test_result_cache_plots`' outdated `[script]`/`[data]`,
  `ends_unshown[cancelled]`, `live_reruns_are_never_saved`), until the cancel: 43 RERUN lines, no reason, no
  summary. Attempt 2 green; the guard test alone 15 of 15, and both workers' orders replayed in one process pass;
  no disk, memory or file-limit message. It looks like that runner's helper subprocesses getting nothing done
  from 15:08; not proven (Lumen's A~7, Quick Fixes 9's hunt). A run cut short now keeps its reasons: live
  `RERUN REASON` lines (`1ca5baa`), `--session-timeout` (`457debc`) and the junit.xml artifact (`5324a7f`).
- [ ] `test_cache_first.py::test_a_server_clock_ahead_of_ours_keeps_the_quick_check[cached]`: the test's in-process
  load sat in SQLite's `COMMIT` (`cache_store.transaction`, under `start_dataset_job`, `loading.py:289`) for over
  100 s, faulthandler's dump at 100 s, then the worker killed at `--timeout=120` (reported "(???)", a dead worker),
  on Ground CI 41476107464 (`f534ede`, Windows Tests 1/2, job 125382190106); passed on retry. The store is the
  test's own and SQLite's busy timeout is 30 s, so a file-system stall on the runner or a long wait behind another
  process is likely; not reproduced (Quick Fixes 9).
- [ ] `test_live_testdata.py::test_a_run_replayed_into_live_is_converted_once_per_shot_as_matlab_did`:
  pytest-timeout's "Timeout (0:01:40)", then "node down", on `agent/caching-v2` CI 41476804254 (`6b00cb0`, Windows
  Tests 2/2, job 125384496288); passed on retry. The dump: the test's own `run_convert` → `convert_folder` →
  `finish` → `write_atomic` → `pin` → `provenance.record` → `_write` → `_patient` → `_transaction`, waiting at
  `BEGIN IMMEDIATE` (`provenance.py:346`) on the converted-TXY index's lock. Each `_patient` waits at most
  `BUSY_SECONDS` (10 s), so another connection to that test's own index held it for most of 100 s. The switch was
  off and neither `provenance.py` nor `io_ops/convert.py` had changed on that branch; not pinned (Vault's handoff,
  2026-11-03).
- [ ] `test_live_io.py::test_a_live_check_pauses_background_work_only_while_it_reads`: `waitUntil` timed out
  (10 s) at line 136, once in a local full run under a load average of ~37 (Ground, Quick Fixes 9, 2026-11-02,
  before `e8a28a1`); passed on retry and 5 of 5 alone. Cause not looked into. Again on Windows CI, same line:
  `agent/docs-a54-1` 41587185042 (Tests 2/3, job 125755380835, `9631294`) and Ground 41595342227 (`dc86412`),
  both passed on rerun (2026-11-03).
  Again on Windows CI, `agent/folder-info` 42001112700 (Tests 2/3, job 127156351562, `9da2bee`, 2026-11-05),
  line 125.
- [ ] `test_live_convert.py::test_a_conversion_refused_offline_stops_auto_convert_and_says_so` (both cases): macOS CI
  on `agent/quick-fixes-10`, 41758844145 (`be2f0e5`, Tests 1/3, job 126341476955, `[as it comes]`) and 41770471113 (`1ab4864`, Tests 2/3,
  job 126378820117, `[a Live check comes due while offline]`), one RERUN each, passed on rerun. The `waitUntil` (5 s)
  at line 626, for the conversion's "not while working offline" error after `_convert_tick` while offline, timed
  out. It predates the branch: it reproduced once on the base `bd349ec` under overload (1 of 15 passes, `-n 4`
  against 32 CPU burners on 16 cores, `--reruns 0`), and the code path (`_convert_tick` → `FolderCache.convert` →
  `submit` → IOService's offline refusal → `_convert_event`) is unchanged by the branch; none of 147 macOS Tests
  jobs in 43 other recent runs (2026-11-03 to 04) reran it. In the base failure's teardown a pending "Volume
  verification" job and a "Disk cache convert_prefs" read were cancelled: check whether the conversion waits
  behind them while offline instead of being refused at once (Rivet's hypothesis, unconfirmed). Cause not yet
  found (Quick Fixes 10's handoff).
  Again on `agent/activity-window` CI 41818074716 (`a2f040f`, macOS Tests 2/3, job 126533965855, `[a Live check comes due
  while offline]`), passed on rerun. The branch's AW-5 change (`384f93f`) to `_convert_event`'s offline branch sets
  `convert.error`, which line 626 waits for, before `_convert_stopped`, and the offline answer still comes from
  `FolderCache.submit`'s single-shot path; the Reviewer ran it 12 times under 16 CPU burners with `--reruns 0`,
  all passing.
  Again on macOS: Ground CI 42031225750 (Tests 1/3, job 127257995260, `90d8d9b`, the `[as it comes]` case).
- [ ] `test_live_convert.py::test_turning_auto_convert_off_stops_new_conversions`: one RERUN on Windows Python 3.12
  (PR 20's CI 50800297837, Tests 1/3, `3daefef`, 2026-12-21), passed on rerun. The `waitUntil` (5 s) at line 281, for
  the conversion that the Live tick after `cycle()` should queue, timed out. It looks like the coarse-clock case fixed in
  `test_live_stall` (PR 20) and `test_a_converted_shot_asks_for_lives_next_check` (PR 16): a tick that reads the
  conversion's interval as not over sends its check alone. Not confirmed: with `explorer_live`'s monotonic clock
  quantised to 15.625 ms it passed 6 of 6 runs on Linux. Cause not looked into further.
- [ ] `test_live_stall.py::test_a_check_started_between_an_answer_and_its_done_is_its_own[during the check-coarse-clock]`:
  one RERUN on Windows Python 3.11 (PR 22's CI 50955058050, Tests 2/3, `77e1656`, 2026-12-22), passed on rerun and 4 of 4
  on macOS. The follow-up check listed no new TXY (`[] == ['d_txy_helab_m19v1_1.txt']`), so PR 20's fix to this test
  isn't the whole story. It covers the lab's Live stall. Cause not looked into. Again on Windows, the same failure: py3.11
  in PR 39's CI 51455605983, and its `after its answer` case on py3.11 (PRs 31 and 36) and py3.12 (PR 41's CI 51467692615).
- [ ] `test_external_scripts.py::test_stopping_a_runtime[cancel]`: one RERUN on Windows Python 3.13 (`main`'s CI
  50960478910, Tests 3/3, `0093245`, 2026-12-22), passed on rerun. The run's temporary folder still existed once the run
  had ended. `ExternalAnalysis.compute` ignores cleanup errors, so a file Windows still holds just after the program is
  killed would leave the folder behind (inferred, not checked).
- [ ] `test_load_queue.py::test_an_automatic_load_waits_for_the_selection_to_settle_only_while_loads_are_busy`:
  one RERUN on `agent/activity-window` CI 41794579242 (`a141e60`, Ubuntu Tests 1/3, job 126455595537):
  `assert explorer.settling` at line 674, right after a third folder is selected while the second's load is busy;
  passed on rerun. The test drives `FolderExplorer` only, with real settle timers (`SETTLE_MAX` 1.0), so the wait
  probably ended before the assertion on a slow runner. Cause not confirmed.
- [ ] `test_gui_responsiveness.py::test_rendering_never_reads_filesystem_or_disk_cache`: two RERUNs in one local
  run on `agent/activity-window` (`d4593c8`, teardown and then its rerun's setup): `AssertionError: GUI rendering
  performed I/O` raised in a thread (pytest-qt's "Failed to process unraisable/thread exception"); not reproduced
  in 3 more runs. Probably a thread another test left behind (a helper's artifact cleanup, `shutil.rmtree`),
  started during the test and counted by `this_tests` as its own. Fix proposed: count only threads the test's
  own service starts.
- [ ] `test_result_lifecycle.py::test_save_x_eviction_of_the_same_key_before_its_transaction_saves_the_newer_copy`:
  `waitUntil` timed out (30 s) at line 71, in the same local run as the entry above (load ~37); passed on
  retry and 5 of 5 alone. Cause not looked into.
  The sibling `test_lookup_x_eviction_of_another_result_shows_it_from_disk` timed out the same way (30 s at line 71, the
  `saved_plot` helper) in Tally's review run on `agent/folder-info` (`f57629c`, 2026-11-05, a slow run: 4m13s against
  2m38s), and passed on rerun.
- [ ] `test_live_plots.py::test_a_floating_plot_runs_and_follows_with_its_settings_in_its_window`
  reran once on macOS CI (run 40260284152): `'completed' == 'cancelled'`. Cause unknown
  (`sessions/2026-10-28-claude-v0.0.6-checks/audit.md` #23, 2026-10-28). Again in a local full
  run on Ground (Quick Fixes 8, 2026-11-01, Rivet's handoff). Again on Ubuntu: Ground CI 41567847672 (Tests 1/3,
  job 125693660872, `5878bd2`, 2026-11-03), the same `'completed' == 'cancelled'`, passed on rerun. Again on macOS:
  `review/v0.0.9-0de469b` CI 42757504516 (Tests 1/3, job 129635247356, `58abfdb`, 2026-11-10), passed on rerun (that
  branch made `AnalysisInstance.job_id` a property whose setter only enables the memory row's Cancel). Again in a
  local full run on macOS (`release/v0.0.11a1`, 2026-12-22); it passed on rerun and 3 of 3 alone.
- [ ] `test_analysis_gui.py::test_scatter_from_the_panel` (a Dash/web-view plot) reran in local
  full runs on 2026-10-20 (`dld-d7` and `refactor-prep` handoffs); it passed on retry and alone.
  Cause unknown (audit #16, 2026-10-28).
- [ ] `test_plot_settings_panel.py::test_activation_sources` reran once on macOS CI; it didn't
  fail in 60 local runs under load (2026-10-21). The Windows rerun was the web-view crash
  (fixed); the macOS rerun (`f9faefd`) was a teardown failure, cause unknown, and 160 local
  runs passed. CI now prints rerun reasons: read them at its next rerun (2026-10-22). No rerun
  in the 23 CI runs to 2026-10-23; a frameless Qt exception there now names where the event
  loop ran (`e326fdf`).
  No rerun in the 36 test jobs since 2026-10-23 (Quick Fixes 2). Its macOS teardown failure
  (`f9faefd`) may have been the same message-handler race as the scatter test's, which
  `--no-qt-log` removes (`cd2b0c3`); keep it open a while longer.
- [ ] **`test_share_detection` patches `os.path.realpath` process-wide**: a leftover `IOService` request then fails
  `Path.resolve()` in the helper launch ("Clean up disk cache failed … share_of stat'ed a source path"), a warning
  only, seen in Mendy's local runs for LR-15 (2026-11-05). Not a RERUN yet; the patch should be scoped to the call it
  tests.
- [ ] **`test_convert_helab.py::test_a_killed_helpers_workers_exit`** (`AssertionError: the pool started`): under `-n 8`
  the converting helper's pool workers weren't yet visible to `psutil` when its first `shot_converted` arrived; 2 reruns
  in Ledger's local run on `agent/folder-info` (`4dd31db`, 2026-11-05), 1 in its final run, and 2 under load ~500 in
  Relay's on `agent/app-updates`; passed on rerun, unrelated to both branches. Likely fix: wait briefly (bounded) for
  the children before asserting, or have the helper report its pool's pids.
  A second symptom (block 75's review, 2026-11-11 and 2026-11-17, its sandbox): `assert [psutil.Process…] == []`,
  three Python processes in `status='zombie'`, 2 reruns then failed in both runs. The workers had exited; likely the
  sandbox's process 1 doesn't reap orphans. Not reproduced in the cloud session's three runs, nor with pytest as
  process 1 (`unshare --pid --fork`). Likely fix: count a zombie as exited (A75.3).
- [ ] **`test_basic_plots_v2_hist2d.py::test_toggling_planes_removes_and_restores_their_rate_bars[PyQtGraph]`**
  (`RuntimeError: wrapped C/C++ object of type ViewBox has been deleted`, in `SpaceScale.fit` → `sizes`): fails every
  time with PyQt6 6.12.1 (a cloud container's unpinned venv, on `09ca79b` too); passes with the lock's 6.11.0. A
  timer's fit after the panels were replaced. Look at it before PyQt6 is bumped (block 75).
- [ ] Sightings from block 75's review (its first run, 2026-11-11, on `d2bd306`), not seen since:
  `test_basic_plots_v2_hist2d.py::test_dots_on_a_black_or_white_plot_area[local density]` (worker crashed, passed on
  rerun, cause not established) and `test_correlations.py::test_fifty_shots_of_two_thousand_events_take_seconds`
  (25.5 s against 20, passed on rerun; see its entry above).
- [ ] **The updater on Windows, not yet seen on a lab PC** (Sentry's AU-7, AU-8; `ba22460`): whether a DLL uv
  hard-linked into HeLab's venv and loaded by another venv's Python is told apart (built: each Python's modules by
  path, a test on Windows CI), and whether git or uv flash console windows during an update (built:
  `CREATE_NO_WINDOW`). Until M68.3.

Tony (2026-10-22): note these, no fixes for now; raise them again only if they keep
happening. Counted over the original HeLab repository's last 12 CI runs using
`gh api repos/<owner>/<repo>/actions/jobs/<id>/logs` (whose Windows logs include the test output; `gh run view --log` can return nothing). The Quick
Fixes floor (2026-10-23) fixed four (dropped from Fixed at the v0.0.6a1 tidy-up). A "worker
crashed" on CI with no traceback is usually CI's 120 s timeout, whose stacks
`faulthandler_timeout` now prints.

## Fixed

Landed in `dev/v0.0.9` (`dev/v0.0.8`'s were dropped at the v0.0.8a1 tidy-up; their release-notes lines are in
pre-HeLabCore PR #11):

- [x] `test_folder_info_helper.py::test_results_and_layers_are_bounded` passed its 120 s limit on all five tries on one Windows
  runner (PR #51's CI 51545976745, py3.11, Tests 2/3, 2026-12-24), which took the job past its own limit. It saved 240 results one by one,
  each waiting for the disk several times (1,075 waits; 3 to 26 s on other runners the same day). Fixed in #51: one result file and
  one commit (113 waits).
- [x] **A lock file left by `sudo helab` stopped every update** (2026-12-22, a Mac): "another HeLab (a helab convert,
  process …) is running" with nothing running, and "Old log files couldn't be tidied" at each start. Root's
  `instances/<pid>.lock` can't be opened for writing by the account's own HeLab, which read as held for ever. Fixed: a
  look opens it read-only and the dead file is removed; HeLab asks before it goes on as root.
- [x] **Two HeLab processes looking at `update.lock` at the same instant took each other for an update** (2026-12-22): one
  said "HeLab is being updated" and stopped with no update running. A look took the lock itself for an instant. Seen as
  one RERUN of `test_updates_updater.py::test_a_failed_or_rolled_back_update_frees_the_lock_before_the_previous_version_starts`
  (`crash-new`, `main`'s CI 50960478910, Ubuntu Tests 1/3) and reproduced with two processes looking in a loop (about
  19 % wrong; none since). Fixed: a look shares the lock (`cache_locks._share`, and the updater's copy).
- [x] `test_quit_confirms.py::test_a_teardown_stuck_where_the_watch_cant_run_is_ended_from_the_crash_files_timer`
  (`assert '__del__' in ''`, 2 reruns then failed in both of block 75's review runs, Python 3.13.5): Python 3.13.5
  closes the crash file's object in its last collection (3.13.14 doesn't, which is why CI passed). Fixed in
  `7b1e5ef` (R5: faulthandler's timer gets an `os.dup` of the descriptor; fast-forwarded `6230b19`).
- [x] `side_projects/laserlock/tests/test_laserlock.py::test_window_draws_hops` (`assert 0 == 1`, the review's
  laserlock run): the window redraws hops at most once a second from its last redraw, and the test waited a fixed
  0.8 s. Fixed in `d64999b` (waits for the line, 10 s at most).
- [x] `test_dash_server.py::test_a_port_another_program_holds_on_all_addresses_is_left_to_it[ipv6]`
  (`OSError: [Errno 97] Address family not supported by protocol`, 5 reruns then failed, a cloud container, on
  `09ca79b` too): no IPv6 in the kernel while `socket.has_ipv6` is true. Fixed in `05deb92` (skips there).
- [x] **Live stopped picking up shots after a conversion** (the lab PC, 2026-11-11, twice: no check or
  conversion for 2 h and 1.5 h until Live off and on). A Live check answering `live_unchanged` stayed in
  `FolderCache.jobs` until its `done`, so a check asked for in between was joined to it and never ran. Fixed in
  `997e4e5` with a backstop (`0a90050`) and the unreadable-file rule (`c24bd5d`; block 74, merged `e6603ab`); M74.1.
- [x] **Stale `index.lock` in checkouts** (2026-11-12): `build_info._git`'s `git status`, run by every process
  importing `helab.utils.constants`, refreshed the index under its lock, and its 2 s timeout's kill under load
  left an empty `index.lock` that stopped the next commit (floors and Ground). Fixed in `8e882fa`
  (`GIT_OPTIONAL_LOCKS=0`; merged `e6603ab`); the per-process git calls remain (A74.3).
- [x] `test_convert_helab.py::test_a_raw_file_unreadable_for_20_s_is_unconvertible_and_holds_nothing_up`
  reran once (Windows CI 43150068338, Tests (2/3), the lab copy's run of `58304e7`): it asked for
  "Couldn't be read for 25 s:" and got 26 s, the clock going on during a slow run (the app was right).
  Fixed 2026-11-12: the test accepts 25–29 s.
- [x] `test_accessible_names.py::test_every_script_and_each_library`: "Basic plots › Plot T, X, Y histograms:
  QTabBar < QMainWindow < QSplitter < HelabMainWindow: no ID" (Windows CI 41086378298, 41465454700, Ground CI
  42765698387). Cause: the walk ran before the debounced dock fit that names the tab bar, late behind a stall in
  that same fit. Fixed in `762d56c` (GUI threads audit, GT-10: `DockTabCloser.fit` maps the area's docks once, and
  the walk runs pending fits first; merged `0930096`).
- [x] **Auto-load pause state carried across tests** (test isolation; Ground CI 41981742368 and `agent/folder-info`
  42001112700, RERUNs of `test_text_length.py`'s long-name test): `test_result_lifecycle`, `test_result_cache_plots` and
  `test_result_cache_review` patch a tiny disk budget and left the app-wide `FolderCache` paused (ten such tests in a
  suite trace); the next window test's `update_auto_load_pause()` on the real budget then showed "Disk cache below 80% —
  automatic loading resumed" in front of its status bar, eliding the Live phrase's end, and auto loads stayed paused in
  between. Fixed in `626ca02`: conftest's autouse `no_carried_disk_pause` clears the cache's usage and pause state
  before each test without emitting; `tests/test_carried_disk_pause.py` runs two tests in order and fails without it.
- [x] **An elided label raised in Qt's event loop as it was deleted** (LR-3's T3, `73098fa`): `ElidedLabel.event`'s
  override was also called for events Qt sends while deleting the label, where `super().event()` raised "wrapped
  C/C++ object of type ElidedLabel has been deleted". Seen as a RERUN of
  `test_result_cache_plots.py::test_the_source_line_marks_reuse` on Windows, Ground CI 41981742368 (Tests 1/3, job
  127093226656, `e638a22`). Fixed in `98a23af`: the override is gone and the app's tooltip filter (`TooltipWrap`)
  shows an elided label's full text. **LR-3's Windows summary line** (CI 41976935066, 41977069786, 41979494346:
  `test_folder_summary.py`'s fixed height and `test_text_length.py`'s sizes failing on every rerun): the Live line
  was measured before its layout sized it, and the tests used macOS sizes; fixed in `fc81f78`, `e638a22`,
  `c713f4c` (CI's offscreen Windows font needs 259 px where macOS needs 157).
- [x] **Folder details' conversion said nothing of a raw file whose read stopped early** (A58.2): only Live's
  auto-convert named it and notified. Folder details' Convert row now names it (one by name, several counted, the
  detail in its tooltip) and each file notifies once per session whichever conversion read it, through the shared
  `explorer_convert.note_read_stop` and `read_stops_text` (`6b22d8d`, Quick Fixes 10, landed `20dd672`). The row
  isn't amber for it yet (A60.1).
- [x] **The release job's notes linked the API's URL for the Workflow Run** (`github.event.repository.url`; v0.0.8a1's
  draft, run 41746737106), with no tag link and no comparison: `release_draft.release_body` now writes them, the
  run link from `github.server_url` (A59.1; `ca0bd61`, `be2f0e5`, `9e06bcb`, Quick Fixes 10, landed `20dd672`).

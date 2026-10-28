# Known issues

Bugs, gaps and flaky tests, open and recently fixed. Moved here from the
[roadmap overview](_readme.md) on 2026-10-21 (Tony). Features and their priorities stay in
the overview; manual checks stay in [.ai/MANUAL_TODO.md](../.ai/MANUAL_TODO.md).

How to use it:

- Add an item with the date found (YYYY-MM-DD), where it shows (OS, CI or a lab PC) and
  what is known of its cause. Link evidence in `.ai/sessions/`.
- A test that needed a `RERUN` is an item until its cause is found. "Flaky" is not a cause.
- When an item is fixed, tick it, add the commit and move it to **Fixed**. Drop fixed
  items at the next release's tidy-up.

## App

- [ ] Folders with over 100,000 entries record a scan failure.
- [ ] The temp folder (`DIR_TEMPS`, Settings → General) is created and can be
  changed, but nothing uses it: helpers' private folders go to the system temp
  dir (`tempfile.mkdtemp` in `IOService`). Remove the setting, or move helper
  folders into it (2026-10-15).
- [ ] SMB audit leftovers (2026-10-20): a Windows-suited "seen twice" interval
  (Windows caches attributes 10 s); details scans for visible rows only; icons kept
  across Refresh; the startup "database is locked" on a fresh store; refuse a
  network or synced temp folder at startup, as the cache folder is.
- [ ] With the default of one background lane, folder details and status checks
  (including manual ones) wait for the selected load. As planned; revisit if
  it feels slow.
- [ ] When a tab's shown data is dropped while it is shown (a folder status check finds
  the folder mismatched, or its cache is cleared), the tab keeps its arrays and later
  plots on screen; a load finding missing shots clears them. Clear the analysis view
  or mark it stale, once plotting exists (Tony, 2026-10-14).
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
  [results](../.ai/sessions/2026-10-28-claude-smoke-mac/results.md)):
  - HeLab exited without a crash report while loading 20260727-RingBEC (1,007 TXY, 22.5 M
    rows) from the share, at about 14:04–14:06 (pid 79750). Its log is on that Mac,
    `~/Library/Caches/HeLab/logs/helab-79750.log` (last line "Disk cache cleanup" at 14:04:22);
    the retry loaded fine. Cause unknown.
  - Release time took 932.8 s on that folder (35 s on a 519-shot folder), and the process
    reached ~7.3 GB RSS with Velocity distributions running beside it. It needs progress or an
    ETA, or a cap on the bootstrap for big folders.
  - File › Quit sometimes left the process running, so two instances ran at once. It was seen
    when the click landed before the menu opened; cause unknown.
  - In the plot settings panel, Return doesn't commit a typed value (the editor stays open);
    Tab does.
  - A plot tab's "x" didn't respond to computer-use clicks (the dock title's "x" did). It may
    be only an accessibility gap.
  - Saving an arrangement preset kept plot 19's unsaved Log Y. Possibly intended; Tony to judge.

## Tests and CI

- [ ] A test that closes a real main window leaves the app-wide IOService closed in
  `io_service._service`, its retired requests never forgotten (timer stopped), until the next
  `get_io_service()` replaces it; and a live app-wide service (and its FolderCache) lasts the
  worker's run, so its timers and helpers can work against later tests' private stores. Tests
  should start each with a fresh or quiesced app-wide service, but a closed one must not simply be
  reset: wait for its old helpers' exits first (`cache_busy()`), or their store may still be open
  (found by `agent/quick-fixes-3`, Feeler's review, 2026-10-27).
- [ ] `test_folder_summary.py::test_disk_cache_summary_tracks_shared_save_completion[cache_saved]`
  reran once on macOS CI (2026-10-26, run 40279097363, `276e571`): `assert 'Cached data loaded ·
  Cached just now · Freshness unknown' == 'Cached data loaded · Cached just now'` (line 413). Likely
  a timing race: the second tab's row has no folder modified time yet when the save completes, so
  its freshness is unknown. Passed on its retry and in 12 local runs (Cache Only handoff).
- [ ] `test_plot_settings_panel.py::test_activation_sources` reran once on macOS CI; it didn't
  fail in 60 local runs under load (2026-10-21). The Windows rerun was the web-view crash
  (fixed, below); the macOS rerun (`f9faefd`) was a teardown failure, cause unknown, and 160 local
  runs passed. CI now prints rerun reasons: read them at its next rerun (2026-10-22). No rerun
  in the 23 CI runs to 2026-10-23; a frameless Qt exception there now names where the event
  loop ran (`e326fdf`).
  No rerun in the 36 test jobs since 2026-10-23 (Quick Fixes 2). Its macOS teardown failure
  (`f9faefd`) may have been the same message-handler race as the scatter test's, which
  `--no-qt-log` removes (`cd2b0c3`); keep it open a while longer.

Tony (2026-10-22): note these, no fixes for now; raise them again only if they keep
happening. Counted over the last 12 CI runs from `gh api repos/TonyXTYan/HeLab/actions/jobs/<id>/logs`
(whose Windows logs include the test output; `gh run view --log` can return nothing). The Quick
Fixes floor (2026-10-23) fixed four (below). A "worker crashed" on CI with no traceback is usually
CI's 120 s timeout, whose stacks `faulthandler_timeout` now prints.

## Fixed

Landed in `dev/v0.0.6` from the Quick Fixes 3 floor (fast-forward to `4a63827`, 2026-10-28;
notes: `.ai/sessions/2026-10-27-claude-quick-fixes-3/notes.md`):

- [x] `test_store_identity.py::test_a_store_in_the_folder_whatever_its_age_ends_quit` timed out
  on every attempt at `-n 12` (2026-10-26): a test closing a real main window shuts down the
  app-wide IOService, whose stopped timer never frees its retired helpers' slots, and
  `cache_busy()` counted them though their exit was confirmed, so `store_free()` stayed False for
  the rest of that worker's run. `cache_busy()` now goes by the reaper's `exited` flag
  (`12338a3`, 2026-10-27).

Landed in `dev/v0.0.6` from the Codebase Review 2 floor (merge `7327808` at `9e88874`, then
fast-forward to `797cd02`, 2026-10-26; findings, notes and handoff:
`.ai/sessions/2026-10-26-claude-codebase-review-2/`; 31 findings, none blocker or high):

- [x] `test_result_cache_quit.py::test_an_old_stores_answer_never_says_saved_in_the_recreated_one`'s
  remaining Windows rerun (run 40270085653, WinError 32 after `cache_busy()`): a plot's Presets row
  reads presets through the app-wide IOService, whose preset, identity and inventory helpers opened
  the test's store uncounted. `store_free()` also counts the app-wide service (`5607182`).
- [x] An arrangement preset's dock layout could put plots in other plots' places (C-17, C-18).

Landed in `dev/v0.0.6` from the Quick Fixes 2 floor (fast-forward to `3eb0fbf`, 2026-10-26;
notes: `.ai/sessions/2026-10-26-claude-quick-fixes-2/notes.md`):

- [x] `cache_move.verify` didn't check saved results' files (`results`, `pending_results`): a copy
  missing or truncating one passed (`9d90156`).
- [x] `roots_verify` was missing from `io_helper.CACHE_ONLY` (a vague `KeyError` without a cache);
  a test keeps it in step with `IOService.CACHE_OPERATIONS` (`778641a`).
- [x] A folder whose data root was forgotten or replaced while HeLab ran kept its saved-result
  count in RAM (`28fbc18`).
- [x] `test_live_plots.py::test_a_following_scatter_updates_its_page_in_place` reran at teardown
  on Ubuntu ("'NoneType' object is not callable", then "… not QMessageLogContext"): pytest-qt's
  per-test message-handler swap raced with a Qt message from another thread; Qt log capture is
  off (`--no-qt-log`, `cd2b0c3`).

Landed in `dev/v0.0.6` from the Windows Store Test floor (fast-forward to `8a4049d`, 2026-10-26;
notes: `.ai/sessions/2026-10-26-claude-windows-store-test/notes.md`):

- [x] `test_result_cache_quit.py::test_an_old_stores_answer_never_says_saved_in_the_recreated_one`
  failed on Windows CI in every attempt (run 39906031010; WinError 32 deleting `store-v3`). The test
  deleted the store as soon as the lookup's `result_found` arrived, which is sent with the store
  still open, and its wait (not in `pending`) held as soon as the helper started. It now waits for
  `IOService.cache_busy()` to clear first. Test only; the race was there since `78b8bad`
  (`8195fc7`).
- [x] `test_row_tooltip.py::test_row_tooltip[cache outdated]` / `[checked, outdated]` failed
  whenever the module ran 10+ min after collection (Windows CI run 40260907064, whose reruns ran
  the step past its 20 min limit): expectations stamped at import ("1h ago") against ages taken at
  run time ("2h ago"). The test now freezes `time.time` at the moment they were stamped
  (`5a63fd5`).

Landed in `dev/v0.0.6` from the Quick Fixes floor (2026-10-23; notes:
`.ai/sessions/2026-10-23-claude-quick-fixes/notes.md`):

- [x] `test_presets_window.py::test_a_live_off_preset_turns_live_off_in_a_real_tab` "worker
  crashed" on Ubuntu and Windows CI was a hang killed by CI's 120 s timeout (whose stacks xdist
  drops): an earlier test closed its window while a preset was being written, leaving the app-wide
  FolderCache quitting for the next test, whose preset was refused and whose `apply` waited on a
  modal warning. Reproduced in a Linux container. Tests wait for the window to quit, conftest shuts
  a quitting cache's service down after each test, and `faulthandler_timeout = 100` dumps the
  stacks of any later hang (`66b771a`).
- [x] `test_io_service_run.py::test_a_helper_that_dies_leaves_what_it_said_in_the_log`'s macOS
  reruns ("[Errno 32] Broken pipe"): a helper that exited before its request was written made the
  write raise, so the error named the pipe and its stderr wasn't logged. The app now treats that
  as the helper having exited (its stderr logged); the test covers both orders (`6597740`).
- [x] `test_cache_first.py::test_a_folder_changed_within_its_mtime_tick_is_listed[cached]` (7
  reruns in 4 CI jobs, mostly Windows): the test's 2 s tick spent up to all of the 2 s
  `RACY_SECONDS` margin before its first listing; it now uses 30 s while the mtime is the tick
  (R-23; `73ec41b`).
- [x] (watch) `test_live_io.py::test_a_live_check_pauses_background_work_only_while_it_reads`'s
  Windows rerun was at `finished()`'s 10 s wait for a Live check's `done` (line 102): probably the
  check's 201 reads on a slow Windows runner (this test takes 4.7 to 11.9 s there, 1.7 to 3.9 s on
  Ubuntu). The wait now fails only after 10 s without an event from the check, naming what it had
  done (`6dcf8f2`); a failure after that is a stall, and says where.

Landed in `dev/v0.0.6` from the Presets Reopen floor (merge `c204d4b`, 2026-10-23):

- [x] Work started before a folder was found mismatched could land afterwards, clear the mismatch
  and bring the old data back (found by the Presets Reopen review, 2026-10-22; it predates that
  branch). Six kinds of work: an ordinary load; a memory check; a Live check (a `live_unchanged`
  answer too); a held Live save; a check beside a cached read (it cleared the mismatch, then
  failed, leaving no data and no warning); a RAM answer still queued (it handed the old data to a
  tab). One fence fixes all six and the cached-read race of the same review (`b66bba6`; each test
  in `tests/test_mismatch_fence.py` fails on `c3d4b50`).

Landed in `dev/v0.0.6` from the Codebase Review floor's old-log follow-up (merge `62f0db7`, 2026-10-22):

- [x] Old log files piled up (2026-10-22, R-11): each HeLab's `helab-<pid>.log` files stayed for
  good. Fixed in `fed0fae`: 1 MB × 10 rotation, Settings → General → Log files to keep (300) at
  startup, the 50 MB question down to under 20 MB, Help › Show log folder.

Landed in `dev/v0.0.6` from the Codebase Review floor's follow-up (merge `855bdaf`, 2026-10-22):

- [x] A server clock more than `SETTLE_SECONDS` (5 s) ahead of this PC's holds every new shot back
  as still being written for the whole skew (R-22). Tony kept the rule (a file with a future mtime
  is still being written); beyond 2 s ahead, helpers now send `clock_skew` and HeLab says the
  computers' clocks are out of sync, once per share or volume per session (`ClockSkewWarning`),
  and Live stops like an error stop (`cdc255f`, `bf05b59`).
- [x] Two HeLabs shared `<app folder>/logs/helab.log` and lost records at rollover; each now writes
  `helab-<pid>.log` (R-11, `752c638`). Old sessions' files: see the old-log follow-up above.
- [x] The packaged app and wheels lacked `ai-icon.icns` ("Icon file not found") (R-12, `4c9f2a8`,
  `be12b7d`).
- [x] joblib stayed in the requirements with no importer (R-20, `ccce741`).

Landed in `dev/v0.0.6` from the Codebase Review floor (merge `0ee6ca2`, 2026-10-22); the
commits are on `agent/codebase-review` ([handoff](../.ai/sessions/2026-10-22-claude-codebase-review/handoff.md)):

- [x] The quick check of cached or RAM-held data compared the share's clock with this PC's, so a
  share whose clock is behind hid new shots until Retry / Refresh; it now compares the folder's
  own mtime from its last listing (`info["folder_mtime_ns"]`) (R-1, `4468eaf`).
- [x] A Live save's data dump ran under the no-progress timer, so a large dataset on a slow disk
  timed out before its helper started (R-2, `265f35e`).
- [x] The frozen build's response reader could miss a helper's last lines (R-3, `6299fdd`).
- [x] Roots-table reads raised raw SQLite errors and failed a listing (R-4, `af632a3`).
- [x] A store that couldn't be opened was reported as "Mount information is unavailable"; it now
  says "Disk cache could not be opened: …" once (R-5, `2447a66`).
- [x] A pending root location stayed pending after its duplicate was forgotten (R-6, `d586f9d`).
- [x] A status check or details scan finding a folder's signature changed cancelled its running
  load, Live check and cached read ("Cancelled — Retry", Live halted) (R-7, `2559c77`).
- [x] A crashing helper left no cause in the log; its stderr's last 2 KB are logged now (R-8,
  `34bcb78`).
- [x] An unhandled exception (in a slot or a model's `data()`) ended HeLab, with no log file for
  the packaged app; source timestamps were unguarded (R-11, `e4d3f2d`, `1efcb87`).
- [x] The window icon was looked up from the launch folder (R-12, `fbb072f`; the packaged app's
  copy is open, above).
- [x] The manual marker's Save to folder… wrote on the GUI thread (R-16, `c4cf63c`).
- [x] A script hook that raised when its plot opened ended HeLab (R-17, `c530e7f`).
- [x] `tests/test_settings_defaults.py` failed 3 tests run in one process after
  `test_settingsDialog.py`: QtWebEngineWidgets must be imported before the QApplication
  (`22ee3fb`).

Landed in `dev/v0.0.6` from the CI Robustness floor (merges `51c0ee2`, `23e922f`, 2026-10-22);
the commits are on `agent/ci-robustness-2` ([handoff](../.ai/sessions/2026-10-22-claude-ci-robustness-2/handoff.md)):

- [x] `test_live_plots.py::…[Matplotlib-TransferFractions]` worker crash: a QWebEngineView left
  to `deleteLater()` was deleted in a later test or at exit. Fixed in that file by `e492409`
  (no crash in 33 CI jobs since, 9 before); every test is protected now: deferred deletes after
  each test, also when teardown raises, and a test leaving a web view fails (`f9d4a88`, `2fc4dee`,
  `5e696aa`).
- [x] `test_cache_tab.py::test_saves_restored_from_the_store_ask_with_its_numbers` after the
  io-trace test: one store per worker; now a store per test (`c21d5b8`).
- [x] Main-window tests and the default data path: patched in conftest since `d2833f1`; now a
  test guards it (`c21d5b8`).
- [x] `test_window_resize.py::test_label_keeps_painting_after_resize`: a paint still pending for
  the last tick came first (`ebdc33f`).
- [x] `test_dash_server.py::test_stop_frees_the_port`: TIME_WAIT after the server closed
  connections, and a probe without SO_REUSEADDR; it uses a port of its own (`45e5b14`).
- [x] `test_gui_responsiveness.py::test_output_close_failure_cannot_leave_dead_helper_in_active_queue`:
  the log came after the exit it waited for (`c472031`; shown with a delayed call, not on that PC).

Landed in `dev/v0.0.6` with TonyXTYan/HeLab#7 (squash `17f7bcb`, 2026-10-21); the commits named
are on its branch, `agent/ci-robustness`, unless said
([notes](../.ai/sessions/2026-10-21-claude-ci-robustness/notes.md)):

- [x] A known `.helab-root` that turned invalid was forgotten in the store but not reported,
  so tabs kept the old root for the session; it now sends `root_changed` like a removed one
  (`7b0f95b`).
- [x] The store warning said "Disk cache could not be opened" twice (`95f2309`).
- [x] Windows: opening the store while another process closed it failed with SQLite's
  "disk I/O error" (the cause of `test_live.py`'s quitting-test flake, 12 of 16 agent Windows
  jobs); retried briefly now (`ab83c0c`). Watch CI to confirm it stays gone.
- [x] TXY files with four numbers a row loaded with their columns shifted (`60015d0`, `f03ef83`).
- [x] Load Scripts…: scripts listed again on reload, abstract base classes blocking a file,
  `SystemExit` at import (`38ecff8`, `f03ef83`).
- [x] `test_folder_cache.py::test_two_tabs_share_snapshot_arrays_and_default_resolution`
  (Windows PC, macOS CI): it checked the second tab's tree before its replays arrived
  (`2069c3c`).
- [x] `test_two_step_browse::test_refresh_cancels_only_automatic_subscriptions_and_suppresses_new_checks`
  and `…test_refresh_requests_details_for_new_subfolders_after_it_finishes` (macOS CI): they
  looked before Refresh's posted re-requests ran (`0550e28`).
- [x] `test_cache_mover.py`'s lock tests (Windows): a killed process's lock is freed a little
  later on Windows; the tests wait for it (`ff4d91e`).
- [x] macOS CI jobs ran the suite twice and hit the 15-minute limit; one run with coverage now,
  20-minute limit (`f9faefd`).
- [x] Tests that build a real `HelabMainWindow` read the developer's native QSettings; the
  settings factory gives tests a private ini (`01b3dc9`, `agent/refactor-plot-ui`).
- [x] Quitting cancelled cache writes still running in the background (a finished
  load's `disk_cache_pending` save), so the next check redid them. Fixed by the
  quit window (`QuitSaveDialog`, with Quit now) in Live L1 (2026-10-19).
- [x] Files still being written: settle age only, by Tony's decision (2026-10-20);
  Live re-reads a recently read shot that changes. The converter's temp-name
  rename remains the real fix.
- [x] `tests/test_live_io.py`'s pause test assumed a 3000-file background load
  was still running after setup. Fixed with `HELAB_TEST_READ_GATE`; both Live
  I/O tests now run on Windows too (Plots v1 polish, 2026-10-19).

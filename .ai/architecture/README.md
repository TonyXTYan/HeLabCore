# HeLab architecture reference

This folder explains, area by area, how HeLab works: module and function names, mechanics, and
behaviour users see. [`AGENTS.md`](../../AGENTS.md) keeps only the rules every task must follow,
a map, and a link here. Read the file for the area you are about to change.

The text moved here word for word from AGENTS.md on 2026-10-28, when AGENTS.md was cut from
92 KB to rules and a map (Tony asked for it; Codex loads only the first 32 KiB of project
instructions). The full earlier AGENTS.md is in the development history before this repository
began, so it is not here. Commit hashes and `agent/` branch names in these files come from that
history too: read them as labels, like the item IDs.

| File | Covers |
|---|---|
| [io-and-browsing.md](io-and-browsing.md) | `IOService`, `io_helper` and `io_ops`; the three lanes (foreground, background, local), pausing and settling; Work Offline; cache first; I/O traces; files still being written; shot times; slots and timeouts; two-step browsing; folder icons; the `convert` operation's lane and `io_ops.helab_txy` (HeLab's TXY in loads) |
| [data-roots.md](data-roots.md) | `.helab-root` markers, location keys, discovery, verification, placing, duplicates, Settings → Data roots, unsupported mounts, remounts |
| [cache-store.md](cache-store.md) store-v4 (the default from v0.0.8) and store-v3 (`CacheStore`, the older layout); budgets, pending saves, large folders, folder flags and constants, presets, shot times; saved analysis results; store identity; saved listings; cache folders and moving them; folder metadata and scan history; derived status; data loading |
| [archives.md](archives.md) | copying run folders: the index, the staged and checked copy, records, the transfer lane, the Live block |
| [live.md](live.md) | Live checks, saves, errors, quitting, plots following Live, notifications; auto-convert; the launch folder |
| [app-runtime-and-ui.md](app-runtime-and-ui.md) | logging and old logs, threading, window resizing, `FolderCache` memory and the RAM budget, the folder tree, Folder details and the status bar |
| [plots-and-scripts.md](plots-and-scripts.md) | scripts and `DatasetAnalysis`, parameters, presets and reopening, results, Transfer fractions, the Settings panel and floating plots, plotting libraries, the Dash server |
| [dld-analyses.md](dld-analyses.md) | the DLD Front Panel Port: constants, shared numerics, units, hooks, saved results, masks, the plots; the legacy MATLAB references (the converter, the front panel, Momentum_Bells_test) |
| [converter.md](converter.md) | the TXY converter (`helab/convert/`): raw parsing as `textscan` does, detector profiles (schema, hash), the reference port and its MATLAB quirks, backends, TXY writing; in HeLab: the helper operation and its events, settle and damaged rules, where files go, provenance, tags in names, TXY sources, profiles in the app, `helab convert`; the sample harness and proved reference faults |
| [headless.md](headless.md) | analyses without a window (`helab/headless/`): the reader and compute processes, the window's numbers, outputs with units, what the operating system refuses |
| [settings.md](settings.md) | QSettings, `app_settings()`, `settings_defaults.py`, lab parameters, the converter and Live launch rows |
| [testing.md](testing.md) | test isolation, seams and fixtures, reruns, Windows pytest notes |
| [release-and-ci.md](release-and-ci.md) | versioning, build info, release flow, CI matrices |

Keeping it true: update the area file in the same commit as the code it describes.

"""Every ``QSettings`` key HeLab reads, with its type, default and what it is: the one place a
setting's default is written (``roadmaps/agent-workflow.md``, "Hard-coded defaults").

Reads go through ``read_setting``, which passes the table's default, so a key missing from the
table can't be read (``KeyError``) and no read has a default of its own
(``tests/test_settings_defaults.py`` checks the code and the reads a real window makes). A
reader still checks the value it gets (a malformed or out-of-range saved value is replaced by
the default there, e.g. ``constants.read_disk_budget``).

Standard library, QtCore, ``number_format`` and ``settle_time`` (standard library only): ``helab.utils.constants``
and the I/O helpers import it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QSettings

from helab.utils import number_format
from helab.utils.ram_limits import BOUND
from helab.utils.settle_time import DEFAULT_SETTLE_SECONDS


@dataclass(frozen=True)
class Setting:
    key: str
    type: type  # What a typed read converts the saved value to (``read_setting(..., typed=True)``).
    default: Any  # The value when nothing is saved: the same type, or None for "unset".
    description: str


DIR_TEMPS_SETTING = "dir_temps"
DIR_CACHES_SETTING = "dir_caches"
LOAD_MODE_SETTING = "load_on_select_mode"
CHECK_LEVEL_SETTING = "cached_data_check_level"
SIMULTANEOUS_IO_SETTING = "simultaneous_folder_io_operations"
AUTO_SCAN_VISIBLE_SETTING = "auto_basic_scan_visible_folders"
DISK_BUDGET_SETTING = "disk_cache_budget"
RAM_BUDGET_SETTING = "ram_budget_steps"
# Every RAM limit in whole percent (Settings → Cache › RAM limits; ``helab.utils.ram_limits``, which holds
# their defaults and bounds; ``constants.read_ram_limits`` reads them).
RAM_STATUS_SETTING = "ram_status_percent"
RAM_WINDOW_SETTING = "ram_window_percent"
RAM_RELEASE_SETTING = "ram_release_percent"
RAM_ESTIMATE_WARN_SETTING = "ram_estimate_warn_percent"
RAM_LOAD_ASK_SETTING = "ram_load_ask_percent"
RAM_LOAD_REFUSE_SETTING = "ram_load_refuse_percent"
RAM_ANALYSIS_STOP_SETTING = "ram_analysis_stop_percent"
# Each ``RamLimits`` field's key.
RAM_LIMIT_SETTINGS = {"status": RAM_STATUS_SETTING, "window": RAM_WINDOW_SETTING, "release": RAM_RELEASE_SETTING,
                      "estimate_warn": RAM_ESTIMATE_WARN_SETTING, "load_ask": RAM_LOAD_ASK_SETTING,
                      "load_refuse": RAM_LOAD_REFUSE_SETTING, "analysis_stop": RAM_ANALYSIS_STOP_SETTING}
LIVE_INTERVAL_SETTING = "live_check_interval_seconds"
# A file modified this recently may still be being written: never read (Q33.7; io_ops.fingerprints).
SETTLE_SECONDS_SETTING = "settle_seconds"
LIVE_AUTOSAVE_SETTING = "live_autosave_shots"
PLOT_AUTO_RELOAD_SETTING = "plot_auto_reload"
# A new key off by default (Q27.1): saves of the old ``result_reuse`` (on) no longer turn it on.
RESULT_REUSE_SETTING = "reuse_saved_results"
KEPT_CACHES_TOLD_SETTING = "kept_caches_told"
# File › Work Offline (cache-only browsing): remembered across restarts (Tony, 2026-10-26: D2).
WORK_OFFLINE_SETTING = "work_offline"
LOG_KEEP_SETTING = "log_files_keep"
# Where HeLab's own TXY go (Q9.3): HeLab's temp folder or its disk cache folder; writing them beside
# the raw files is a per-folder flag (Q9.7, the store's ``convert_prefs.write_beside``), not this.
CONVERT_OUTPUT_SETTING = "converted_txy_output"
CONVERT_OUTPUTS = ("cache", "temp")
# Which detector profile and backend HeLab's conversions use (Settings → TXY converter; Q6.11). The
# profile is a built-in's name or a user profile's (``helab.convert.user_profiles``).
CONVERT_PROFILE_SETTING = "convert_profile"
CONVERT_BACKEND_SETTING = "convert_backend"
# Live auto-convert (TXY converter stage 4): the folder that starts Live and auto-convert when HeLab
# launches (Q9.6, Q18.3: one; helab/views/live_launch.py), and the hits below which a converted shot notifies (Q9.4).
LIVE_LAUNCH_FOLDER_SETTING = "live_launch_folder"
LIVE_LAUNCH_FOLDERS_SETTING = "live_launch_folders"  # (Before Q18.3: a list; its first becomes the folder.)
CONVERT_LOW_HITS_SETTING = "convert_low_hits"
TXY_SOURCE_SETTING = "txy_source"
# The plots that reopen at start (helab/views/plots/arrangement.py; presets are in the disk cache store).
REOPEN_PLOTS_SETTING = "reopen_plots_at_start"
OPEN_PLOTS_SETTING = "open_plots"
# Live scripts: the user's script folders (Load Scripts…), restored at start, and reloading them when
# a script is saved (helab/views/plots/script_tree.py).
SCRIPT_FOLDERS_SETTING = "script_folders"
SCRIPT_AUTO_RELOAD_SETTING = "script_auto_reload"
MATLAB_PATH = "matlab_executable"
WOLFRAM_PATH = "wolframscript_executable"
EXTERNAL_TIME_LIMIT = "external_script_time_limit_seconds"
# The main window's folder and settings panels' widths, the plots taking the rest (Q33.2).
MAIN_SPLIT_SETTING = "main_window_split"
# The Activity window's size (Q62.1; helab/views/ActivityWindow.py).
ACTIVITY_SIZE_SETTING = "activity_window_size"
# The Folder info window's size (Q64.7; helab/views/FolderInfoWindow.py).
FOLDER_INFO_SIZE_SETTING = "folder_info_window_size"
# Copying run folders (roadmaps/archives.md; helab/views/CopiesWindow.py).
COPY_DESTINATION_SETTING = "copy_destination"
COPY_RECENT_MINUTES_SETTING = "copy_recent_change_minutes"
COPIES_NEEDED_SETTING = "copies_before_deletable"
DELETABLE_SUFFIX_SETTING = "deletable_suffix"
ZIP_COMPRESSION_SETTING = "zip_compression"
ZIP_PRESET_SETTING = "zip_preset"
ZIP_PRESETS_SETTING = "zip_presets"
ZIP_SCRATCH_SETTING = "zip_benchmark_scratch"
# Caching v2's store (Q28.3): developers only, off until stage 2 and Tony's go; no Settings control.
STORE_V4_SETTING = "store_v4"
CACHE_POLICY_SETTING = "cache_policy"
# App updates (roadmaps/app-updates.md; helab/updates/settings.py): Settings › General's rows, and what the
# check keeps (never shown as a control).
UPDATES_CHECK_AT_START_SETTING = "updates_check_at_start"
UPDATES_REPOSITORY_SETTING = "updates_repository"
UPDATES_MODE_SETTING = "updates_mode"
UPDATES_PRERELEASES_SETTING = "updates_prereleases"
UPDATES_SKIPPED_SETTING = "updates_skipped"
UPDATES_LAST_CHECK_SETTING = "updates_last_check"
# Which installed plugins are on (Settings › Plugins; ``helab.plugins.registry``).
PLUGINS_ENABLED_SETTING = "plugins_enabled"

def default_disk_budget(platform: str | None = None) -> int:
    """8 GB on macOS and Linux, 8 GiB on Windows (Q22.7, Q26.1): disk units follow the OS
    (``number_format.byte_unit``). The table's row takes this platform's, at import."""
    return 8 * number_format.byte_unit(3, "disk", platform)[0]


SETTINGS: tuple[Setting, ...] = (
    Setting(DIR_TEMPS_SETTING, str, "",
            "Folder for temporary files (Settings → General). Unset: the first writable of the default "
            "folders (constants.DIR_TEMPS_CANDIDATES), saved at startup."),
    Setting(DIR_CACHES_SETTING, str, "",
            "The disk cache's folder, changed only by moving the cache (Settings → General → Change…). "
            "Unset: the first writable default folder (constants.DIR_CACHES_CANDIDATES), saved at startup."),
    Setting(LOAD_MODE_SETTING, str, "finish",
            "What selecting another folder does to a running load: cancel, finish (in the background) "
            "or queue (folders kept selected for 3 s) (Settings → General, Folder I/O menu)."),
    Setting(CHECK_LEVEL_SETTING, str, "medium",
            "How many cached TXY files the quick check of an unmodified folder stats: swift, fast, "
            "medium, high or full (lists the folder) (Settings → General)."),
    Setting(SIMULTANEOUS_IO_SETTING, int, 1,
            "Simultaneous background I/O operations, 1 to 32 (Settings → General)."),
    Setting(AUTO_SCAN_VISIBLE_SETTING, bool, False,
            "Check the status of visible folders without saved results automatically "
            "(Settings → General, View menu)."),
    Setting(DISK_BUDGET_SETTING, int, default_disk_budget(),
            "The disk cache budget in bytes: 8 GB on macOS and Linux, 8 GiB on Windows (default_disk_budget), "
            "at least 1 GB or 1 GiB; live data only (Settings → Cache)."),
    Setting(RAM_BUDGET_SETTING, int, 16,
            "The RAM budget in steps of 1/128 of the computer's RAM, at least max(1 GiB, 1 step), at "
            "most 64 (Settings → Cache)."),
    Setting(RAM_STATUS_SETTING, int, BOUND["status"].default,
            "From this percent of the RAM budget the status bar shows RAM in use, 10 to 100 (Settings → Cache › "
            "RAM limits)."),
    Setting(RAM_WINDOW_SETTING, int, BOUND["window"].default,
            "At this percent of the RAM budget a window lists the biggest plots and folders, once per crossing "
            "(again after use drops 5 points below it), 10 to 100 (Settings → Cache › RAM limits)."),
    Setting(RAM_RELEASE_SETTING, int, BOUND["release"].default,
            "Above this percent of the RAM budget, loaded folders no tab shows are dropped and then plots not "
            "viewed lately are released, until under it, 10 to 100 (Settings → Cache › RAM limits)."),
    Setting(RAM_ESTIMATE_WARN_SETTING, int, BOUND["estimate_warn"].default,
            "A plot whose estimated memory reaches this percent of the RAM budget warns on its settings page "
            "(it still runs), 10 to 100 (Settings → Cache › RAM limits)."),
    Setting(RAM_LOAD_ASK_SETTING, int, BOUND["load_ask"].default,
            "A folder larger than this percent of the computer's RAM, or than the RAM budget, isn't loaded "
            "automatically and asks first, 1 to 90 and at most the refusal (Settings → Cache › RAM limits)."),
    Setting(RAM_LOAD_REFUSE_SETTING, int, BOUND["load_refuse"].default,
            "A folder larger than this percent of the computer's RAM is never loaded, 1 to 90 (Settings → Cache "
            "› RAM limits)."),
    Setting(RAM_ANALYSIS_STOP_SETTING, int, BOUND["analysis_stop"].default,
            "A plot whose estimated memory is over this percent of the computer's RAM doesn't run, 10 to 90 "
            "(Settings → Cache › RAM limits)."),
    Setting(LIVE_INTERVAL_SETTING, float, 3.0,
            "Seconds from the end of one Live check to the start of the next, 0.5 to 600 "
            "(Settings → General)."),
    Setting(SETTLE_SECONDS_SETTING, float, DEFAULT_SETTLE_SECONDS,
            "Seconds a file must be unmodified before HeLab reads it, 2 to 60 (Settings → General, Q33.7): newer "
            "files may still be being written, so every read leaves them for later (browsing, loads, Live, cache "
            "checks and conversions). Below 2 s a file still being written can't be told apart. Sent with every "
            "I/O request; HELAB_SETTLE_SECONDS, when set, wins (tests)."),
    Setting(LIVE_AUTOSAVE_SETTING, int, 10,
            "New Live shots held in RAM before the folder is saved to the disk cache, 1 to 100,000 "
            "(Settings → Cache)."),
    Setting(PLOT_AUTO_RELOAD_SETTING, bool, True,
            "A plot released to free RAM reloads when it is shown again (Settings → Cache)."),
    Setting(RESULT_REUSE_SETTING, bool, False,
            "Plots that support it (Correlations, Release time) show their result saved in the disk cache "
            "for the same data, script and settings instead of computing it again, and save new ones; off: "
            "neither (Settings → Cache). Off by default until the plots are polished and saved results "
            "carry store-v4's versioning (Q27.1)."),
    Setting(KEPT_CACHES_TOLD_SETTING, str, "",
            "The folders of caches set aside because their records were lost (store-v4.kept-<date>…) that a notice "
            "has named, comma separated: each is said once."),
    Setting(WORK_OFFLINE_SETTING, bool, False,
            "File › Work Offline: browse and analyse cached data only, reading no source folder and no "
            "server, until turned off (also at the next start)."),
    Setting(LOG_KEEP_SETTING, int, 300,
            "Log files to keep, every session's helab-<pid>.log files and their rotated copies counted; "
            "at startup the oldest beyond it are deleted, never a running HeLab's, 1 to 100,000 "
            "(Settings → General)."),
    Setting(COPY_DESTINATION_SETTING, str, "",
            "The folder the last copy or zip went into, offered again by Copy to… and Pack into zip… (right-click a "
            "folder)."),
    Setting(COPY_RECENT_MINUTES_SETTING, int, 10,
            "Copy to… and Pack into zip… warn when a file in the folder changed within this many minutes, as something may still be "
            "writing there; 0: never. No control in Settings."),
    Setting(COPIES_NEEDED_SETTING, int, 2,
            "How many copies or zips of a whole folder, besides the original, must be read back whole before the original can be marked as "
            "deletable (Window › Copies); never fewer than 1. No control in Settings."),
    Setting(DELETABLE_SUFFIX_SETTING, str, " (deletable)",
            "What marking an original as deletable adds to its folder's name. No control in Settings."),
    Setting(ZIP_COMPRESSION_SETTING, str, "deflate:6",
            "How Pack into zip… compresses, as last chosen there: store, or a method and its level (deflate:1 to 9, "
            "zstd:1 to 19, bzip2:1 to 9, lzma:0 to 9)."),
    Setting(ZIP_PRESET_SETTING, str, "",
            "The preset Pack into zip… uses: smallest, fastest_pack or fastest_read (of zip_presets), or empty for "
            "zip_compression."),
    Setting(ZIP_PRESETS_SETTING, str, "",
            "The three presets and the measurements they come from (Compare zip settings…), as JSON; empty: not measured."),
    Setting(ZIP_SCRATCH_SETTING, str, "",
            "The test zips' folder of a comparison that hasn't said it is deleted (JSON: place, id), deleted when "
            "the window next opens; empty: none."),
    Setting(CONVERT_OUTPUT_SETTING, str, "cache",
            "Where HeLab's own TXY files (d_txy_helab_<tag>_<N>.txt) go: cache (the disk cache's folder, keyed by "
            "the folder's data root; a folder without one goes to temp) or temp (HeLab's temp folder). "
            "Folders set to write them beside the raw files do that instead."),
    Setting(CONVERT_PROFILE_SETTING, str, "matlab-2019",
            "The detector profile HeLab's conversions use (Settings → TXY converter): a built-in's name or a user "
            "profile's; one that no longer exists reads as matlab-2019. HeLab's TXY of another profile aren't "
            "loaded until converted again."),
    Setting(CONVERT_BACKEND_SETTING, str, "numpy",
            "The converter backend HeLab's conversions use (Settings → TXY converter): numpy (always there), or an "
            "optional compiled one; a conversion with a backend that can't run says why."),
    Setting(LIVE_LAUNCH_FOLDER_SETTING, str, "",
            "The folder that opens, alone, and starts Live with auto-convert when HeLab launches (the Live line's "
            "Auto-convert menu; one folder, Q18.3): its path. Unset: none, and HeLab opens its usual first tab."),
    Setting(LIVE_LAUNCH_FOLDERS_SETTING, str, "",
            "Before Q18.3: the launch folders as a JSON list of paths. Read once when the single folder isn't set: "
            "its first becomes that folder, and this key is removed."),
    Setting(TXY_SOURCE_SETTING, str, "helab-priority",
            "Which TXY tabs and Live load (Settings → TXY converter, Q18.2): helab-priority (HeLab's of the "
            "conversion profile where they exist, External's, the MATLAB converter's, for the rest), "
            "matlab-priority, helab-only or matlab-only; or a priority list (Q53.2): entries joined by '>', each "
            "External, Conversion (the conversion profile, HeLab Default in the list) or a profile's tag, e.g. "
            "m23v1>m19v1>External (a list that is one of the four is saved as it); anything else reads as "
            "helab-priority. A plot may choose another in its settings."),
    Setting(CONVERT_LOW_HITS_SETTING, int, 100,
            "Live auto-convert: a converted shot with fewer hits than this raises a system notification, once "
            "per shot (the Auto-convert menu); 0: never."),
    # The plots that reopen at start (keep these rows together).
    Setting(REOPEN_PLOTS_SETTING, bool, True,
            "Reopen the plots open when HeLab last quit; each reruns on its folder's data in RAM or the disk "
            "cache, never reading the folder itself (Settings → General)."),
    Setting(OPEN_PLOTS_SETTING, str, "",
            "The plots open when HeLab last quit (or last opened or closed a plot), with their settings and "
            "places: an arrangement record (helab.analysis.presets, JSON). Unset: none."),
    Setting(SCRIPT_FOLDERS_SETTING, str, "",
            "The script folders added with Load Scripts… (the Scripts panel), as a JSON list of paths, loaded again "
            "at start; removed only with Remove from the list in Load Scripts…'s menu. A folder that isn't there "
            "stays listed with \"folder not found\". Unset: none."),
    Setting(MATLAB_PATH, str, "", "Local MATLAB executable for manual runs. Empty selects automatic detection."),
    Setting(WOLFRAM_PATH, str, "", "Local wolframscript executable. Empty selects automatic detection."),
    Setting(EXTERNAL_TIME_LIMIT, int, 600,
            "The time limit of one MATLAB or Wolfram script run, in seconds (30 s to 24 h; the run window's "
            "Time limit, saved after a completed run). MATLAB alone can take 10–30 s to start."),
    Setting(SCRIPT_AUTO_RELOAD_SETTING, bool, False,
            "Reload a script folder when one of its scripts or helper modules is saved (Load Scripts…'s menu, "
            "\"Reload when a script is saved\"); off: only the Reload button does. Watches the script folders only, "
            "and only while on."),
    Setting(MAIN_SPLIT_SETTING, str, "380,320",
            "The main window's folder panel and plot settings panel widths in logical pixels, \"<folders>,<settings>\", "
            "saved as HeLab quits; the plots take the rest of the window. Folders 80 to 4000, settings 250 to 4000; "
            "otherwise the default (Q33.2)."),
    Setting(ACTIVITY_SIZE_SETTING, str, "1080,440",
            "The Activity window's size in logical pixels, \"<width>,<height>\", saved when it closes; at most the "
            "screen's, at least 400 by 200; otherwise the default (Q62.1)."),
    Setting(FOLDER_INFO_SIZE_SETTING, str, "620,560",
            "The Folder info window's size in logical pixels, \"<width>,<height>\", saved when it closes, without its "
            "detail pane; at most the screen's, at least 420 by 240; otherwise the default (Q64.7)."),
    Setting(STORE_V4_SETTING, bool, True,
            "The disk cache's store: store-v4 (caching v2), on from v0.0.8 (Q47.4). Off is a hidden fallback to "
            "store-v3 kept for one release (V~2): set by hand only, never shown in Settings. Read once when "
            "HeLab starts."),
    Setting(CACHE_POLICY_SETTING, str, "raw+used",
            "Caching v2 (store-v4 only): what new saves write unless a folder chooses otherwise (Q45.1): "
            "raw+used (raw pulses and every TXY a load uses, the default), raw (raw pulses; TXY converted on "
            "load), txy (TXY only, no raw pulses)."),
    Setting(UPDATES_CHECK_AT_START_SETTING, bool, True,
            "Check for a newer HeLab at start, at most once a day (Settings › General); off, only Help › Check "
            "for Updates… checks."),
    Setting(UPDATES_REPOSITORY_SETTING, str, "",
            "The GitHub repository updates come from: TonyXTYan/HeLabCore, the only one; empty (or anything "
            "else): the default, which is the same."),
    Setting(UPDATES_MODE_SETTING, str, "",
            "What a source checkout updates to (Q65.3): branch (fast-forward only, to commits whose CI passed on "
            "all three OSes) or releases (tag to tag); empty: branch when on one, releases when detached. A "
            "compiled HeLab always checks releases."),
    Setting(UPDATES_PRERELEASES_SETTING, bool, False, "Include pre-releases in the update check."),
    Setting(UPDATES_SKIPPED_SETTING, str, "",
            "The version (releases) or commit (branch) Skip this version stored: not offered at start."),
    Setting(UPDATES_LAST_CHECK_SETTING, str, "",
            "When the last update check succeeded (ISO 8601, UTC): the startup check waits a day after it."),
    Setting(PLUGINS_ENABLED_SETTING, str, "",
            "The plugins that are on (Settings › Plugins), \"<id>@<package>\" joined by commas. Unset: none; "
            "installing a plugin never turns it on."),
)

# Keys under a prefix: Settings → Lab parameters saves only the lab constants the user set,
# ``lab_constants/<key>`` in SI units (``helab.utils.lab_parameters``); unset, the constants
# table's default applies (``helab.analysis.physics.CONSTANTS``).
PREFIXES: tuple[Setting, ...] = (
    Setting("lab_constants/", float, None,
            "A lab constant the user set (Settings → Lab parameters), in SI units; unset: "
            "helab.analysis.physics.CONSTANTS's default."),
)

# Keys older HeLabs saved, now only removed when settings are saved (the example_* pair: Settings →
# General's placeholders, removed by Tony's decision, 2026-10-22).
RETIRED = ("simultaneous_folder_scans", "simultaneous_folder_loads", "example_checkbox", "example_text",
           "view_toggle_thread_status")  # (View › Toggle Thread Status Auto Pop-up: did nothing; Tony, 2026-10-26.)

_BY_KEY = {setting.key: setting for setting in SETTINGS}


def setting(key: str) -> Setting:
    """The table's row for ``key`` (a prefix row for ``lab_constants/<key>``); KeyError if none."""
    found = _BY_KEY.get(key)
    if found is not None:
        return found
    for prefix in PREFIXES:
        if key.startswith(prefix.key) and len(key) > len(prefix.key):
            return prefix
    raise KeyError(f"{key!r} is not in HeLab's settings table (helab/utils/settings_defaults.py)")


def setting_default(key: str) -> Any:
    return setting(key).default


def read_setting(settings: QSettings, key: str, *, typed: bool = False) -> Any:
    """``key``'s saved value, else the table's default; ``typed`` converts it to the row's type
    (as ``QSettings.value(..., type=...)`` does), otherwise it comes as saved. Only bool and str
    rows read typed: PyQt's ``type=int`` is a 32-bit int, so 8 GB (saved or the default) reads
    as 0; numbers are read as saved and converted by their reader."""
    row = setting(key)
    if typed:
        if row.type not in (bool, str):
            raise ValueError(f"{key!r} is a {row.type.__name__}: read it untyped and convert it")
        return settings.value(key, row.default, type=row.type)
    return settings.value(key, row.default)

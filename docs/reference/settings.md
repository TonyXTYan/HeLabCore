# Settings

Open the Settings window with File › Settings... or the **Settings** button on the left toolbar.
It has seven tabs: General, Lab parameters, TXY converter, Scripts, Plugins, Cache and Data roots.

The buttons at the bottom:

- **Save** keeps your changes and closes the window. Changes to converter profiles and the
  actions on the Cache and Data roots tabs (Clear, Remove, Forget and so on) take effect at once,
  without Save.
- **Cancel** closes the window without saving.
- **Reset all settings…** puts every setting back to its default, after asking: folders, load
  options, both cache budgets, window and view choices, and the list of plots to reopen. The
  cache folder's location, the disk cache's contents and your presets are kept. While you work
  offline, it asks whether to keep working offline or go online.

## General

| Setting | What it does | Default | Range |
|---|---|---|---|
| When selecting another folder | What happens to a folder's load when you select another folder: **Cancel the current load**, **Finish the current load in the background**, or **Queue folders kept selected for 3 s**. Also in View › When Selecting Another Folder. | Finish the current load in the background | |
| Simultaneous background I/O operations | How many background loads, folder checks and cache writes run at once, across all tabs. One more lane is always kept for browsing and loading the selected folder in the current tab. | 1 | 1 to 32 |
| Check of cached data | When a folder's cached data is shown and the folder wasn't modified since it was cached, which TXY files HeLab also checks (size and modified time) before trusting the cache: **Swift: the last file**, **Fast: the first and last files**, **Medium: first, last and at least 3 random files (1%)**, **High: first, last and at least 10 random files (3%)**, or **Full: every file (lists the folder)**. If any file differs, HeLab compares every file. | Medium | |
| Live: check again after | While [Live](../how-to/live.md) watches a folder, the time from the end of one check to the start of the next. | 3.0 s | 0.5 to 600 s, in steps of 0.5 s |
| Read files unmodified for | A file modified more recently than this may still be being written, so HeLab leaves it for a later read: when browsing, loading, following Live, checking cached data and converting. | 5.0 s | 2 to 60 s, in steps of 0.5 s |
| Automatically check folder status in view | Check the status of folders in view that have no saved results yet. Also in View › Automatically Check Folder Status in View. | Off | |
| Reopen plots at start | When HeLab starts, reopen the plots that were open when it last quit, with their settings and places. Each runs again on its folder's data in RAM or the disk cache, never reading the folder itself; without cached data it waits until a tab loads the folder. | On | |
| Log files to keep | HeLab writes a log file per session, started again every 1 MB (1 MiB on Windows). At startup it deletes the oldest log files beyond this number. Help › Show log folder shows them. | 300 | 1 to 100,000 |
| Check for updates at start (once a day) | At most once a day, 30 s after HeLab starts, ask GitHub whether a newer HeLab is available ([updating](../how-to/update.md)). Off, only Help › Check for Updates… asks. | On | |
| Updates from | The repository (`TonyXTYan/HeLabCore`, the only one; **Default** names it too), what a checkout follows (**The branch HeLab runs from**, to commits whose tests passed on macOS, Windows and Ubuntu, or **Releases**; a compiled HeLab always follows releases), and **Include pre-releases**. | Default, the branch (releases when not on a branch), off | |

Under **Directory Settings**:

| Setting | What it does | Default |
|---|---|---|
| Temp folder | Where HeLab keeps temporary files. **Browse...** picks another folder, **Open Path** shows it, **Reset to Default** puts the default back. A change applies at the next start. | `HeLab/temps` in your user cache folder: `~/Library/Caches` on macOS, `%LOCALAPPDATA%` on Windows, `~/.cache` on Linux |
| Cache folder | Where the disk cache is. You can't type a path: **Change…** moves the cache, with its contents, to an empty folder (HeLab pauses loading and folder checks while it moves); a folder that already holds a HeLab cache is used as it is from the next start. If the folder can't be used at a start (its drive isn't connected), HeLab says so and uses the default for that session. **Open Path** shows it. | `HeLab/caches` in the same user cache folder |

## Lab parameters

The physical constants every folder and plot starts from. A folder can set its own values
(right-click the folder › Folder constants…), and each plot can override any of them in its own
settings.

Each row shows the value, its source, and a status: `default`, or `set here` once you change it.
**Restore** puts the default back. Values marked `unconfirmed` (in amber) are borrowed from older
lab code: check them on the current setup. Lengths are shown in mm, times in ms and the
wavelength in nm.

| Constant | Default | Notes |
|---|---|---|
| Reduced Planck constant ħ | CODATA | Read only |
| Boltzmann constant k_B | CODATA | Read only |
| Atomic mass constant u | CODATA | Read only |
| He* mass | 6.6465 × 10⁻²⁷ kg (the He-4 atomic mass × u) | For He-3 set it where its data are, see below |
| Gravitational acceleration g | 9.79602 m/s² | |
| He* scattering length a | 7.512 nm | |
| Recoil wavelength λ | 1,083.331 nm | Unconfirmed |
| Detector quantum efficiency | 0.1 | Unconfirmed; at most 1 |
| DLD trigger | 20,500 ms | Unconfirmed; shown only: used to flag incomplete shots, never in a physics formula |
| DLD acquisition | 2,000 ms | Unconfirmed; shown only, as above |

Every editable value must be positive.

**He-3 data:** right-click its folder › **Folder constants…**, tick **Set here** beside **He\* mass** and
choose **He-3** (5.0082 × 10⁻²⁷ kg). Subfolders follow. For one plot, such as the He-3 cloud of a folder
with both, choose **He-3** for **He\* mass** in the plot's Constants. Temperatures (T = m σ_v² / k_B) and the recoil
unit ħk/m follow: with the He-4 mass a He-3 cloud reads 1.327 times too hot. The Bose, Thomas–Fermi and
BEC models are for bosons: use the Gaussian fit for He-3.

## TXY converter

The choices HeLab's own TXY conversions use (see [Convert raw files to TXY](../how-to/convert-txy.md)).

| Setting | What it does | Default |
|---|---|---|
| Conversions use the profile | The detector profile for conversions: a built-in one or one of yours. A profile that no longer exists shows as not found, and conversions use the default. | matlab-2019 |
| Backend | The converter code: **numpy (default; always available)**, **reference (plain Python, slow)**, **rust (optional, compiled)**, **cython (optional, compiled)**, **numba (optional)** or **mlx (optional; Apple GPU)**. Every backend writes the same TXY byte for byte; an optional one that can't run on this computer makes the conversion say why. | numpy |
| HeLab's TXY go to | Where converted TXY files go: **The disk cache's folder (by the folder's data root; else temp)** or **HeLab's temp folder**. Folders you set to write TXY beside their raw files do that instead. | The disk cache's folder |
| Tabs and Live read (when a folder loads again) | The ordered list of TXY a folder's tab and Live read: each shot from the first entry with a usable TXY. **Edit…** changes it. See [Convert raw files to TXY](../how-to/convert-txy.md#which-txy-helab-reads). | |

Under **Profiles**, the list shows the built-in profiles (`matlab-2019`, `matlab-2023-lab-edit`,
`plates-2017`, `plates-2022` and `plates-2025`, the last marked uncalibrated) and yours. Built-in
profiles are read only. **Duplicate…** and **Export…** work on any selected profile, **Edit…**
and **Delete…** on yours only; **Import…** adds a profile from a file and **Show folder** shows
where your profiles are kept. Profile changes are saved at once, not with Save.

## Scripts

This tab has no settings yet. Your script folders, and **Reload when a script is saved**, are in
the Scripts panel: see [Write an analysis script](../how-to/write-a-script.md).

## Plugins

The [plugins](../how-to/plugins.md) installed in HeLab's Python environment. Each has a box that turns it on, and
says which package it comes from, its version, its command and why its last run failed, if it did. All are off until
you turn them on, and turning one on starts nothing by itself.

Below **agent** is what [AI agents](../how-to/agents.md) may do. Its boxes are saved with **Save**.

- The folders they may read, each with **Stop allowing**, which works at once. You allow one from its menu in the folder
  list: **Allow agents to read…**.
- **Agents may write scripts** (on; never on Windows, which can't close them in): they save scripts in a folder of their own and run them closed in: a script reads a copy of the run and the software it needs, not your files.
- **Your script folders that agents may run** (off, each). On Windows, tick only folders whose scripts you trust with your other files and
  the network: [the folders you allow don't limit them there](../how-to/agents.md#your-own-script-folders).
- **Open results folder**, **Open scripts folder** and **Open logs folder**: the pages, scripts and record of calls.

## Cache

What the disk cache holds, the actions that clear it, and both budgets. See
[How HeLab caches data](../explanation/cache.md). Every Clear and Remove asks first and says what
stays.

### Disk cache

The top line shows where the cache is (**Open** shows the folder; move it from the General tab)
and how much of the budget it uses.

| Setting | What it does | Default | Range |
|---|---|---|---|
| Budget | The most the disk cache may hold: cached data, cached analysis and the records database. Nothing is removed to make room without asking. At 80%, automatic loads of folders without cached data pause. | 8 GB (8 GiB on Windows) | At least 1 GB (1 GiB on Windows), in steps of 0.5 |
| Cache policy | What new saves keep, for every folder without its own choice: **Raw + what you load (default)** (raw pulses and each TXY a tab or plot uses), **Raw only, convert on load**, or **TXY only (no raw)**. Changing it removes nothing; switching to TXY only offers to remove the cached raw pulses of the folders that follow this setting. | Raw + what you load | |
| Reuse saved analysis results | A costly plot (Correlations, Release time) shows its result saved for the same data, script and settings instead of computing it again, and saves new ones. Off: plots compute every run and save nothing; saved results stay until cleared. | Off | |
| Live: save to the disk cache every | While Live watches a folder, new shots stay in RAM; once this many wait, the folder's cached data is saved again, and once more when Live stops. | 10 new shots | 1 to 100,000 |

The rows below the budget show what the cache holds, each with its own **Clear…** (or
**Forget…**): Cached data, Folder summaries, Scan failures, Subfolder status, Folder listings,
Cached analysis, Raw pulses and TXY data. **Clear all…** clears all of them except cached
analysis. Folder preferences, HeLab's converted TXY and Presets (**Presets…** lists, renames,
duplicates and deletes them) have their own rows, and Clear all keeps them. An older HeLab's
cache, if one is in the cache folder, has a row of its own, where you can ignore it or clear it.
Clears of cached data, raw pulses, TXY data and converted TXY, and a lower budget, look for the files
first and [list the runs they can't find](../explanation/cache.md#runs-whose-files-helab-cant-find), so they don't
run while **File › Work Offline** is on. **Find moved runs…** shows that list with nothing to clear, to
[point a moved run's cache at its new folder](../explanation/cache.md#when-you-move-a-run-folder).

### Remove old entries

Each row removes what wasn't used, checked or shown in the last N days (1 to 3,650; 90 when the
window opens): cached data, TXY data, HeLab's cached raw pulses, folder records, cached analysis,
or everything. **Include scan failures (automatic checks will try those folders again)** also
forgets folders whose scan failed. These choices aren't saved.

Cached data, TXY data and raw pulses go only once HeLab has found their files in their folders, so what may be the
only copy stays, and so does what is on a drive that isn't connected. This reads the data folders, so it
doesn't run while **File › Work Offline** is on.

### Memory

| Setting | What it does | Default | Range |
|---|---|---|---|
| RAM budget | Loaded folders not shown in a tab are dropped from RAM, least recently used first, until the rest fit. Plots count too: the RAM limits below say when the status bar says so, when a window lists the biggest plots and folders, and above which plots not viewed lately are released (each keeps a picture). Folders shown in tabs and shown, running or Live plots are never dropped, so HeLab can use more than this. Shown as a size and a share of the computer's RAM, for example `16.0 GiB (1/8 of 128 GiB)`. | 1/8 of the computer's RAM | In steps of 1/128 of RAM, from 1 GiB (or one step, if larger) up to half of RAM |
| RAM limits › Status bar shows RAM from | From this share of the RAM budget the status bar shows how much RAM loaded folders and plots use. | 50 % | 10 to 100 % of the RAM budget |
| RAM limits › Biggest plots window at | At this share of the RAM budget a window lists the biggest plots and folders, once per crossing; it opens again only after use drops 5 points below it. | 75 % | 10 to 100 % of the RAM budget |
| RAM limits › Release plots above | Above this share of the RAM budget, loaded folders no tab shows are dropped, then plots not viewed lately are released (each keeps a picture), until under it. | 80 % | 10 to 100 % of the RAM budget |
| RAM limits › Plot memory warning from | A plot whose estimated memory reaches this share of the RAM budget says so on its settings page, with Undo and Cancel. It still runs. | 50 % | 10 to 100 % of the RAM budget |
| RAM limits › Folder load asks above | A folder larger than this share of the computer's RAM (or than the RAM budget) isn't loaded automatically: Load anyway… asks first. | 10 % | 1 to 90 % of RAM, at most the refusal |
| RAM limits › Folder never loads above | A folder larger than this share of the computer's RAM is never loaded, with no override. | 30 % | 1 to 90 % of RAM |
| RAM limits › Plot doesn't run above | A plot whose estimated memory is over this share of the computer's RAM doesn't run: its settings page says so, with Undo, and Rerun is off until the settings bring it under. | 75 % | 10 to 90 % of RAM |
| Reload a released plot when it is shown again | Showing a released plot again (its tab, its window or its settings) draws it again from RAM or the disk cache, never from its folder. Off: only its Reload button does. | On | |

## Data roots

The folders holding a `.helab-root` that HeLab has seen on this computer, with each one's
status, when it was last seen and how much is cached under it. The two lines below the list show
the selected root's path and ID. See [Mark a data root](../how-to/data-root.md).

This tab has no settings; its buttons act on the selected root: **Refresh**,
**Forget location…**, **Delete .helab-root…**, **Clear cached data…**,
**Clear cached analysis…**, and **Review…** for a location waiting for your answer to "same
folder or a copy?".

## Remembered outside the Settings window

HeLab also remembers these choices across restarts:

| Choice | Where | Default |
|---|---|---|
| Work Offline | File › Work Offline: browse and analyse cached data only, reading no source folder or server. | Off |
| Script folders | The folders loaded with **Load Scripts...** in the Scripts panel; **Remove from the list** in its menu forgets one. | None |
| Reload when a script is saved | The menu beside **Load Scripts...** in the Scripts panel. | Off |
| Start Live and auto-convert here when HeLab launches | The **Auto-convert** button's menu, for one folder. | No folder |
| Notify when a converted shot has fewer than N hits | The **Auto-convert** button's menu: a system notification, once per shot (0: never). | 100 |

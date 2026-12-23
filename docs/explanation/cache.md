# How HeLab caches data

HeLab keeps the data you load in two places: in **RAM** for this session, and in a **disk cache**
on this computer so that a folder opens at once next time. This page explains both, the budgets
that keep them in check, and what HeLab will and won't delete.

Caching never changes your data folders: your raw `d` files and TXY files are never touched by
anything on this page.

## RAM and the disk cache

When you load a folder, its shots are held in RAM. If the folder is inside a data root, HeLab
also saves them to the disk cache in the background. Without a data root the folder is **RAM
only**: nothing about it is saved (see [Mark a data root](../how-to/data-root.md)).

Next time you select a cached folder, its data shows straight away ("Cached data found" or
"Cached data loaded"), while HeLab checks the folder for changes ("Checking for changes…").
If the folder wasn't modified, the check looks only at a few of its files; how many is
**Settings › General › Check of cached data** (default **Medium**). Right-click a folder ›
**Retry / Refresh** to compare every file.

Besides each folder's TXY data, the disk cache keeps a copy of the raw pulses (filled in the
background after a folder's data is cached), each folder's counts and status, and, if you turn
on **Settings › Cache › Reuse saved analysis results** (off at first), the results of costly
plots. **Settings › Cache › Cache policy** chooses what new saves keep: **Raw + what you load
(default)**, **Raw only, convert on load**, or **TXY only (no raw)**. Changing it removes
nothing. Right-click › **Cache policy for this folder…** sets it for one folder.

## Files still being written

A file modified within the last few seconds may still be being written by the acquisition
computer. HeLab never reads, caches or counts such a file; it picks it up on a later check.
The time is **Settings › General › Read files unmodified for**: 5 s by default, from 2 to 60 s.
Files dated in the future count as still being written too. The summary line shows
"N still being written" while any are waiting.

A file that can't be opened, because another program has it locked or the drive had an error, costs
only its own shot. The summary line counts it as "unreadable", and HeLab tries it again each time the
folder is loaded or checked. A file that opens but holds no usable data is also "unreadable", and is
read again once it changes, or when you press **Refresh**.

## The disk budget

The disk cache has a budget: by default 8 GB on macOS and Linux, 8 GiB on Windows (at least
1 GB or 1 GiB). Set it in **Settings › Cache**, which also shows how much is used. It counts
cached data, cached analysis and the records; data you removed doesn't count while it waits out
its 10-minute grace period before deletion.

Near the budget, HeLab asks rather than deletes:

- **At 80 %**, a "Disk cache nearly full" window appears once. Automatic loading of folders
  without cached data pauses ("Auto-load paused — disk cache 80% full"); cached folders still
  open, and right-click › **Load data** still works. Choose **Open purge settings**, or
  **Ignore this time** (it asks again if usage rises by another 10 % of the budget).
- **A save that doesn't fit** asks "Disk cache full": **Make room** removes the least recently
  used cached data of other folders until it fits (the window says how much it removes), or
  **Don't cache this folder now**. HeLab looks for those folders' files first. If making room would
  take what may be a run's only copy, it asks again, naming the run.
- **An update that grows a cached folder** while the cache is 80 % full asks "Save the cache
  update?": **Save update** or **Don't cache this update now**.

Either way, the loaded data stays in RAM. HeLab asks one question at a time.

## The RAM budget

**Settings › Cache › RAM budget** is a share of the computer's RAM, in steps of 1/128: 1/8 by
default, at least 1 GiB, at most half. When loaded folders go over it, HeLab drops those no tab
is showing, least recently used first. Folders shown in tabs are never dropped, so HeLab can
use more than the budget.

Plots count too. At 50 % of the budget the status bar says so; at 75 % a window lists the
biggest plots and folders; above 80 % plots you haven't viewed lately are **released**: each
keeps a picture of itself and draws again from RAM or the disk cache when you show it (**Reload
a released plot when it is shown again**, on by default). HeLab never closes a plot, and never
releases the shown, running or Live plot.

**Large folders.** Before loading, HeLab estimates a folder's size from its TXY files. Above the
RAM budget or 10 % of RAM, a folder isn't loaded automatically: the line says
"Large folder · ~X in RAM" with **Load anyway…** and **No auto-load**. Loading it anyway asks
you to tick "I understand this may slow down or stop HeLab". Above 30 % of RAM it doesn't load.

**Plots too large to run.** A plot that can estimate its memory from its settings (the XY, XT,
YT histograms and Plane projections) warns on its settings page from 50 % of the RAM budget, and
still runs. Over 75 % of the computer's RAM it doesn't run: its settings page says so, with
**Undo**, and Rerun is off until the settings bring it under.

**RAM limits.** Every percentage above is a setting, under **Settings › Cache › RAM limits**:
the four shares of the RAM budget first, then the three shares of the computer's RAM. None of the second kind can be set above 90 % of RAM, and the load question is never
above the refusal. The numbers above are the defaults.

## Your choices per folder

Right-click a folder for:

- **Don't cache this folder**: its data stays in RAM only; its tooltip says "Not cached: your
  choice".
- **Don't auto-load this folder**: selecting it no longer loads it; use **Load data**.

Each applies to that folder only, not its subfolders, and needs a data root. Clear all and
purges keep them; **Settings › Cache › Folder preferences › Clear…** resets them.

## Clearing the cache

Everything below asks first and says what goes and what stays. Loaded data stays open.

### Runs whose files HeLab can't find

What HeLab cached of a run may be the only copy left: you archived the run folder, deleted it, or its
drive isn't connected. So before any Clear removes cached data, raw pulses or converted TXY, HeLab
looks in the folders they came from. If every file is there as HeLab read it, the Clear goes ahead.
Otherwise nothing is removed yet, and a list shows each run it couldn't match:

- **Why:** its folder isn't there now, some files are missing, files changed since HeLab read them,
  or HeLab couldn't look (its drive isn't connected).
- **Cached shots** and **Size:** what HeLab holds of the run, as raw pulses and TXY.
- **Files last seen**, and **Where it was**.

HeLab keeps a listed run whole unless you tick it, even if only some of its files are missing. **Clear
the rest** clears only the runs it found every file of; with runs ticked, the button says how many it
deletes; **Cancel** removes nothing. HeLab looks once more just before it deletes, and keeps any run that
isn't exactly as the list showed it. A save still waiting for your answer counts as cached data too.

A cache left by an older HeLab can only be cleared as a whole, so its list has no ticks. Clears of
folder records and of cached analysis don't look: they hold no data of a run. Looking reads the data
folders, so Clears of cached data don't run while **File › Work Offline** is on.

If you only moved a run, don't delete it: **Point to new folder…** in the list keeps its cache
([below](#when-you-move-a-run-folder)).

### When you move a run folder

The cache knows a run by its folder. If you rename a run folder or move it to an archive drive, what
HeLab cached of it stays under the old folder. You can point it at the new one:

- in the list of runs whose files HeLab can't find: select the run and press **Point to new
  folder…**. For several runs, select them and pick the folder that holds them now;
- **Settings › Cache › Find moved runs…** shows that list without clearing anything;
- right-click a folder › **Point its cached data to a new folder…**. Runs in its subfolders go along.

HeLab first compares the files in the folder you pick with the ones it read. The cached data moves
only if **every** file is there and is the same one: same size and time, with a few read in full to be
sure (where the cache still holds what was in them). If a file's time differs (some copies lose it), HeLab reads the whole file and compares its
contents. Files still being written (changed in the last few seconds) are never compared: HeLab asks you
to try again in a moment. Extra files don't matter. If anything differs, nothing changes, and HeLab names the files.

The run's cached raw pulses, TXY data, converted TXY and cached analysis move, with its folder flags,
constants, cache policy and TXY choice. If both folders have one of
these set differently, each keeps its own and HeLab says so.
What the new folder already has cached stays, joined by the shots only the old one had. Cached
analysis is found again if the files kept their
times; if they didn't, HeLab shows it as outdated.

Flags and constants of a folder of runs, such as a day, move with it when you point the whole folder at
its new place and nothing of it is left in the old one. Otherwise they stay, since they apply to the
runs still there. HeLab then says which folder constants no longer apply to the runs that moved: set
them on the new folder if their analyses need them.

The new folder must be in a [data root](../how-to/data-root.md). If the files are still in the old
folder too, HeLab asks before it moves the cache. An older HeLab's cache (store-v3, kept in use) stays
where it is. This reads both folders, so it doesn't run while **File › Work Offline** is on.

### Where to clear

- **Settings › Cache** clears by kind (**Cached data**, **Folder summaries**, **Scan failures**,
  **Subfolder status**, **Folder listings**, **Cached analysis**, and the raw pulses and TXY data
  rows), or everything with **Clear all…** (which keeps cached analysis, folder preferences and
  presets). **Remove old entries** removes what you haven't used for a number of days. It
  never asks about runs whose files HeLab can't find: it keeps them, and the Cache tab says how many.
- **Settings › Data roots › Clear cached data…** clears one data root.
- Right-click a folder › **Clear loaded data cache** clears that folder. **Don't cache this folder**
  offers the same.
- [Folder info](../how-to/folder-info.md#clearing-one-folder) clears one folder by kind.
- Lowering the **Budget** below what is used removes the least recently used cached data, and names
  the runs it would take the only copy of.

## What HeLab never deletes without asking

HeLab never removes your data, cached data, records, folder choices, folder constants or presets
unless you ask. The only things it tidies by itself are:

- files of cached data you removed or that a newer save replaced, after a grace period, and
  what a save that was cut short left behind, once over an hour old;
- saves still waiting for your answer (Make room), after an hour;
- at startup, cache folders from older HeLab versions and log files beyond **Log files to keep**
  (Settings › General, 300 by default);
- the oldest entries of lists kept only for this session;
- loaded folders and plots, to stay within the RAM budget, as described above;
- the converter's own unfinished temporary files, once over an hour old.

## The cache folder

Each computer has its own disk cache. By default it is in `~/Library/Caches/HeLab/caches` on
macOS, `%LOCALAPPDATA%\HeLab\caches` on Windows and `~/.cache/HeLab/caches` on Linux.
**Settings › Cache** shows where, with **Open**.

To move it, use **Settings › General › Cache folder › Change…**. The new folder must be empty
or new (or already hold a HeLab cache, see below), writable, with enough free space, and not on a network drive or in a synced folder.
HeLab pauses loading and folder checks while it moves, and keeps the cache's contents. If the
move is interrupted, HeLab finishes or undoes it at the next start.

A move to another disk copies the cache and reads the copy back before it uses it, so it takes about twice
as long as the copy alone. Only then does HeLab delete the old folder's files, one by one: those it copied and
that haven't changed since. Anything else in that folder stays, and HeLab says where. If the move was interrupted, the next
start reads the copy again first, which can take a while for a large cache; if anything is missing or
different, HeLab deletes nothing, says so and keeps both folders.

If the cache folder can't be used when HeLab starts (it is on a drive that isn't connected, say), HeLab
says so and uses the default folder for that session only. Presets, folder constants and saved results
kept in your own cache folder aren't there meanwhile. Connect the drive and restart HeLab to use it
again. To keep the default folder instead, choose it with **Change…**.

Choosing a folder that already holds a HeLab cache moves nothing: HeLab offers to use that cache from
the next start, and leaves the current one where it is. The two are never merged.

If the cache's records file is missing, empty or damaged, HeLab can't tell which file belongs to which run. It
then keeps the whole cache as it is, renamed to `store-v4.kept-` and the date in the same folder, starts a new one and tells
you where the old one is. HeLab can't read the old one any more and never removes it: keep it if it may hold the only copy
of a run's raw pulses, else delete the folder yourself. Presets and folder choices saved in it start afresh. In the same way, a cached file whose own
record was lost is kept. The **Kept without records** row in **Settings › Cache** shows both, with their size, which
doesn't count toward the budget.

If the cache folder also holds an older HeLab's cache, the **Older cache (store-v3)** row in
**Settings › Cache** lets you keep reading it, ignore it or clear it.

While **File › Work Offline** is on, HeLab browses and analyses cached data only, reading no
data folder or server.

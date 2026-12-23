# Copying and packing run folders, and reading zips

Reference detail for agents. The plan and Tony's decisions: [roadmap](../../roadmaps/archives.md). User's page:
[Copy a run](../../docs/how-to/copy-folders.md),
[Pack a run into a zip](../../docs/how-to/pack-folders.md),
[Open a zipped run](../../docs/how-to/zip-folders.md).

## The parts

| Module | What |
|---|---|
| `helab/archive/manifest.py` | `FileEntry`, `Manifest`, `content_id` (hash of the sorted name, size, SHA-256 list; dates and container don't count). System files (`SYSTEM_FILES`) are never part of a run |
| `helab/archive/diskio.py` | `DiskFile`: read from the disk, not the OS's file cache (`F_NOCACHE`; `FILE_FLAG_NO_BUFFERING` with aligned blocks; `posix_fadvise(DONTNEED)`), seekable. `written`: fsync |
| `helab/archive/records.py` | one JSON record per task in `<app folder>/archive/<id>.json`, its index in `<id>.manifest.json`; written atomically by the helper; fields a newer HeLab added are kept |
| `helab/archive/names.py` | which paths are in an archive, by their text alone (the app may ask) |
| `helab/archive/methods.py` | the compression methods, their levels, what opens each; `compress`, `Stream` |
| `helab/archive/presets.py` | `CANDIDATES`, `Measured`, `pick` (the three presets), `Presets` (the `zip_presets` setting) |
| `helab/archive/zip_write.py` | the zip format, written so that it can be resumed: `Entry`, `header`, `finish` |
| `helab/archive/zip_read.py` | `ZipArchive`: a zip's files, folders, dates and bytes; `ArchiveError` (an `OSError`) |
| `helab/io_ops/archives.py` | the source calls of `infra` for paths in archives |
| `helab/io_ops/packing.py` | a record of kind `pack`: `pack`, `verify`, `recheck` |
| `helab/io_ops/zip_benchmark.py` | the `zip_benchmark` operation: `measure`, `clean` |
| `helab/io_ops/transfer.py` | the helper's operations: `archive_check` (`check`), `archive_copy` (`run`, `discard`, `recheck`, `mark`, `unmark`) |
| `helab/views/folder_copies.py` | `FolderCopies`, one per app (`FolderCache.folder_copies`): records and jobs in memory, the Live block, `move` and `follow` |
| `helab/views/CopiesWindow.py` | `CopyFolderDialog`, `MoveFolderDialog`, `PackFolderDialog`, `CopiesWindow` |
| `helab/views/ZipBenchmark.py` | `ZipBenchmark` (one per app, `FolderCopies.benchmark`), `ZipBenchmarkDialog` |

`helab/archive` is standard library only (but `zstandard`, for Zstandard zips) and touches no source folder but through `DiskFile` (whose caller guards the path).

## The copy (`transfer.run`)

Steps in the record: `started` → `copied` → `verified` → `placed` (or `discarded`).

1. The record is saved before anything else. The source is listed (`list_run`): links, junctions and anything but files and
   folders refuse it; a file changed within the settle time refuses it.
2. `.<name>.helab-moving` appears beside the target with its mark `.helab-move-<id>` already in it: both are made in a folder named as the
   mark, which only this task uses, then renamed (`_make_staging`; `_drop_making` clears what a stop left). The mark
   is a journal: one JSON line per finished file (name, size, source date, SHA-256, date kept there). A line cut short is
   ignored, so that file is copied again.
3. Each file: exclusive create, hashed as read, `fstat` before and after (and never read past its listed size: a growing file would
   never end), fsync, `utime`, then its journal line.
4. All files are read back with `DiskFile` and hashed. A mismatch takes the file's line back, so Resume copies it again. The names
   there are compared with the source's (a drive that ignores capitals would keep one of two).
5. The source is listed again and must be the same (`Listing.contents`). The index is saved, then `verified`.
6. Folder dates, then one rename to the target that refuses a taken name in the same step (`diskio.rename_new`; a plain rename on macOS and
   Linux replaces an empty folder made there since). `placed`, then the mark is removed. A crash between the rename and the
   record is recognised by the mark inside the target (`owned(target)`).

**Every stop is a kill.** Cancel, quitting, a timeout (300 s without progress) and Work Offline all kill the helper. Nothing relies on
clean-up code, and `tests/test_transfer.py` stops it at every step. What is ever deleted is inside a staging folder with this
task's own mark (`owned`: a real folder, never a link), at Resume (`_tidy`, a file being copied again) or Discard.

**Dates.** A raw file's mtime is its shot's time and part of the cache's fingerprints. A drive that changes one by up to 2 s is
accepted and recorded (`dates_exact` false: cached data won't match the copy); more is refused.

**Check again** (`recheck`): files whose contents differ are the record's `error`. Changed dates and added files are its `drift`, said apart,
since the copied bytes are whole but the folder would load with other shot times or shots. A copy with drift in its dates isn't
the run any more: nothing that relies on a copy may go by the contents alone.

**Errors** are `TransferError` in plain words, saved in the record (`error`) and sent as `transfer_state`, then `error`.

## In the app

- **Lane:** [the transfer lane](io-and-browsing.md#the-shared-io-queue).
- **One key per task:** a resume has the stopped helper's request key, so `IOService.blocker` holds it until that
  exit is confirmed; after a task that ended by itself the generation goes up, since `submit` takes an equal key still in `active` as a duplicate.
- **The Live block** (Tony, 2026-12-21: refused, not warned): `FolderCopies.in_use` (Live or a conversion on the folder, inside it or
  above it, in any tab) stops a copy; `copying` stops `live_unavailable` and `convert_unavailable`. Paths compare by text.
- **Same names.** `_run` refuses a file whose name is there already, and `_names_lost` runs before the read-back, so a drive that ignores
  capitals or accents is named as the reason, never as a bad drive. `_tidy` and `_drift` compare names as `same_name` does (HFS+).
- `placed` lists the destination's parent again in tabs showing it. `events.COPY_DONE` and `COPY_STOPPED` notify.

## Moving (`FolderCopies.move`)

A copy (`Record.kind` `move`; `transfer.run` treats it as `copy`) and then, once it is `placed` and its helper ended well, `follow`:
`FolderCache.repoint(source, target, original=True)` ([cache-store](cache-store.md)). HeLab has one function that re-keys cached data, and this is it: it compares
the files itself, moves each run in one transaction or not at all, and never touches a source folder.

- The original stays, unrenamed. `transfer.mark` is a separate step the user types a name for.
- `Record.cache_note` says what became of the cached data, `cache_at` when all of it moved (0: not, so `follow` may be tried again, from
  **Move cached data**, also for a copy and also once the original is marked). A crash between the copy and `follow` leaves that button.
- The cache's job isn't in the transfer lane: `Job.owner` names it, and `repointed` then `cacheAdminDone` end it.
- With the original still there, settings of folders that hold no cached data themselves (a day of runs) stay on the original's; `constants_above` names
  them in the note, since a run's analysis would otherwise change its constants unsaid.
- Settings set differently in both folders stay in both (`repointed.settings_left`), and the note says so (`RepointDialogs.left_text`).
- `transfer_checked.root` (a `.helab-root` in the destination or above it) lets the dialog say beforehand that nothing is cached there.
- Not for a zip: `run.zip` is a folder with a cache of its own, and nothing re-keys to it yet.

## Marking an original (`transfer.mark`)

Renames `Record.source` to `<name> (deletable)` (`deletable_suffix`), at the user's typed word. Nothing in HeLab deletes a source folder.

- Checked at that moment, never from the record, in this order: the source lists as its manifest says (names, sizes, dates); this copy reads
  back whole, and `copies_before_deletable` distinct places in all do (records with the same `content_id`, `Record.counts`, and a manifest with
  the same dates, since `content_id` leaves dates out); every file of the source is read again and hashed (`_original_unread`), with its size,
  date and change time the same before and after; the source is listed once more; the rename.
- **One place, two paths** (a share mounted twice): `realpath` can't tell, so `_same_files` compares inode numbers and change times of up to 20
  files, and after the rename a file of every counted copy is opened (`_opens`): one that went away was the original itself, and the rename is undone.
- **Coarse dates:** a folder copy more than `DATE_CLOSE_NS` (0.1 s) off in any date (`Record.dates_coarse`: FAT32, HFS+) doesn't count; exFAT's
  10 ms and NTFS's 0.1 µs do.
- The source is hashed because a correction in place can keep a file's size and date: then only the source has it.
- `Record.original` says where the original is now. The mark is the folder's, so `_note_original` writes it in the record of every copy of that
  source, whatever its step, and `unmark` works from any of them.
- **The record goes first:** `mark` notes the new name, then renames; `unmark` renames, then clears the notes. So the new name is never on the disk
  alone, and `unmark` goes by what is there: the marked folder (rename it), only the original name (clear the notes), both or neither (say where).
  `tests/test_mark_original.py` stops both at every write and at the rename. A source already under the new name with nothing noted (renamed by
  hand, record removed) is noted by `mark` after the same checks.
- While a `mark` or `unmark` runs, every action on a copy of a related source or of the same contents is refused (`FolderCopies.refusal`),
  since its record is written too. The app rereads the records when one ends (`_reread`): a killed helper may not have said what it wrote.
- A refusal is kept in `FolderCopies.said`, not in the record's `error`: the copy itself is fine.
- **Default 2** copies besides the original (Tony, 2026-12-21: two verified copies before deletion). Places are counted, not drives; the dialog says
  so. A copy with changed dates (`Record.dates_changed`) or with raw or TXY files added (`shots_added`) doesn't count; one with other files added
  (notes, results) does.
- The other copies are checked in the same job, so the app keeps each `transfer_state` by its record's own id, never by the job's.

## Packing (`packing.pack`)

The same record, staging folder, mark, lane, Live block and window as a copy (`Record.kind` `pack`, its choices in `Record.options`).
What differs:

- **Own writer.** `zipfile` can't resume and compresses on one core. The main thread reads in shot order and writes; half the cores compress
  whole files (`WHOLE`, 64 MB; a larger file goes in blocks and its header is rewritten). At most `WAITING` (256 MB) is read but not yet
  written.
- **The mark is the zip's own list so far:** one line per entry (`Entry.values`, SHA-256), written after its bytes. Resume keeps the longest
  start that the folder still has unchanged and in the same order, cuts the zip there and goes on. A read-back mismatch cuts
  it at the first bad file.
- **The index is the last file**, not the first as the roadmap has it: its hashes are known only then, and next to the zip's
  list both take one read.
- **`take_name`:** a plain rename would replace a file there on macOS and Linux, so the zip takes its name by `diskio.rename_new`; where a
  disk can't, by a hard link; where it has none either, by an empty file of its own (exclusive create) that the zip then replaces. That
  claim is noted in the staging folder first, so a stop in between is recognised (`unclaim`: only an empty file, only with the note).
- **What opens a zip** (`Method.opens`, shown in the dialog) is only what `tests/test_zip_tools.py` runs on each system.
- `left_out` above 0 (kinds not packed) is in the record and the index: such a zip isn't a copy of the run, and must never count as one when
  originals are marked.

## Comparing settings (`zip_benchmark.measure`)

- **Sample:** files evenly spaced through the listing (each kind in shot order), so kinds count as in the run; at most 16 MB of one file; held in
  memory. Its reading time gives the run's drive speed. Packed in `mixed` order, so that any first part of it holds every kind.
- **Pack time** is the wall clock's from the first file to the end of `fsync`, on `packing.threads()` cores; **read time** is one core through `ZipArchive`
  on a `DiskFile`, the better of two. A slow method stops after 8 s with fewer files.
- **Test zips:** `<place>/.helab-bench-<id>/sample.zip`, one at a time, marked. The helper deletes the folder at its end, failed or not, and says whether it is gone. A killed one can't, so the place
  and id are in the `zip_benchmark_scratch` setting (a list) from before it starts until a `clean` says the folder is gone, which it never does while the drive is away.
- It runs in the transfer lane, so never beside a copy or a pack; a pause waits between methods, never inside a timed part.

## Reading a zip as a folder

- **One seam.** `infra`'s source calls ask `archives.find(path)`: `run.zip` answers as a folder, `run.zip/d1.txt` as a file in it.
  Converting and the raw layer open raw files with `archives.SourceFile`. A path without `.zip` in it costs one text
  search; one with costs a stat of the archive per helper, since a real folder may have such a name (then it stays one). New
  code that opens a source file must use `SourceFile` or `_read_txy_file`, not `open`.
- **`_lstat` of the archive itself is the file on the disk**, unlike `_stat`: code that must know what is really there uses it.
- **A folder in an archive has the archive's (size, date)**, so the quick check is one stat; nothing in it can change alone.
- **Dates**, first found first: the zip's index, then the index of a run inside it (`run_042/helab-manifest.json`), each only for files whose
  size it gives too, the NTFS extra field, the Unix one, zip's own
  (2 s, local time, taken as this computer's).
- **Fail, never guess:** each read ends with the CRC-32, and a mismatch is an `ArchiveError`, which a load counts as an unread shot with its
  reason. Two entries of one name, a file and a folder of one name, encryption and unknown methods are refused. `__MACOSX` (unless the zip has HeLab's index at its
  top) and links are left out.
- **No name leads outside the zip.** Every name in a path passes `names.usable_part` before anything is joined: `..` and zero bytes never pass,
  and on Windows neither do drives, devices, reserved characters or a trailing dot or space (`os.path` would turn `C:` or `NUL`
  into another place). Such an entry is left out, but a raw or TXY file under one refuses the zip, so no shot goes missing unsaid. New code that makes
  paths from a zip's names must go through `ZipArchive.files` and `folders`.
- **A zip still being copied:** an unasked scan skips it until it is settled (no failure in its history); opened by hand, a failure says it may
  still be being written. A new one that opens is read, since each file in it has a checksum.
- `file_manager.open_command` shows a zip where it lies: macOS's `open` would unpack it beside itself.
- **An archive is in a data root, never one:** a `.helab-root` inside, in any folder, is hidden, `_read_marker` finds none, `create_root` refuses.
- **Read only:** Live, beside, a marker and (for now) Copy to… are refused, by the path's text in the app and again in the
  helper.
- **Its cache is its own.** It isn't yet shared with the folder the zip was made from (roadmap §6, question 2).

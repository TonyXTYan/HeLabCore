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
2. `.<name>.helab-moving` is made with an exclusive `mkdir` beside the target, then the mark `.helab-move-<id>` in it. The mark
   is a journal: one JSON line per finished file (name, size, source date, SHA-256, date kept there). A line cut short is
   ignored, so that file is copied again.
3. Each file: exclusive create, hashed as read, `fstat` before and after (and never read past its listed size: a growing file would
   never end), fsync, `utime`, then its journal line.
4. All files are read back with `DiskFile` and hashed. A mismatch takes the file's line back, so Resume copies it again. The names
   there are compared with the source's (a drive that ignores capitals would keep one of two).
5. The source is listed again and must be the same (`Listing.contents`). The index is saved, then `verified`.
6. Folder dates, then one rename to the target, which must not exist. `placed`, then the mark is removed. A crash between the rename and the
   record is recognised by the mark inside the target (`owned(target)`).

**Every stop is a kill.** Cancel, quitting, a timeout (300 s without progress) and Work Offline all kill the helper. Nothing relies on
clean-up code, and `tests/test_transfer.py` stops it at every step. What is ever deleted is inside a staging folder with this
task's own mark (`owned`: a real folder, never a link), at Resume (`_tidy`, a file being copied again) or Discard.

**Dates.** A raw file's mtime is its shot's time and part of the cache's fingerprints. A drive that changes one by up to 2 s is
accepted and recorded (`dates_exact` false: cached data won't match the copy); more is refused.

**Errors** are `TransferError` in plain words, saved in the record (`error`) and sent as `transfer_state`, then `error`.

## In the app

- **Lane:** [the transfer lane](io-and-browsing.md#the-shared-io-queue).
- **One key per task:** a resume has the stopped helper's request key, so `IOService.blocker` holds it until that
  exit is confirmed; after a task that ended by itself the generation goes up, since `submit` takes an equal key still in `active` as a duplicate.
- **The Live block** (Tony, 2026-12-21: refused, not warned): `FolderCopies.in_use` (Live or a conversion on the folder, inside it or
  above it, in any tab) stops a copy; `copying` stops `live_unavailable` and `convert_unavailable`. Paths compare by text.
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
- `transfer_checked.root` (a `.helab-root` in the destination or above it) lets the dialog say beforehand that nothing is cached there.
- Not for a zip: `run.zip` is a folder with a cache of its own, and nothing re-keys to it yet.

## Marking an original (`transfer.mark`)

Renames `Record.source` to `<name> (deletable)` (`deletable_suffix`), at the user's typed word. Nothing in HeLab deletes a source folder.

- Checked at that moment, never from the record: the source lists as its manifest says (names, sizes, dates), this copy reads back whole,
  and `copies_before_deletable` distinct places in all do (records with the same `content_id`, `left_out` 0). The source is listed once more
  just before the rename.
- `Record.original` says where the original is now; `unmark` renames it back. A stop between the rename and the record is noted the next
  time `mark` runs.
- A refusal is kept in `FolderCopies.said`, not in the record's `error`: the copy itself is fine.
- **Default 1** is the merged roadmap's (`archive.copies_before_removal`). Tony's words on 2026-12-21 were two verified copies before
  *deletion*, which HeLab doesn't do.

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
- **`take_name`:** a file's rename replaces one there on macOS and Linux, unlike a folder's, so the zip takes its name by a hard link, or
  where the disk has none by an empty file made exclusively and then replaced.
- **What opens a zip** (`Method.opens`, shown in the dialog) is only what `tests/test_zip_tools.py` runs on each system.
- `left_out` above 0 (kinds not packed) is in the record and the index: such a zip isn't a copy of the run, and must never count as one when
  originals are marked.

## Comparing settings (`zip_benchmark.measure`)

- **Sample:** files evenly spaced through the listing (each kind in shot order), so kinds count as in the run; at most 16 MB of one file; held in
  memory. Its reading time gives the run's drive speed.
- **Pack time** is the wall clock's from the first file to the end of `fsync`, on `packing.threads()` cores; **read time** is one core through `ZipArchive`
  on a `DiskFile`, the better of two. A slow method stops after 8 s with fewer files.
- **Test zips:** `<place>/.helab-bench-<id>/sample.zip`, one at a time, marked. The helper deletes the folder at its end. A killed one can't, so the place
  and id are in the `zip_benchmark_scratch` setting from before it starts until a `clean` says the folder is gone.
- It runs in the transfer lane, so never beside a copy or a pack; a pause waits between methods, never inside a timed part.

## Reading a zip as a folder

- **One seam.** `infra`'s source calls ask `archives.find(path)`: `run.zip` answers as a folder, `run.zip/d1.txt` as a file in it.
  Converting and the raw layer open raw files with `archives.SourceFile`. A path without `.zip` in it costs one text
  search; one with costs a stat of the archive per helper, since a real folder may have such a name (then it stays one). New
  code that opens a source file must use `SourceFile` or `_read_txy_file`, not `open`.
- **`_lstat` of the archive itself is the file on the disk**, unlike `_stat`: code that must know what is really there uses it.
- **A folder in an archive has the archive's (size, date)**, so the quick check is one stat; nothing in it can change alone.
- **Dates**, first found first: the index at its top (only for files whose size it gives too), the NTFS extra field, the Unix one, zip's own
  (2 s, local time, taken as this computer's).
- **Fail, never guess:** each read ends with the CRC-32, and a mismatch is an `ArchiveError`, which a load counts as an unread shot with its
  reason. Two entries of one name, a file and a folder of one name, encryption and unknown methods are refused. `__MACOSX`, links and names
  with `..` are left out.
- **An archive is in a data root, never one:** a `.helab-root` inside is hidden, `_read_marker` finds none, `create_root` refuses.
- **Read only:** Live, beside, a marker and (for now) Copy to… are refused, by the path's text in the app and again in the
  helper.
- **Its cache is its own.** It isn't yet shared with the folder the zip was made from (roadmap §6, question 2).

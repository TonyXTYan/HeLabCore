# Copying run folders

Reference detail for agents. The plan and Tony's decisions: [roadmap](../../roadmaps/archives.md). User's page:
[Copy a run](../../docs/how-to/copy-folders.md).

## The parts

| Module | What |
|---|---|
| `helab/archive/manifest.py` | `FileEntry`, `Manifest`, `content_id` (hash of the sorted name, size, SHA-256 list; dates and container don't count). System files (`SYSTEM_FILES`) are never part of a run |
| `helab/archive/diskio.py` | `DiskFile`: read from the disk, not the OS's file cache (`F_NOCACHE`; `FILE_FLAG_NO_BUFFERING` with aligned blocks; `posix_fadvise(DONTNEED)`), seekable. `written`: fsync |
| `helab/archive/records.py` | one JSON record per task in `<app folder>/archive/<id>.json`, its index in `<id>.manifest.json`; written atomically by the helper; fields a newer HeLab added are kept |
| `helab/io_ops/transfer.py` | the helper's operations: `archive_check` (`check`), `archive_copy` (`run`, `discard`, `recheck`) |
| `helab/views/folder_copies.py` | `FolderCopies`, one per app (`FolderCache.folder_copies`): records and jobs in memory, the Live block |
| `helab/views/CopiesWindow.py` | `CopyFolderDialog`, `CopiesWindow` |

`helab/archive` is standard library only and touches no source folder but through `DiskFile` (whose caller guards the path).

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

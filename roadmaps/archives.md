# Run archives: index, pack, move and read

Horizon: near term. Added: 2026-12-21; Tony asked for "move to and zip" on 2026-12-23 ([status](#status)).
Priority and completion: [overview](_readme.md). Companion plan for runs larger than RAM:
[large runs](large-runs.md).

Status words used below: **Proposed** (a default this design picks, open to change),
**Open** (needs Tony's answer, listed in [Questions](#questions-for-tony)), **Inferred** (a
number or behaviour estimated, not measured on lab data).

## Status

| Part | State |
|---|---|
| Index with SHA-256, staged and resumable copy, read back from the disk, Live block | built (2026-12-23): [how it works](../.ai/architecture/archives.md) |
| **Copy to…** for plain folders, Window › Copies | built (2026-12-23) |
| Mark an original as deletable (rename, never delete) | built (2026-12-23) |
| **Move to…**, with the cached data following | built (2026-12-23): a copy, then the cached data; the original stays until the user marks and deletes it |
| Read a zip as a run folder | built (2026-12-23). Not yet: reusing the original folder's cached data (§6) |
| **Pack into zip…**, five methods, resumable | built (2026-12-23) |
| **Compare zip settings**, with three presets | built (2026-12-23) |
| Per-drive catalogue, pointer files, other formats, cloud | not started |

**Where the built copy differs from the text below:**

- Each copy's record and index stay in HeLab's app folder on this computer (`archive/<id>.json`,
  `<id>.manifest.json`): no per-drive catalogue yet, and nothing is added to the copied folder.
- A copy runs in a lane of its own instead of a background slot.
- An unfinished copy waits for the user's Resume; nothing goes on by itself at a start.
- A folder holding a link is refused.
- `archive.recent_change_warning` is `copy_recent_change_minutes`.
- `archive.copies_before_removal` and `archive.deletable_suffix` are `copies_before_deletable` and `deletable_suffix`. Marking works for
  any finished copy or zip, checks everything again first, and can be undone. No delete step is built.
- A zip's index is its last file, not its first, and there is no sidecar file: HeLab's app folder has the index too.
- Zstandard zips are written and read on every Python, with the `zstandard` package.

## Purpose

The lab keeps detector runs on archive drives in several places. A run folder holds the
raw TDC files `d<N>.txt`, MATLAB's TXY `d_txy_forc<N>.txt`, HeLab's own conversions
`d_txy_helab_<tag>_<N>.txt` (when written beside) and odd extras (logs, notes). Tony's
workflow (2026-12-21, voice call):

1. Index a run folder: note its files.
2. Package the folder into an archive (zip), from inside the HeLab app.
3. Copy or move runs between folders and drives, for example from the acquisition PC to an
   archive drive.
4. Point to the archive from the archive folders (Tony suggested symbolic links).
5. HeLab reads archives directly, as if they were folders: zip, 7z, ISO, DMG and the other
   common formats.
6. Never package or move a folder Live is following (Tony: a hard block, not a warning).

## What HeLab does today (the seams this design uses)

- **All source I/O goes through a few traced calls** in `helab/io_ops/infra.py`: `_scandir`,
  `_stat`, `_lstat`, `_isdir`, `_entry_stat`, `_read_txy_file`, `_read_marker`. Every
  listing, scan, load, Live check and conversion reads source folders through them, in the
  isolated helper processes (`helab/io_helper.py`), never on the GUI thread. This is the one
  place a virtual file system can slot in.
- **File kinds** come from one table (`helab/utils/file_kinds.py`: RAW, TXY, HELAB_TXY).
  An index reuses it to label files.
- **Identity** is the data root: the nearest `.helab-root` marker plus the relative path
  (`root://<uuid>/run_042`, [data roots](data-roots.md)). Cached data is keyed by it, and
  the same UUID at a new location is a known "same folder or copy" question.
- **Fingerprints** are each file's (size, mtime); a shot's time is its raw file's mtime
  (DLD D7). Anything that changes mtimes changes fingerprints and shot times.
- **Settled files**: a file modified within the settle time (default 5 s) is never read.
- **Background work** runs in pausable background slots, refused by Work Offline, and
  shows in the Activity window with Cancel, Retry and Pause.

## Design overview

```text
run folder ──index──▶ manifest (files, sizes, mtimes, SHA-256, run facts)
     │                     │
     └──pack──▶ run_042.zip (manifest first, then files in shot order)
                     │ verify: read every member back, compare with the manifest
                     ▼
     copy/move ──▶ archive drive (data root) ── catalogue line: where this run lives
                     │ verify again at the destination
                     ▼
     pointer file in the browsing tree ──▶ resolves to the archive by root UUID
                     │
     read layer: the tree shows run_042.zip as a folder; loads read members in place
```

Each step is separate and safe to stop between. No step deletes anything; removing
originals is its own explicit action at the end ([Safety](#safety)).

## 1 · The index (manifest)

**Proposed.** One JSON file per run, `helab-manifest.json`, same style as `.helab-root`
(small, versioned, unknown fields ignored, other versions refused):

```json
{
  "helab": "manifest", "version": 1,
  "run_id": "6b0f…",                     // UUID given when first indexed, kept by every copy
  "content_id": "sha256:…",              // hash of the sorted (relative path, size, sha256) list
  "created_at": "2026-12-21T08:40:00Z",
  "made_by": {"helab_version": "0.0.11", "host_id": "<machine random id>"},
  "origin": {"root": "<root uuid>", "relative": "2026/12/run_042", "path_hint": "…"},
  "summary": {
    "files": {"raw": {"count": 512, "bytes": …}, "txy": {…}, "helab_txy": {…}, "other": {…}},
    "shots": {"first": 1, "last": 512, "missing": [77]},
    "raw_time": {"first_ns": …, "last_ns": …}      // run start and end, from raw mtimes
  },
  "files": [
    {"name": "d1.txt", "size": 123456, "mtime_ns": 1766300000123456789,
     "sha256": "…", "kind": "raw", "shot": 1}
  ],
  "note": ""                                       // free text the user may add
}
```

- **mtime_ns is the authority for fingerprints and shot times.** Zip stores DOS times: 2 s
  resolution, local time, no time zone; Python's `zipfile` writes nothing finer. The read
  layer reports each member's size and mtime from the manifest, so an archived run has the
  same fingerprints as the folder it came from, its cached data stays valid and its shot
  times stay exact. Extracting restores mtimes from the manifest (`os.utime`).
- **content_id** says two copies hold the same bytes, wherever they are and whatever holds
  them: a folder, a zip or a 7z of one run share it, since it ignores the container, its
  compression and its timestamps. **run_id** says copies descend from one indexing.
- **Where it lives.** Inside the archive as its first member, stored uncompressed (cheap to
  read without inflating anything), and as a sidecar `run_042.helab-manifest.json` next to
  the archive so a catalogue can be rebuilt without opening archives. **Proposed:** not
  written into the original folder by default: writing there changes the folder's mtime
  (one amber clock and a full check), and the acquisition PC may not be writable.
- **Run facts** beyond files (lab parameters, folder constants, flags) stay in HeLab's
  store and in lab packs; the manifest carries file facts and a note only, so it never
  carries lab configuration into a public format.
- **Hashing cost.** SHA-256 runs at roughly 1–2 GB/s on CPUs with SHA instructions
  (inferred); a 1 GbE share delivers about 0.1 GB/s. Hashing while reading is close to free
  next to the transfer, so every pack and copy hashes.

## 2 · Packing (in the app)

**Where it lives in the UI (Proposed).** Right-click a run folder in the tree, or File ›
Archive:

- **Index folder…**: write or show the manifest only.
- **Pack into zip…**: a dialog with destination (beside the folder, one of the archive
  destinations a lab pack or Settings lists, or Browse…), which kinds to include (default
  all), compression (Deflate, default; Store), and an estimate of size and time from the
  folder's saved sizes. It runs as a background task in the Activity window: files and
  bytes done, rate, time left, Pause and Cancel.
- Several folders selected: one task per folder, queued, one running at a time.

**Format choice (Proposed): zip, one member per file, Deflate.**

| Format | Random access to one member | Reads natively on | Python | Verdict |
|---|---|---|---|---|
| zip, Deflate or Store | yes (central directory) | Windows, macOS, Linux | stdlib `zipfile` | **default** |
| zip, Zstandard (method 93) | yes | few tools (not Windows Explorer) | stdlib from 3.14 only (inferred: PEP 784) | later option |
| 7z non-solid | yes | needs 7-Zip on Windows | `py7zr` (extra dependency) | read; pack optional |
| 7z solid (the 7-Zip default) | no: a member costs decompressing its block up to it | — | `py7zr` | read only, warn |
| tar.zst / tar.gz | no (a stream) | Linux, macOS; Windows 10+ `tar` | stdlib (zst from 3.14) | read; pack optional |

Why zip: one member read costs one seek and one inflate, every lab OS opens it without
installs, and HeLabCore's Python range (3.11–3.14) reads it with the standard library.
Solid 7z or tar.* compress better but make "read shot 77" cost decompressing everything
before it. Zip64 is on (runs over 4 GB or 65 535 files).

**Member order.** Manifest first, then files grouped by kind and sorted by shot number, so a
whole-run load reads the archive front to back.

**Compression expectation (Inferred, to measure).** TXY and raw files are ASCII numbers;
Deflate typically gives about 2–3× on such text. Over a share that is also a speed gain:
inflate runs at a few hundred MB/s per core, faster than 1 GbE, so fewer bytes cross the
network. Opening one archive instead of thousands of files also removes per-file SMB round
trips (about 1–5 ms each, inferred: tens of seconds for 10⁴ files).

**Steps of a pack, each checked before the next:**

1. **Refuse** if Live or a conversion is using the folder ([Live block](#the-live-block)).
2. **Index**: list the folder, stat and hash every file (streamed, never whole files in RAM).
3. **Write** `.run_042.zip.helab-moving` (the staging name `helab/utils/cache_move.py` already
   uses) with exclusive create (never overwrite), member by member, hashing each member's
   bytes again as written.
4. **Re-check the source**: list it again; any file added, removed, resized or with a new
   mtime since step 2 aborts the pack (the folder was still changing).
5. **Verify**: close, reopen the staged file from disk, read every member, compare size and
   SHA-256 with the manifest (zip's own CRC-32 is checked on the way too).
6. **Rename** it to `run_042.zip`, write the sidecar manifest, add a catalogue line.

Cancel or a failure deletes only the staged file this task created (its task record names it). The source folder is only read.
A pack paused for a long time re-runs step 4 before finishing.

## 3 · Copy and move between folders and drives

**Where it lives in the UI (Proposed).** Right-click › **Copy to…** and **Move to…** for a
folder or an archive. "Move" is a copy, a verify, then an offer to remove the source; it is
never a rename across drives.

**Steps:**

1. Refuse under the [Live block](#the-live-block).
2. Index the source (reuse a manifest whose fingerprints still match).
3. **Stage, as the cache move does.** Reuse the crash-safe pattern of
   `helab/utils/cache_move.py`: a task record in the per-user app folder written before
   anything is touched and after each step (`started` → `copied` → `verified` →
   `catalogued`, then `source_removed` only if the user later confirms removal); the copy
   goes into a sibling staging folder `<dest>/.run_042.helab-moving` holding the marker
   `.helab-move-<id>`, so only a folder carrying this task's marker is ever treated as "the
   copy" and cleaned up; the final step renames it to `run_042` on the same disk. Each file
   is hashed while written and gets its mtime from the manifest. The destination name must
   not exist (no overwrite); a run already there with the same `content_id` counts as done.
4. **Resumable.** The marker file lists the files finished. After a crash, an unmounted share
   or Cancel, **Resume** (or recovery at the next start, as for cache moves) keeps finished
   files after checking their size and mtime, and re-copies only the file in progress. Every
   step is idempotent, so a crash during recovery recovers the same way.
5. **Verify at the destination** by reading every file back and comparing hashes.
   **Limit:** a read straight after writing can be served from the OS or SMB client cache,
   not the disk. Proposed: read back with caching off where the OS allows it (`F_NOCACHE` on
   macOS, unbuffered reads on Windows, `posix_fadvise(DONTNEED)` on Linux), and offer
   **Verify again later** from the catalogue, which a scheduled drive check also does.
6. Record the new copy in the [catalogue](#5--the-multi-drive-catalogue).
7. Only then offer **Remove originals…**, which renames the source to mark it deletable
   ([Safety](#safety)).

Throughput is limited by the slower drive or the network; the task shows the rate and
yields to foreground work like other background I/O (pausable, one transfer at a time by
default).

## 4 · Pointing to archives from other folders

| Option | macOS | Linux | Windows | Over SMB shares | Verdict |
|---|---|---|---|---|---|
| Symbolic link | yes | yes | needs admin or Developer Mode | macOS-made links show to Windows as plain files (inferred); unreliable across OSes | optional extra only |
| Windows `.lnk` shortcut | Finder ignores it | no | yes (Explorer) | yes | no |
| macOS alias | yes | no | no | no | no |
| Junction | no | no | local drives only | no | no |
| **Pointer file** `run_042.helab-link.json` | yes | yes | yes | yes | **default** |

**Proposed: a pointer file**, small JSON beside where the run belongs in the browsing tree:

```json
{"helab": "link", "version": 1, "run_id": "6b0f…", "content_id": "sha256:…",
 "target": {"root": "<archive drive's root uuid>", "relative": "2026/run_042.zip"},
 "hints": ["/Volumes/<drive>/2026/run_042.zip", "N:\\2026\\run_042.zip"]}
```

HeLab resolves the target by root UUID through the existing `roots` table, so drive letters,
mount names and server spellings don't matter. The tree shows the pointer as the run
(a link badge); an unmounted target shows as offline, with the drive's label. When the
catalogue knows several copies, any verified one serves. **Optional:** where the OS allows,
HeLab can also make a symbolic link for other tools (MATLAB), never relied on by HeLab.

## 5 · The multi-drive catalogue

- **Drives are data roots.** Each archive drive (or its archive folder) carries the existing
  `.helab-root` marker (`helab/utils/data_roots.py`), so it keeps its identity across
  machines, mounts, drive letters and server spellings. No second marker or drive ID. Every
  run in the catalogue is keyed as data roots key folders: root UUID plus relative path. An
  archive placed on a drive takes that drive's nearest root; a move changes the root UUID
  and relative path recorded for the copy, never a path string.
- **Per-drive catalogue** `<root>/.helab-archive/catalogue.jsonl`: one line per archive
  added, moved or verified (`run_id`, `content_id`, relative path, format, bytes, packed_at,
  verified_at, result). Append-only, so two PCs adding lines rarely collide; a reader keeps
  the newest line per path. It lives on the drive, so it travels with it.
- **Local index.** HeLab's store keeps a table of every catalogue line it has seen
  (`archive_copies`: run_id, content_id, root UUID, relative path, last seen, last
  verified), so "where does run X live?" answers with drives that aren't mounted, as Work
  Offline already does for saved listings.
- **Window (Proposed):** Window › Archives: runs, their copies per drive, last verified,
  copies with failed checks first; Show in Finder/Explorer, Verify, Copy to….
- **Where lab drives are configured.** HeLabCore holds the mechanism only
  (`archive.destinations`, [settings](#settings-and-fixed-safety-floors)). The lab's list of
  archive destinations, their folder layout (for example `{year}/{run}`) and which PCs
  acquire data belong in a lab pack or the user's Settings, never in this repository.

## 6 · The read layer (archives as folders)

**One virtual file system in the helpers.** The calls in `infra.py` gain a resolver: a path
whose prefix ends in a known archive suffix (`.zip`, `.7z`, `.iso`, …) is split into
(archive file, member path), lexically, with no extra stat. `run_042.zip/d1.txt` then reads
member `d1.txt`; `os.path.join` keeps working because the archive path reads as a folder.
Pointer files resolve to their target first.

```python
class ArchiveBackend(Protocol):           # one per format, registered by suffix and magic bytes
    suffixes: tuple[str, ...]
    random_access: bool                   # False: members must be read in stored order
    def open(self, path: str) -> "OpenArchive": ...

class OpenArchive(Protocol):
    def list(self, folder: str) -> Iterator[Entry]: ...      # name, is_dir, size, mtime_ns
    def open_member(self, name: str) -> BinaryIO: ...        # streamed, never whole in RAM
    def stream(self, names: Iterable[str]) -> Iterator[tuple[str, BinaryIO]]: ...  # stored order
    def close(self) -> None: ...
```

Each helper keeps its open archives for the operation's length (one central-directory read
per archive per helper). Sizes and mtimes come from the manifest when it is present and its
`content_id` matches, otherwise from the archive's own headers (coarser times: such a run's
fingerprints differ from the folder's, so its cache starts fresh).

**Backends (Proposed coverage).** Random access matters for reading one shot (single-shot
plots, Live-like browsing, raw re-conversion of a shot); a whole-run load reads in stored
order and is fine either way, provided the backend streams.

| Format | Backend | Extra needed | Random access | Notes |
|---|---|---|---|---|
| plain folder | `os` | — | yes | as today |
| zip (Store, Deflate, bzip2, LZMA) | stdlib `zipfile` | — | yes | default pack format |
| zip Zstandard | stdlib `zipfile` | Python 3.14 | yes | refused with a message on 3.11–3.13 |
| tar (uncompressed) | stdlib `tarfile` | — | yes after one header scan | the scan is cached per helper |
| tar.gz / .bz2 / .xz | stdlib `tarfile` | — | **no**, stream only | one shot costs reading up to it |
| tar.zst | stdlib (3.14) or `zstandard` (BSD) | package on 3.11–3.13 | no, stream only | |
| single `.gz` / `.bz2` / `.xz` / `.zst` file | stdlib / `zstandard` | as above | whole file | a compressed TXY reads as that file |
| 7z | `py7zr` | bundled dependency (LGPL-2.1, several compiled deps) | non-solid yes; solid no | heartbeat while a solid block decompresses |
| rar | `rarfile` (ISC) | an `unrar`, `unar` or `bsdtar` tool on PATH | non-solid yes; solid no | read only; RAR's own licence forbids making RAR writers |
| ISO 9660 / Joliet / Rock Ridge (UDF partly) | `pycdlib` | bundled dependency (LGPL-2.1, pure Python) | yes (uncompressed) | or mount it with the OS |
| DMG | macOS `hdiutil attach -readonly -nobrowse -noautoopen -mountrandom <tmp> -plist` | macOS only | yes (mounted) | detached after idle; encrypted DMGs refused (HeLab never handles passwords); listed but not readable on Windows and Linux |
| catch-all | `libarchive-c` (BSD) | system libarchive (not on Windows by default) | no, stream only | possible later fallback |

**Packaging.** zip and tar.* need only the standard library. **`py7zr` and `pycdlib` are
regular dependencies** bundled in the frozen app (Tony, 2026-12-21; question 5), imported only
when a 7z or ISO is opened. Both are LGPL-2.1: HeLabCore stays MIT, the README and the app's
About list them with their licence, and the onedir build ships them as separate, replaceable
files, which is the usual way to meet the LGPL (inferred, not legal advice). `zstandard` and
`rarfile` stay optional ([build size](build-size.md)); rar also needs an `unrar`, `unar` or
`bsdtar` tool on each PC (**Open**).

**Behaviour of archived runs in the app:**

- **Immutable.** Every member counts as settled (no settle wait); the archive's own
  (size, mtime) stands in for the folder mtime, so the quick check is one stat.
- **Live is refused** on an archive or pointer ("Archived runs don't change").
- **Other tools (MATLAB)** read archived runs through an OS or third-party mount of the
  archive, accepted as slower (Tony, 2026-12-21; question 1); HeLab keeps no plain-folder
  copy for them.
- **Converting** an archived run writes HeLab's TXY to the cache or temp folder only; "beside"
  is refused (HeLab never writes into an archive).
- **Identity and cache.** A zip run is treated like a folder (Tony, 2026-12-21; question 2).
  The archive's key is its own data-root key (`root://<drive uuid>/2026/run_042.zip`). When its
  manifest's `origin` and fingerprints match a run HeLab has cached, HeLab reuses that cached
  data automatically, with no prompt, as an alias of the original key, after the usual sampled
  check (Settings › General › Check of cached data): the sampled shots' (size, mtime) from the
  manifest must equal the cache's fingerprints, and those members are read and their SHA-256
  compared with the manifest. Any mismatch falls back to loading the archive in full.
- **Other tools (MATLAB)** read archived runs through an OS or third-party mount of the
  archive, accepted as slower (Tony, 2026-12-21; question 1); HeLab keeps no plain-folder
  copy for them.
- **Converting** an archived run writes HeLab's TXY to the cache or temp folder only; "beside"
  is refused (HeLab never writes into an archive).
- **Identity and cache.** The archive's key is its own data-root key
  (`root://<drive uuid>/2026/run_042.zip`). When its manifest's `origin` and fingerprints
  match a run HeLab has cached, it can reuse that cached data as an alias of the original
  key (**Open**: automatically, or after the usual "same folder?" question).
- **Errors** (CRC mismatch, truncated archive, missing tool) show on the folder's line like a
  failed check, with the member named; the copy is marked bad in the catalogue.

## 7 · Cloud copies (future direction, not planned)

Tony (2026-12-21, voice call): once a run is packed, push it to the cloud, linked so nothing
is duplicated and so it is provably the same data.

- **A cold, offsite tier** beside the archive drives, never the place HeLab reads from day to
  day. Candidates: a private Hugging Face dataset (CI already reads its test data from one),
  and Zenodo for published runs, which gives each a DOI.
- **Same identity everywhere.** The catalogue maps each `content_id` to all its copies: drive
  copies as root UUID plus relative path, cloud copies as a URL. An upload is skipped when
  that `content_id` already exists there.
- **Proof of sameness.** Any copy, local or cloud, is checked by re-hashing its files against
  the manifest, never by trusting its name or size. Per-file (so per-shot) hashes also show
  partial matches: which shots two copies share, and which differ.
- **Open:** storage quota and cost on each service, the lab's upload bandwidth (a 50 GB run at
  100 Mbit/s up takes about an hour, inferred), and ANU's rules for unpublished data on
  third-party hosts.

## The Live block

**Tony's rules (2026-12-21):** packing and moving a folder Live is following is refused, not
warned; **nothing is ever packed automatically**, every pack is started by the user; and a
folder changed recently gets a warning, not a refusal (question 4). Checks, all at the start
and again just before the final rename:

1. **Refused:** Live is on, in any tab, for the folder, a folder inside it or a folder
   containing it.
2. **Refused:** an in-app conversion or auto-convert targets the folder or writes beside it.
3. **Warned, then the user decides:** a file in it changed within the warning window
   (`archive.recent_change_warning`, default 10 minutes), or has
   an mtime ahead of this PC's clock. This hints at acquisition or a headless
   `helab convert --watch` on another PC, which this HeLab can't see. The dialog names the
   newest file and its age, with Pack anyway and Cancel.
4. **Aborted:** step 4 of a pack (the source re-listed unchanged) and the same check at the
   end of a copy. A folder that changed while being packed would give an archive that
   matches neither state, so this stays a hard stop even after Pack anyway.

While a pack or move of a folder runs, Live can't be turned on for it ("Packing in
progress: cancel it first"). The message on refusal says which check failed and what to do
("Turn Live off for run_042 in tab 2 first").

## Settings and fixed safety floors

Tony (2026-12-21): HeLabCore's configuration should be as adaptable as possible, and values
specific to one lab don't belong in HeLabCore. So every choice above is a setting with a
neutral default, shown in Settings › Archives; a lab pack
([optional packs](lab-packs/03-optional-packs.md)) may preset any of them, for example its
archive drives or another number of copies before removal.

| Setting | HeLabCore default |
|---|---|
| `archive.destinations` (archive drives, by data root) and folder layout | none: Browse… only |
| `archive.copies_before_removal` | 2, besides the original (Tony, 2026-12-21; never fewer than 1) |
| `archive.recent_change_warning` | 10 minutes (0 turns the warning off) |
| `archive.deletable_suffix` | ` (deletable)` |
| `archive.pack_format`, compression | zip, Deflate |
| `archive.backends` (optional formats: zstd, rar) | those installed (rar: question 5) |
| `results.shared_location` ([large runs](large-runs.md)) | HeLab's own cache folder |
| `archive.cloud` ([cloud copies](#7--cloud-copies-future-direction-not-planned)) | off (question 6) |

A suffix must change the name and contain no path separator; destinations must be data roots.

**Fixed floors, which no setting or pack can turn off:**

- Packing and moving are refused while Live or a conversion uses the folder.
- Nothing is packed, moved or deleted automatically; each is started by the user.
- Removing originals needs at least one verified copy, renames rather than deletes, and asks
  for the typed folder name; deletion is a separate later step with its own confirmation.
- Every pack and copy is verified by reading back before it counts; nothing is overwritten;
  the source is only read while it is packed or copied.
- An in-memory analysis estimated above the hard stop (default 75 % of physical RAM, never set
  above 90 %) can't start
  ([large runs](large-runs.md#3--capability-flag-on-every-analysis)), so it never swaps onto
  the SSD.

## Safety

- **Nothing is ever deleted without the user's explicit confirmation**, and never by a pack,
  copy or verify. Removing originals is a separate action, **Remove originals…**, offered
  only when:
  - the run has the configured number of verified copies (`archive.copies_before_removal`,
    2 besides the original by default, never fewer than 1; a lab pack may ask for another
    number; question 3). With
    fewer, the action is refused and says how many verified copies exist and where;
  - the source still matches the manifest file by file (re-listed and re-stat'ed at that
    moment; any difference refuses);
  - the Live block passes.
  The dialog lists the folder, file count and bytes, and where the verified copies are; the
  user types the folder's name to confirm. **It renames, it doesn't delete** (Tony,
  2026-12-21; question 3): `run_042` becomes `run_042 (deletable)` (the suffix is
  `archive.deletable_suffix`; Tony's wording, " (deletable)", is the default), on local disks and shares alike, in one rename on the same disk.
  If that name is taken, HeLab stops and says so; it never overwrites. HeLab stops showing it as a run (a
  "deletable" badge, no loads or scans), and the catalogue records it. Deleting it is a later,
  separate step: a **Delete deletable folders…** list with its own typed confirmation, which
  re-checks the required verified copies first, or the user's own file manager. Nothing is ever
  deleted on a schedule.
- **No overwrites.** Every write is exclusive create into a staging name
  (`.<name>.helab-moving`, as cache moves use) and a rename after verification. Cancel and
  recovery remove only staging that carries this task's own `.helab-move-<id>` marker.
- **The source is read only** during pack and copy (no manifest written into it by default).
- **Writes need access.** Without write permission at a destination, the task stops before
  writing and says so.
- **Work Offline** refuses all of these (source I/O).
- **Tests never touch real data** (AGENTS.md): every test builds its folders and archives
  in the temp folder; DMG tests run only on macOS runners with a generated image, or are
  skipped.

## Integrity

- At pack and copy: SHA-256 per file, read back and compared (above).
- On every read: zip's CRC-32 (and 7z's, rar's) for free; a mismatch fails that shot's
  read like a damaged file, never silently.
- **Verify** (right-click, the Archives window, or a whole drive): re-reads every member at a
  capped rate in the background and records the result in the drive's catalogue.
- Proposed advice in the manual: keep two verified copies on different drives; a single
  drive's bit rot is detected, not repaired. Parity files (PAR2) are out of scope.

## Performance for large TXY sets

- Whole-run loads read members in stored order through one open archive: no per-file
  opens over the network, fewer bytes when compressed.
- Index and pack stream files in blocks (for example 1 MiB): memory stays flat whatever the
  run's size.
- The existing per-file read timeouts (15/20/30 s) need heartbeats from inside a backend's
  decompression (solid 7z, compressed tar), as the converter's `_Ticker` does today.
- Packing and verifying use one background slot and yield to foreground listings and loads
  like other background I/O.
- Runs larger than RAM are a separate problem with its own plan: [large runs](large-runs.md).

## Staged plan (each stage needs Tony's go)

0. **This design.** Then measure on one real run (Tony's hardware): compression ratio, pack
   time, and a whole-run load from folder vs zip, on a local disk and on a share.
1. **Read zip as a folder.** The resolver in `infra.py`, the zip backend, the tree showing
   archives as folders, loads and scans from them, Live and convert-beside refused. No
   writing anywhere.
2. **Index and Pack into zip in the app**, with the Live block, verification and the
   Activity window task.
3. **Copy / Move to…** with staged, resumable copies, destination verify, the catalogue, pointer files and
   the Archives window; **Remove originals…** last, with its confirmations.
4. **More read backends**: tar.*, single compressed files, ISO, 7z, rar, DMG (macOS), as
   optional extras.
5. **Large runs** ([plan](large-runs.md)), which archives make more likely but don't depend on.

## Questions for Tony

1. ~~Do the lab's MATLAB scripts still need to read archived runs as plain folders?~~
   **Answered (Tony, 2026-12-21):** no plain-folder copies are required. MATLAB reads an
   archive through a mount: ISO natively on Windows and macOS, DMG natively on macOS, zip and
   7z through a third-party mount tool. Tony accepts that this is slower. "Extract to…"
   stays an optional convenience, not a requirement.
2. ~~Should an archived run share its original's cached data automatically?~~
   **Answered (Tony, 2026-12-21):** yes. A zip is treated like a folder: HeLab spot-checks a
   sample of shots against the manifest and the cache, then uses the cache, with no prompt.
3. ~~Removing originals: rename or delete, and how many copies first?~~ **Answered (Tony,
   2026-12-21):** two verified copies first (the number is a setting), then rename the folder to mark it deletable
   (`run_042 (deletable)`); deletion happens later, separately.
4. ~~The quiet time before packing~~ **Answered (Tony, 2026-12-21):** no automatic packing;
   a change within the last 10 minutes gives a warning, not a refusal.
5. ~~Bundle `py7zr` and `pycdlib`?~~ **Answered (Tony, 2026-12-21):** yes, as regular
   dependencies with an LGPL note. Still open: support rar, which needs an `unrar` tool
   installed on each PC?
6. Cloud copies, later: which service, what quota and cost, and do ANU's data rules allow
   unpublished runs on a third-party host?

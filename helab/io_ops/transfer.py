"""Copying a run folder, checked file by file (``archive_copy``; ``roadmaps/archives.md`` §3).

``check`` (``archive_check``) looks at the source and the destination and changes nothing. ``run`` starts a copy or goes on with
one: a copy is safe to stop at any moment (Cancel kills this process), so a crash, an unplugged drive, a full disk and
Cancel all leave the same thing, a record and an unfinished copy that ``run`` resumes or ``discard`` deletes.

1. The record is written to the app folder (``helab.archive.records``) before anything else.
2. Files are copied into ``.<name>.helab-moving`` beside the destination, a folder this task creates and marks
   with ``.helab-move-<id>``. Only a folder with this task's own mark is ever resumed, renamed or deleted. Each
   file is hashed as it is read, sent to the disk, given its source's date and only then noted in the mark, so an
   unfinished file is copied again.
3. Every file is read back from the destination's disk (``helab.archive.diskio``) and its SHA-256 compared.
4. The source is listed again: any file added, removed or changed since stops the task.
5. The copy takes its name, which must still be free. Nothing is ever overwritten.

The source is only read. Links aren't followed or copied: a folder holding one is refused, since a copy without it
wouldn't be the same folder. Every call on the source or destination is guarded and traced as the other helpers' are.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import os
import shutil
import stat
import time
from typing import Any, Callable, Collection, Iterator, Mapping, NoReturn

from helab.archive import diskio, manifest as manifests, records
from helab.archive.manifest import FileEntry, Manifest, same_name, system_file
from helab.archive.records import Record
from helab.io_ops import archives, fingerprints
from helab.io_ops.events import TransferCheckedEvent, TransferPhase
from helab.io_ops.infra import Emit, Heartbeat, _entry_stat, _guard, _lstat, _read_gate, _scandir, _trace, _traced_error, emit
from helab.utils import file_kinds
from helab.utils.data_roots import MARKER_NAME
from helab.utils.number_format import byte_size
from helab.utils.time_format import duration

BLOCK = 1024 * 1024
PROGRESS_SECONDS = 0.25
# A drive that keeps dates more coarsely (FAT and exFAT keep 2 s) is fine and said; one that doesn't keep them
# isn't, since a raw file's date is its shot's time.
DATE_TOLERANCE_NS = 2_000_000_000
# How far off a copy's dates may be for it to stand in for the original: NTFS keeps 0.1 µs and exFAT 10 ms, FAT32 2 s.
DATE_CLOSE_NS = 100_000_000
Crash = Callable[[str], None]


def _no_crash(point: str) -> None:
    pass


class TransferError(Exception):
    """Why a copy stopped, in plain words for the user. The unfinished copy stays, to be resumed."""


@dataclass(frozen=True)
class Found:
    """A source file as listed: its path inside the folder (``/`` between names), size and date."""
    name: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class Listing:
    files: tuple[Found, ...]
    folders: tuple[tuple[str, int], ...]  # Subfolders and their dates, parents first.
    skipped: tuple[str, ...]  # System files.
    mtime_ns: int  # The folder's own date.

    @property
    def bytes(self) -> int:
        return sum(file.size for file in self.files)

    def contents(self) -> tuple[tuple[Found, ...], tuple[str, ...]]:
        """What must be the same when it is listed again (a system file or a folder's date may change)."""
        return self.files, tuple(name for name, _ in self.folders)


def staging_path(target: str) -> str:
    """Where a copy is made: beside its destination, so taking its name is one rename on that disk."""
    parent, name = os.path.split(os.path.normpath(target))
    return os.path.join(parent, f".{name}.helab-moving")


def mark_name(task: str) -> str:
    return f".helab-move-{task}"


def _make_staging(staging: str, task: str, crash: Crash) -> None:
    """Make this task's staging folder with its mark already in it: under a name only this task uses (the mark's own),
    then renamed. So a stop at any point leaves either nothing or a folder this task knows as its own."""
    making = os.path.join(os.path.dirname(staging), mark_name(task))
    _drop_making(staging, task)
    os.mkdir(making)
    crash("making")
    with open(os.path.join(making, mark_name(task)), "x", encoding="utf-8"):
        pass
    crash("marked")
    diskio.rename_new(making, staging)


def _drop_making(staging: str, task: str) -> None:
    """Remove what a stop in ``_make_staging`` left: a folder with this task's name, holding at most its empty mark."""
    making = os.path.join(os.path.dirname(staging), mark_name(task))
    _guard(making)
    if not os.path.lexists(making):
        return
    try:
        os.remove(os.path.join(making, mark_name(task)))
    except FileNotFoundError:
        pass
    os.rmdir(making)


def owned(path: str, task: str) -> bool:
    """Whether ``path`` is a real folder (not a link) holding this task's mark."""
    _guard(path)
    try:
        return (stat.S_ISDIR(os.lstat(path).st_mode)
                and stat.S_ISREG(os.lstat(os.path.join(path, mark_name(task))).st_mode))
    except OSError:
        return False


def _reason(exc: OSError) -> str:
    return exc.strerror or str(exc) or type(exc).__name__


def _failed(what: str, exc: OSError) -> NoReturn:
    if exc.errno == errno.EFBIG or getattr(exc, "winerror", None) == 223:
        raise TransferError(f"{what}: this drive can't hold a file that large (FAT32 stops at 4 GB). Discard what was "
                            "made and choose another drive.") from exc
    if exc.errno in (errno.ENOSPC, errno.EDQUOT) or getattr(exc, "winerror", None) in (39, 112):
        raise TransferError("The destination is full. Make room there, then Resume; or discard the unfinished "
                            "copy.") from exc
    raise TransferError(f"{what}: {_reason(exc)}. If a drive or share went away, connect it again, then Resume.") from exc


def _is_link(entry: os.DirEntry[str]) -> bool:
    if entry.is_symlink():
        return True
    junction = getattr(entry, "is_junction", None)  # (Python 3.12.)
    return bool(junction is not None and junction())


def _order(name: str) -> tuple[str, str, int, str]:
    """Shot order within each kind of file, so that a run's copy lies on the disk as it is read."""
    folder, _, base = name.rpartition("/")
    matched = file_kinds.match(base)
    return (folder, matched[0].name, matched[1], base) if matched else (folder, "~", 0, base)


def kind_of(name: str) -> str:
    """A file's kind by its own name, in subfolders too: ``raw``, ``txy``, ``helab_txy`` or ``other``."""
    matched = file_kinds.match(name.rpartition("/")[2])
    return matched[0].name if matched else "other"


def list_run(source: str, beat: Callable[[int], None], reason: str) -> Listing:
    """Everything in ``source``, its subfolders included. Raises for a link or anything but files and folders."""
    files: list[Found] = []
    folders: list[tuple[str, int]] = []
    skipped: list[str] = []
    if archives.find(source) is not None:
        raise TransferError(f"{source} is in a zip file, which HeLab reads but doesn't copy yet.")
    top = _lstat(source, reason)
    if not stat.S_ISDIR(top.st_mode):
        raise TransferError(f"{source} isn't a folder" + (" but a link to one" if stat.S_ISLNK(top.st_mode) else ""))
    waiting = [("", source)]
    while waiting:
        prefix, folder = waiting.pop()
        with _scandir(folder, reason) as entries:
            for entry in entries:
                beat(1)
                name = prefix + entry.name
                if _is_link(entry):
                    raise TransferError(f"{name} is a link. HeLab copies files and folders only, and a copy without it "
                                        "wouldn't be the same folder.")
                info = _entry_stat(entry, reason, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    folders.append((name, info.st_mtime_ns))
                    waiting.append((name + "/", entry.path))
                elif not stat.S_ISREG(info.st_mode):
                    raise TransferError(f"{name} is neither a file nor a folder.")
                elif system_file(entry.name):
                    skipped.append(name)
                else:
                    files.append(Found(name, info.st_size, info.st_mtime_ns))
    return Listing(tuple(sorted(files, key=lambda file: _order(file.name))), tuple(sorted(folders)),
                   tuple(sorted(skipped)), top.st_mtime_ns)


def still_written(files: tuple[Found, ...], now: float) -> Found | None:
    """A file changed within the settle time, or dated in the future (``fingerprints._settled``: HeLab never reads
    those), or None."""
    if fingerprints.SETTLE_SECONDS <= 0:
        return None
    return next((file for file in files if now - file.mtime_ns / 1e9 < fingerprints.SETTLE_SECONDS), None)


def _writing(file: Found, now: float, then: str) -> str:
    """Why ``file`` (``still_written``) can't be read yet, and what to do ``then``."""
    if (ahead := file.mtime_ns / 1e9 - now) > 1:
        return (f"{file.name} is dated {duration(ahead)} ahead of this computer's clock, so HeLab can't tell whether it is "
                f"still being written. Set the clock that is wrong, or wait until that time has passed. {then} then.")
    return f"{file.name} is still being written. {then} once nothing writes to the folder."


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def place_problem(source: str, target: str) -> str:
    """Why ``source`` can't be copied to ``target`` ("" if it can), in plain words; nothing is written."""
    parent, name = os.path.split(os.path.normpath(target))
    if not os.path.isabs(target) or not name:
        return "Choose a full folder path."
    if os.path.normpath(target) != target:  # (``../x`` or ``x/``: not the folder the name reads as.)
        return "Give the new folder a name without / or .., and choose the folder it goes into separately."
    if name != name.strip() or name.endswith(".") or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in name):
        return f"“{name}” isn't a folder name every computer accepts."
    _guard(parent)
    if not os.path.isdir(parent):
        return f"{parent} isn't there. Choose a folder that exists."
    if _inside(parent, source):
        return "The copy can't go inside the folder it copies."
    if os.path.lexists(target):
        return f"“{name}” already exists there. HeLab never replaces or merges folders: choose another name or place."
    return ""


def _space_problem(parent: str, needed: int) -> tuple[int | None, str]:
    try:
        free = shutil.disk_usage(parent).free
    except OSError:
        return None, ""  # (Some shares don't say: the copy then stops if it fills up.)
    if free < needed:
        return free, f"Not enough space there: {byte_size(needed, 'disk')} needed, {byte_size(free, 'disk')} free."
    return free, ""


def check(source: str, target: str, send: Emit = emit, compression: str = "", kinds: Collection[str] | None = None) -> None:
    """What a copy of ``source`` to ``target`` would be, and why it can't be (``problem``). ``compression``: a pack
    with it instead, whose size isn't known before (its space is only checked for a store), of these ``kinds`` of files."""
    beat = Heartbeat(send, "archive check")
    now = time.time()
    problem = place_problem(source, target)
    free: int | None = None
    listing: Listing | None = None
    try:
        listing = list_run(source, beat, "copy: check")
    except TransferError as exc:
        problem = problem or str(exc)
    if listing is not None and not problem:
        taken = [file for file in listing.files if kinds is None or kind_of(file.name) in kinds]
        free, problem = _space_problem(os.path.dirname(os.path.normpath(target)),
                                       0 if compression and compression != "store" else sum(file.size for file in taken))
        if not problem and not listing.files:
            problem = "The folder has no files to copy."
        if not problem and compression:
            from helab.io_ops import packing
            problem = packing.name_problem(Listing(tuple(taken), listing.folders, (), 0))
        if not problem and (busy := still_written(tuple(taken), now)) is not None:
            problem = _writing(busy, now, "Try again")
        if not problem and not _writable(os.path.dirname(os.path.normpath(target))):
            problem = "HeLab can't write there."
    newest = max(listing.files, key=lambda file: file.mtime_ns) if listing is not None and listing.files else None
    counts: dict[str, list[int]] = {}
    for file in listing.files if listing is not None else ():
        entry = counts.setdefault(kind_of(file.name), [0, 0])
        entry[0], entry[1] = entry[0] + 1, entry[1] + file.size
    event: TransferCheckedEvent = {
        "kind": "transfer_checked", "source": source, "target": target, "problem": problem, "free": free,
        "files": len(listing.files) if listing else 0, "bytes": listing.bytes if listing else 0,
        "folders": len(listing.folders) if listing else 0, "skipped": len(listing.skipped) if listing else 0,
        "newest": newest.name if newest else "", "newest_age": now - newest.mtime_ns / 1e9 if newest else None, "kinds": counts,
        "root": not problem and _in_root(os.path.dirname(os.path.normpath(target)))}
    send(event)


def _in_root(folder: str) -> bool:
    """Whether ``folder`` is in a data root: a ``.helab-root`` in it or above it (looked for, not read)."""
    while True:
        marker = os.path.join(folder, MARKER_NAME)
        _guard(marker)
        if os.path.isfile(marker):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def _writable(parent: str) -> bool:
    """Whether a file can be made in ``parent``: one is, with a name of HeLab's own, and removed at once."""
    probe = os.path.join(parent, f".helab-probe-{os.getpid()}")
    _guard(probe)
    try:
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        os.remove(probe)
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class Copied:
    """A file in the unfinished copy, as its mark notes it."""
    entry: FileEntry
    kept_ns: int  # Its date there, as that drive keeps it.


class Mark:
    """The unfinished copy's mark: this task's, with one JSON line for each finished file."""

    def __init__(self, staging: str, task: str) -> None:
        self.path = os.path.join(staging, mark_name(task))
        self.copied: dict[str, Copied] = {}
        with open(self.path, encoding="utf-8") as stream:
            for line in stream:
                try:
                    name, size, mtime_ns, sha256, kept_ns = json.loads(line)
                    if sha256 is None:
                        self.copied.pop(name, None)
                    else:
                        self.copied[name] = Copied(FileEntry(name, size, mtime_ns, sha256), kept_ns)
                except (ValueError, TypeError):
                    continue  # (A line a crash cut short: that file is copied again.)
        self._stream = open(self.path, "a", encoding="utf-8", newline="\n")
        self._stream.write("\n")  # (Never continues a line cut short.)

    def _line(self, *values: object) -> None:
        self._stream.write(json.dumps(values) + "\n")
        self._stream.flush()

    def add(self, copied: Copied) -> None:
        self.copied[copied.entry.name] = copied
        entry = copied.entry
        self._line(entry.name, entry.size, entry.mtime_ns, entry.sha256, copied.kept_ns)

    def drop(self, name: str) -> None:
        if self.copied.pop(name, None) is not None:
            self._line(name, 0, 0, None, 0)

    def close(self) -> None:
        self._stream.close()


class Progress:
    """Sends ``transfer_progress`` a few times a second."""

    def __init__(self, record: Record, send: Emit, files: int, size: int) -> None:
        self.record, self.send, self.files, self.size = record, send, files, size
        self.beat = Heartbeat(send, "copy")
        self.phase: TransferPhase = "copy"
        self.done_files = self.done_bytes = 0
        self.name = ""
        self._last = 0.0

    def start(self, phase: TransferPhase, files: int = 0, size: int = 0) -> None:
        self.phase, self.done_files, self.done_bytes = phase, files, size
        self.tell(force=True)

    def block(self, size: int) -> None:
        self.done_bytes += size
        self.beat(0)
        self.tell()

    def file(self, name: str) -> None:
        self.name = name
        self.beat(0)

    def finished(self) -> None:
        self.done_files += 1
        self.tell()

    def tell(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last >= PROGRESS_SECONDS:
            self._last = now
            self.send({"kind": "transfer_progress", "id": self.record.id, "phase": self.phase,
                       "files": self.done_files, "total_files": self.files, "bytes": self.done_bytes,
                       "total_bytes": self.size, "name": self.name})


def _join(folder: str, name: str) -> str:
    return os.path.join(folder, *name.split("/"))


def source_blocks(source: str, file: Found, reason: str) -> Iterator[bytes]:
    """The file's bytes in blocks. Raises when it isn't the one listed, before, while or after it is read."""
    origin = _join(source, file.name)
    changed = TransferError(f"{file.name} changed while it was read. Resume reads it again once nothing writes to the "
                            "folder.")
    _guard(origin)
    _read_gate(origin)
    try:
        with open(origin, "rb") as reader:
            before = os.fstat(reader.fileno())
            if (before.st_size, before.st_mtime_ns) != (file.size, file.mtime_ns):
                raise changed
            read = 0
            while block := reader.read(BLOCK):
                read += len(block)
                if read > file.size:
                    raise changed  # (Growing: never followed to an end that may not come.)
                yield block
            after = os.fstat(reader.fileno())
            if (after.st_size, after.st_mtime_ns, read) != (file.size, file.mtime_ns, file.size):
                raise changed
    except OSError as exc:
        _traced_error("read", origin, reason, exc)
        _failed(f"{file.name} couldn't be read", exc)
    _trace("read", origin, reason, bytes=file.size)


def _copy_file(source: str, staging: str, file: Found, progress: Progress) -> Copied:
    """One file, hashed as it is read, written to the disk with its source's date."""
    copy = _join(staging, file.name)
    digest = hashlib.sha256()
    _guard(copy)
    blocks = source_blocks(source, file, "copy: file")
    block = next(blocks, b"")  # (First, so a file that can't be read leaves nothing there.)
    try:
        writer = open(copy, "xb")
    except OSError as exc:
        _failed(f"{file.name} couldn't be made there", exc)
    with writer:
        diskio.no_cache(writer.fileno())
        while block:
            digest.update(block)
            try:
                writer.write(block)
            except OSError as exc:
                _failed(f"{file.name} couldn't be written", exc)
            progress.block(len(block))
            block = next(blocks, b"")
        try:
            diskio.written(writer)
        except OSError as exc:
            _failed(f"{file.name} couldn't be written", exc)
    try:
        kept = _set_date(copy, file.mtime_ns)
    except OSError as exc:
        _failed(f"{file.name}'s date couldn't be set", exc)
    if abs(kept - file.mtime_ns) > DATE_TOLERANCE_NS:
        raise TransferError("This destination doesn't keep files' dates, and a raw file's date is when its shot was "
                            "taken. Choose another drive.")
    return Copied(FileEntry(file.name, file.size, file.mtime_ns, digest.hexdigest()), kept)


def _set_date(path: str, mtime_ns: int) -> int:
    """Give ``path`` its source's date; the date the drive kept."""
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return os.stat(path).st_mtime_ns


def _set_folder_date(path: str, mtime_ns: int) -> None:
    try:
        os.utime(path, ns=(mtime_ns, mtime_ns))
    except OSError:
        pass  # (A folder's date carries nothing HeLab relies on.)


def _still_there(staging: str, copied: Copied) -> bool:
    try:
        info = os.lstat(_join(staging, copied.entry.name))
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode)
            and (info.st_size, info.st_mtime_ns) == (copied.entry.size, copied.kept_ns))


def _tidy(staging: str, mark: str, listing: Listing, files: Collection[str]) -> None:
    """Take everything but the finished ``files`` and the source's folders out of this task's own unfinished copy. Names
    compare as ``same_name`` does: a macOS drive (HFS+) spells an accent its own way."""
    files, folders = {same_name(name) for name in files}, {same_name(name) for name, _ in listing.folders}
    for folder, names, found in os.walk(staging, topdown=False):
        prefix = os.path.relpath(folder, staging).replace(os.sep, "/")
        prefix = "" if prefix == "." else prefix + "/"
        for name in found:
            if same_name(prefix + name) not in files and (prefix or name != mark):
                os.remove(os.path.join(folder, name))
        for name in names:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                os.remove(path)  # (Not made by HeLab: the link goes, never what it points to.)
            elif same_name(prefix + name) not in folders:
                os.rmdir(path)


def _names_lost(staging: str, listing: Listing) -> str:
    """A source file or folder the copy doesn't have as its own ("" if none): a drive that ignores capitals keeps one of
    ``A.txt`` and ``a.txt``, which reading back by name wouldn't notice."""
    found: list[str] = []
    for folder, folders, names in os.walk(staging):
        prefix = os.path.relpath(folder, staging).replace(os.sep, "/")
        found += [same_name(name if prefix == "." else f"{prefix}/{name}")
                  for name in (*names, *(f"{name}/" for name in folders))]
    wanted = [same_name(name) for name in (*(file.name for file in listing.files),
                                           *(f"{name}/" for name, _ in listing.folders))]
    lost = sorted(set(wanted) - set(found))
    twice = sorted(name for name in set(wanted) if wanted.count(name) > 1) if len(set(wanted)) < len(wanted) else []
    return (lost + twice)[0] if lost or twice else ""


def _same_there(name: str) -> TransferError:
    return TransferError(f"The destination can't hold {name} beside another name it takes for the same (it "
                         "ignores capitals or accents). Choose another drive.")


def read_back(folder: str, entry: FileEntry, progress: Progress) -> tuple[bool, bool]:
    """Whether ``entry``'s file in ``folder`` holds its bytes, and whether the disk itself was asked."""
    path = _join(folder, entry.name)
    _guard(path)
    digest = hashlib.sha256()
    size = 0
    with diskio.DiskFile(path) as stream:
        while block := stream.read(diskio.BLOCK):
            digest.update(block)
            size += len(block)
            progress.block(len(block))
        uncached = stream.uncached
    return (size, digest.hexdigest()) == (entry.size, entry.sha256), uncached


def _send_state(record: Record, send: Emit) -> None:
    send({"kind": "transfer_state", "record": asdict(record)})


def run(record: Record, app_dir: str, send: Emit = emit, crash: Crash = _no_crash) -> Record:
    """Start or go on with ``record``'s copy (the module docstring); the record as it ends. Raises
    ``TransferError`` when it stops, its reason saved in the record."""
    if not record.unfinished:
        raise ValueError("This copy has already ended")
    _guard(record.source)
    _guard(record.target)
    record = records.save(app_dir, record, error="")
    _send_state(record, send)
    crash("started")
    try:
        if record.kind == "pack":
            from helab.io_ops import packing
            return packing.pack(record, app_dir, send, crash)
        return _run(record, app_dir, send, crash)
    except (TransferError, OSError) as exc:
        reason = str(exc) if isinstance(exc, TransferError) else (
            f"{_reason(exc)}. If a drive or share went away, connect it again, then Resume.")
        record = records.save(app_dir, records.load(app_dir, record.id), error=reason)
        _send_state(record, send)
        raise TransferError(reason) from exc


def _run(record: Record, app_dir: str, send: Emit, crash: Crash) -> Record:
    from helab._version import __version__
    source, target = record.source, record.target
    staging = staging_path(target)

    def step(**changes: Any) -> None:
        nonlocal record
        record = records.save(app_dir, record, **changes)
        _send_state(record, send)

    if record.step == "verified" and owned(target, record.id):
        return _placed(record, app_dir, send)  # (It stopped between the rename and its record.)
    beat = Heartbeat(send, "copy: listing")
    listing = list_run(source, beat, "copy: listing")
    if not listing.files:
        raise TransferError("The folder has no files to copy.")
    if (busy := still_written(listing.files, now := time.time())) is not None:
        raise TransferError(_writing(busy, now, "Resume"))
    if problem := place_problem(source, target):
        raise TransferError(problem)
    if not os.path.lexists(staging):
        _make_staging(staging, record.id, crash)
    elif not owned(staging, record.id):
        raise TransferError(f"Another unfinished copy is in the way ({staging}). Finish or discard it first.")
    crash("staging")
    mark = Mark(staging, record.id)
    try:
        kept = {file.name for file in listing.files
                if (copied := mark.copied.get(file.name)) is not None
                and (copied.entry.size, copied.entry.mtime_ns) == (file.size, file.mtime_ns)
                and _still_there(staging, copied)}
        # What is copied again, or gone from the source, goes first: it may be where a folder is now, and its space counts.
        _tidy(staging, mark_name(record.id), listing, kept)
        for name, _ in listing.folders:
            os.makedirs(_join(staging, name), exist_ok=True)
        held = sum(file.size for file in listing.files if file.name in kept)
        _, problem = _space_problem(os.path.dirname(staging), listing.bytes - held)
        if problem:
            raise TransferError(problem)
        step(step="started", files=len(listing.files), bytes=listing.bytes, skipped=len(listing.skipped))
        progress = Progress(record, send, len(listing.files), listing.bytes)
        progress.start("copy", len(kept), held)
        for file in listing.files:
            if file.name in kept:
                continue
            progress.file(file.name)
            mark.drop(file.name)
            if os.path.lexists(_join(staging, file.name)):
                raise _same_there(file.name)  # (``_tidy`` left finished files only: this is another one's copy.)
            mark.add(_copy_file(source, staging, file, progress))
            progress.finished()
            crash("file")
        step(step="copied")
        crash("copied")
        if lost := _names_lost(staging, listing):  # (Before reading back, which would blame the drive.)
            raise _same_there(lost)

        progress.start("verify")
        from_disk = True
        for file in listing.files:
            progress.file(file.name)
            matches, uncached = read_back(staging, mark.copied[file.name].entry, progress)
            from_disk = from_disk and uncached
            if not matches:
                mark.drop(file.name)
                raise TransferError(f"{file.name} read back from the copy isn't what was written. The original is "
                                    "untouched. Resume copies it again; if it happens again, don't trust that drive.")
            progress.finished()
        crash("read back")
        if list_run(source, beat, "copy: listing again").contents() != listing.contents():
            raise TransferError("The folder changed while it was copied. Resume copies what changed.")
        entries = tuple(mark.copied[file.name].entry for file in listing.files)
        off = max((abs(mark.copied[file.name].kept_ns - file.mtime_ns) for file in listing.files), default=0)
    finally:
        mark.close()
    manifest = Manifest(record.id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), __version__,
                        os.path.basename(os.path.normpath(source)), tuple(sorted(entries, key=lambda e: e.name)),
                        tuple(name for name, _ in listing.folders))
    records.save_manifest(app_dir, record.id, manifest)
    step(step="verified", content_id=manifest.content_id, verified_at=time.time(), from_disk=from_disk,
         dates_exact=not off, dates_coarse=off > DATE_CLOSE_NS)
    crash("verified")
    for name, mtime_ns in reversed(listing.folders):
        _set_folder_date(_join(staging, name), mtime_ns)
    if os.path.lexists(target):
        raise _taken(target)
    try:
        diskio.rename_new(staging, target)
    except FileExistsError:
        raise _taken(target) from None
    except OSError as exc:
        _failed("The finished copy couldn't take its name", exc)
    crash("renamed")
    record = _placed(record, app_dir, send)
    _set_folder_date(target, listing.mtime_ns)
    return record


def _taken(target: str) -> TransferError:
    return TransferError(f"“{os.path.basename(target)}” was made there meanwhile. The copy is complete and "
                         "checked, and takes that name once it is free (Resume).")


def _placed(record: Record, app_dir: str, send: Emit) -> Record:
    record = records.save(app_dir, record, step="placed", error="")
    try:
        os.remove(os.path.join(record.target, mark_name(record.id)))
    except OSError:
        pass  # (A small file of HeLab's own left in the copy: harmless.)
    _send_state(record, send)
    return record


def discard(record: Record, app_dir: str, send: Emit = emit) -> Record:
    """Delete an unfinished copy (this task's own staging folder only) at the user's word. The source isn't
    touched, nor a finished copy."""
    if not record.unfinished:
        raise ValueError("Only an unfinished copy can be discarded")
    staging = staging_path(record.target)
    from helab.io_ops import packing
    if record.kind == "pack":
        complete = packing.gone_from(record)
    else:
        complete = owned(record.target, record.id)
    if complete:
        raise TransferError(f"The {'zip' if record.kind == 'pack' else 'copy'} is already complete: Resume finishes its "
                            "record.")
    if owned(staging, record.id):
        beat = Heartbeat(send, "copy: discarding")
        mark = os.path.join(staging, mark_name(record.id))
        if record.kind == "pack":
            packing.unclaim(record)
        for folder, names, files in os.walk(staging, topdown=False):
            for name in files:
                beat(1)
                if os.path.join(folder, name) != mark:
                    os.remove(os.path.join(folder, name))
            for name in names:
                path = os.path.join(folder, name)
                os.remove(path) if os.path.islink(path) else os.rmdir(path)
        os.remove(mark)  # (Last, so a discard that stops can go on.)
        os.rmdir(staging)
    elif not os.path.isdir(os.path.dirname(staging)):
        raise TransferError(f"{os.path.dirname(staging)} isn't there. Connect its drive first, so the unfinished copy "
                            "can be deleted.")
    else:
        _drop_making(staging, record.id)
    record = records.save(app_dir, record, step="discarded", error="")
    _send_state(record, send)
    return record


def recheck(record: Record, app_dir: str, send: Emit = emit) -> Record:
    """Read a finished copy's files again and compare them with its index (a drive can go bad later). Files whose contents
    differ are an ``error``. Changed dates and added files are ``drift``: the copied bytes are whole, but a raw file's date is
    its shot's time, and an added raw file is one more shot, so the folder may load differently."""
    if record.step != "placed":
        raise ValueError("Only a finished copy can be checked")
    if record.kind == "pack":
        from helab.io_ops import packing
        return packing.recheck(record, app_dir, send)
    manifest = records.load_manifest(app_dir, record.id)
    _guard(record.target)
    progress = Progress(record, send, len(manifest.files), manifest.size)
    progress.start("verify")
    bad: list[str] = []
    from_disk = True
    if not os.path.isdir(record.target):
        raise TransferError(f"{record.target} isn't there. If it is on another drive, connect it and check again.")
    for entry in manifest.files:
        progress.file(entry.name)
        try:
            matches, uncached = read_back(record.target, entry, progress)
        except OSError:
            matches, uncached = False, True
        from_disk = from_disk and uncached
        if not matches:
            bad.append(entry.name)
        progress.finished()
    drift, dated, shots, coarse = _drift(record, manifest, progress.beat)
    if bad:
        error = (f"{len(bad):,} of {len(manifest.files):,} files no longer match what was copied: "
                 + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))
        record = records.save(app_dir, record, error=error, drift=drift, dates_changed=dated, dates_coarse=coarse,
                              shots_added=shots)
    else:
        record = records.save(app_dir, record, error="", drift=drift, dates_changed=dated, dates_coarse=coarse, shots_added=shots, verified_at=time.time(),
                              from_disk=from_disk)
    _send_state(record, send)
    return record


def marked_name(source: str, suffix: str) -> str:
    """The name an original gets when the user marks it as deletable."""
    if not suffix.strip() or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in suffix) or suffix.endswith((".", " ")):
        raise TransferError(f"The setting for what is added to a deletable folder's name can't be used: {suffix!r}.")
    return os.path.normpath(source) + suffix


def _original_problem(folder: str, manifest: Manifest, beat: Heartbeat) -> str:
    """How ``folder`` differs from what was copied ("" if it doesn't): every file's name, size and date. Quick, and not
    enough to rename it: ``_original_unread`` reads the files."""
    listing = list_run(folder, beat, "mark: original")
    now = {file.name: (file.size, file.mtime_ns) for file in listing.files}
    then = {file.name: (file.size, file.mtime_ns) for file in manifest.files}
    different = sorted(name for name in now.keys() | then.keys() if now.get(name) != then.get(name)
                       and name != manifests.MANIFEST_NAME)
    if different:
        return (f"The original isn't what was copied any more ({len(different):,} files differ, such as {different[0]}). "
                "Copy it again first.")
    if gained := sorted({name for name, _ in listing.folders} - set(manifest.folders)):
        return f"The original has a folder that wasn't copied ({gained[0]}). Copy it again first."
    return ""


def _stamps(folder: str, files: list[FileEntry]) -> list[tuple[int, int, int]]:
    """Each file's size, date and, but on Windows, when anything about it last changed (no program can set that)."""
    found = []
    for entry in files:
        path = _join(folder, entry.name)
        _guard(path)
        stat = os.stat(path)
        found.append((stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return found


def _original_unread(folder: str, manifest: Manifest, progress: Progress) -> str:
    """Why ``folder`` may not be what was copied once every file is read again from its disk ("" if it is). A file corrected
    in place can keep its size and its date, and then only the original has the correction."""
    files = [entry for entry in manifest.files if entry.name != manifests.MANIFEST_NAME]
    progress.start("verify")
    name = ""
    try:
        before = _stamps(folder, files)
        for entry in files:
            name = entry.name
            progress.file(name)
            if not read_back(folder, entry, progress)[0]:
                return (f"The original's {name} no longer holds what was copied, though its size and date are the same. "
                        "Copy it again first.")
            _trace("read", _join(folder, name), "mark: original", bytes=entry.size)
            progress.finished()
        if _stamps(folder, files) != before:
            return "The original's files changed while they were read. Copy it again first."
    except OSError as exc:
        return f"The original can't be read whole now ({f'{name}: ' if name else ''}{_reason(exc)}), so it stays as it is."
    return ""


def _same_dates(one: Manifest, other: Manifest) -> bool:
    """Whether two indexes give every file the same date. ``content_id`` leaves dates out, and a raw file's is its shot's time."""
    return {file.name: file.mtime_ns for file in one.files} == {file.name: file.mtime_ns for file in other.files}


def _same_folder(one: str, other: str) -> bool:
    """Whether two paths name one folder, which need not be there; only folders of the same name are looked up."""
    first, second = (os.path.normcase(os.path.normpath(path)) for path in (one, other))
    if first == second:
        return True
    if os.path.basename(first) != os.path.basename(second):
        return False
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def _note_original(record: Record, app_dir: str, original: str, send: Emit) -> Record:
    """Write where the original is now in the record of every copy of it, this one first: the name is the folder's, so any
    of its copies can give it back, also once the others are off the list."""
    noted = records.save(app_dir, records.load(app_dir, record.id), original=original)
    _send_state(noted, send)
    for other in records.load_all(app_dir):
        if other.id != record.id and other.original != original and _same_folder(other.source, record.source):
            _send_state(records.save(app_dir, other, original=original), send)
    return noted


def mark(record: Record, app_dir: str, suffix: str, needed: int, send: Emit = emit) -> Record:
    """Rename the original of a finished copy or zip to say it may be deleted: ``run_042 (deletable)``. Nothing is
    deleted, and nothing else in it changes.

    Only after, now and not from memory: at least ``needed`` copies of the whole run (this one first) read back whole, have
    its files' dates and no shots besides, and then the original itself, read again, holds what was copied. The new name is in
    the records before the folder gets it, so wherever this stops, ``unmark`` finds the folder. One that has that name
    already (renamed by hand, or its record lost) is only noted, after the same checks."""
    if record.step != "placed" or record.left_out:
        raise TransferError("Only a finished copy of the whole folder lets its original be marked.")
    needed = max(1, needed)
    target = marked_name(record.source, suffix)
    manifest = records.load_manifest(app_dir, record.id)
    beat = Heartbeat(send, "mark: original")
    progress = Progress(record, send, len(manifest.files), manifest.size)
    _guard(record.source)
    renamed = not os.path.lexists(record.source) and os.path.isdir(target)
    original = target if renamed else record.source
    if not os.path.isdir(original):
        raise TransferError(f"{original} isn't there. If it is on another drive, connect it and try again.")
    if any(other.original and _same_folder(other.original, original) and not _same_folder(other.source, record.source)
           for other in records.load_all(app_dir)):
        raise TransferError(f"{original} is an original that is marked as deletable already.")
    if problem := _original_problem(original, manifest, beat):
        raise TransferError(problem)
    if not renamed and os.path.lexists(target):
        raise TransferError(f"“{os.path.basename(target)}” already exists beside the original. Rename or remove it first.")
    counted = _copies_checked(record, app_dir, original, manifest, needed, send)
    # (Last, so that as little time as can be passes between reading the original and renaming it.)
    if problem := _original_unread(original, manifest, progress) or _original_problem(original, manifest, beat):
        raise TransferError(problem)
    try:
        noted = _note_original(record, app_dir, target, send)
        if not renamed:
            _rename_original(original, target)
            if gone := next((copy.target for copy in counted if not _opens(copy, manifest)), ""):
                _rename_original(target, original)
                raise TransferError(f"{gone} went away as the original was renamed: it may be the original itself by another path, "
                                    "or its drive was unplugged. So the original has its own name again.")
    except (OSError, TransferError) as exc:
        if os.path.lexists(record.source):  # (With its drive away, nobody knows which name it has: ``unmark`` looks.)
            try:
                _note_original(record, app_dir, "", send)
            except OSError:  # (The records name a folder that isn't there, which ``unmark`` puts right.)
                pass
        if isinstance(exc, TransferError):
            raise
        raise TransferError(f"HeLab couldn't write down the original's new name first: {_reason(exc)}. "
                            "The original stays as it is.") from exc
    return noted


def _copies_checked(record: Record, app_dir: str, original: str, manifest: Manifest, needed: int, send: Emit) -> list[Record]:
    """Read the copies back, this one first, until ``needed`` places hold the whole run: those; raises when they don't."""
    good: list[Record] = []
    others = [other for other in records.load_all(app_dir) if other.id != record.id and other.step == "placed"
              and other.content_id == record.content_id and not other.left_out]
    failed: list[str] = []
    for copy in (record, *others):
        if any(os.path.normcase(os.path.realpath(copy.target)) == os.path.normcase(os.path.realpath(place))
               for place in (original, *(one.target for one in good))):
            continue
        problem = "can't be read back whole now"  # (Or it isn't there now, or its index is lost.)
        try:
            checked = recheck(copy, app_dir, send)
            if checked.error:
                pass
            elif checked.dates_changed or copy is not record and not _same_dates(records.load_manifest(app_dir, copy.id), manifest):
                problem = "has other dates than the original, and a raw file's date is its shot's time"
            elif checked.dates_coarse:
                problem = ("is on a drive that rounds files' dates, so only the original has its shots' exact times (a zip there "
                           "would keep them)")
            elif checked.shots_added:
                problem = "has shots the original doesn't have"
            elif checked.counts:
                problem = next((f"seems to be {place}, by another path" for place in (original, *(one.target for one in good))
                                if _same_files(copy.target, place, manifest)), "")
        except (TransferError, OSError, ValueError):
            pass
        if not problem:
            good.append(copy)
        elif copy is record:
            raise TransferError(f"{copy.target} {problem}, so the original stays as it is.")
        else:
            failed.append(f"{copy.target} {problem}")
        if len(good) >= needed:
            return good
    raise TransferError(f"{needed} checked copies are needed and {len(good)} {'was' if len(good) == 1 else 'were'} found, so the "
                        "original stays as it is." + "".join(f" {one}." for one in failed))


def _same_files(one: str, other: str, manifest: Manifest) -> bool:
    """Whether two paths seem to lead to the same files on a disk, as a share that is connected twice does. Every file made has
    a number and a moment of its own (its last change; on Windows its making), which no program sets."""
    if os.path.isdir(one) != os.path.isdir(other):
        return False  # (A zip and a folder.)
    names = [""]
    if os.path.isdir(one):
        files = [file.name for file in manifest.files]
        names = files[::max(1, len(files) // 20)] or [""]
    pairs = [(os.stat(_join(one, name) if name else one), os.stat(_join(other, name) if name else other)) for name in names]
    if any(first.st_ctime_ns != second.st_ctime_ns for first, second in pairs):
        return False
    # (FAT has no such moment, and some systems give a file's date for it: then only the numbers can tell.)
    return (all(first.st_ino == second.st_ino for first, second in pairs)
            or any(first.st_ctime_ns != first.st_mtime_ns for first, _ in pairs))


def _opens(copy: Record, manifest: Manifest) -> bool:
    """Whether a copy is there this moment: a file of it opened, which asks the drive and not what is remembered of it."""
    path = copy.target
    if copy.kind != "pack":
        if not manifest.files:
            return os.path.isdir(path)
        path = _join(path, manifest.files[0].name)
    try:
        _guard(path)
        with open(path, "rb") as stream:
            stream.read(1)
    except OSError:
        return False
    return True


def unmark(record: Record, app_dir: str, send: Emit = emit) -> Record:
    """Give a marked original its own name back, from the record of any of its copies. What the disk has decides, so this
    also ends a ``mark`` or an ``unmark`` that stopped partway; no file is opened, and nothing but the name changes."""
    marked, source = record.original, record.source
    if not marked:
        raise TransferError("This original isn't marked.")
    _guard(marked)
    _guard(source)
    if os.path.lexists(marked):
        if os.path.lexists(source):
            raise TransferError(f"{source} exists again beside {marked}, so the original can't have its name back. "
                                "Move one of the two away first.")
        _rename_original(marked, source)
    elif not os.path.lexists(source):
        raise TransferError(f"Neither {marked} nor {source} is there. If they are on another drive, connect it and try again.")
    try:
        return _note_original(record, app_dir, "", send)
    except OSError as exc:
        raise TransferError(f"The original has its own name, {source}, but HeLab couldn't write that down: {_reason(exc)}. "
                            "Undo mark again later.") from exc


def _rename_original(path: str, target: str) -> None:
    try:
        diskio.rename_new(path, target)
    except FileExistsError:
        raise TransferError(f"“{os.path.basename(target)}” already exists beside it.") from None
    except OSError as exc:
        there = os.path.lexists(path)
        if there or not os.path.lexists(target):  # (Otherwise it was renamed all the same: a share can lose the answer.)
            raise TransferError(f"The original couldn't be renamed: {_reason(exc)}. "
                                + ("It is as it was." if there else f"{path} can't be seen now: is its drive connected?")) from exc
    _trace("rename", path, "mark: original", to=target)


def _drift(record: Record, manifest: Manifest, beat: Heartbeat) -> tuple[str, bool, bool, bool]:
    """How a finished copy's folder differs from its index in dates and added files, in words ("" if it doesn't), whether
    it does in dates, whether an added file is a shot's (raw or TXY), and whether its drive rounds dates coarsely."""
    allowed = 0 if record.dates_exact else DATE_TOLERANCE_NS  # (A coarse drive's dates were off from the start.)
    then = {same_name(entry.name): entry.mtime_ns for entry in manifest.files}
    dated: list[str] = []
    added: list[str] = []
    coarse = False
    for file in list_run(record.target, beat, "copy: checking again").files:
        if (mtime_ns := then.get(same_name(file.name))) is None:
            if file.name != mark_name(record.id):
                added.append(file.name)
        elif abs(file.mtime_ns - mtime_ns) > allowed:
            dated.append(file.name)
        elif abs(file.mtime_ns - mtime_ns) > DATE_CLOSE_NS:
            coarse = True
    said = []
    if dated:
        said.append(f"{_count(len(dated))} changed {'its' if len(dated) == 1 else 'their'} date since ({_some(dated)}), "
                    "and a raw file's date is its shot's time")
    if added:
        said.append(f"{_count(len(added))} {'was' if len(added) == 1 else 'were'} added since ({_some(added)})")
    return "; ".join(said), bool(dated), any(kind_of(name) != "other" for name in added), coarse


def _count(files: int) -> str:
    return f"{files:,} file{'' if files == 1 else 's'}"


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (" …" if len(names) > 5 else "")


def archive_copy(request: Mapping[str, Any], send: Emit = emit) -> None:
    """The ``archive_copy`` operation: ``action`` is run, discard, recheck, mark or unmark."""
    action, app_dir = str(request["action"]), str(request["app_dir"])
    record = records.parse_fields(request["record"])
    try:  # The record on disk is ahead of the app's when a helper died before saying so.
        record = records.load(app_dir, record.id)
    except FileNotFoundError:
        if action not in ("run", "discard"):
            raise  # (Those two may follow a helper killed before it wrote anything.)
    if action in ("run", "discard") and not record.unfinished:
        _send_state(record, send)  # (It had ended, and the app hadn't heard.)
    elif action == "run":
        run(record, app_dir, send)
    elif action == "discard":
        discard(record, app_dir, send)
    elif action == "recheck":
        recheck(record, app_dir, send)
    elif action == "mark":
        mark(record, app_dir, str(request["suffix"]), int(request["needed"]), send)
    elif action == "unmark":
        unmark(record, app_dir, send)
    else:
        raise ValueError(f"Unknown action: {action}")


__all__ = ["Copied", "Found", "Listing", "Manifest", "TransferError", "archive_copy", "check", "discard", "list_run",
           "manifests", "mark_name", "owned", "place_problem", "recheck", "run", "same_name", "staging_path"]

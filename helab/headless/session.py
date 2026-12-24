"""Headless runs from the calling side (``Headless``): it starts the reader and the compute process, hands a run
from one to the other, watches time and RAM, and ends them.

    with Headless() as headless:
        outcome = headless.run(RunRequest("/data/run 42", "helab.release_time"))
        print(outcome.answer["result_id"], outcome.column("release", "t_r"))

One run at a time: call it from one thread, or hold your own lock. ``cancel`` may be set from any thread. A
stuck read or a script that never returns ends with its process, never with the caller.

While its processes live it is registered as a running HeLab (``cache_locks``), so the cache folder isn't moved
under them; they stop after ``Limits.idle`` seconds without work, and at ``close``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import math
import mmap
import os
import queue
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from types import TracebackType
from typing import Any, BinaryIO, Callable, IO, Mapping, Sequence, TYPE_CHECKING
import zipfile

from helab.headless import barrier, lines
from helab.headless.access import AllowedFolder
from helab.headless.errors import HeadlessError
from helab.headless.settings import RunSettings, read_run_settings

if TYPE_CHECKING:
    import numpy.typing as npt

LOG = logging.getLogger("helab.headless")
FOLDER = "headless"  # (In HeLab's temp folder: one folder of a session's own in it, ``<pid>-<8 hex>``.)
FROZEN_ARGUMENT = "--helab-headless"
MAX_OUTPUT_BYTES = 256 * 2 ** 20
END_WAIT = 10.0
# What a result may take once it is read, which its files' sizes don't say: ``{},`` is 3 bytes, and about 70 as an object.
MAX_READ_BYTES = 2 ** 30
VALUE_BYTES = 80  # (An object of JSON and its place in a list, at most, for each ``,``, ``:``, ``[`` and ``{``.)
MAX_ARRAYS = 100_000
MAX_EMPTY = 2 ** 20  # (Elements of an array whose elements take no bytes, or rows without a column.)
ODD_ANSWER = "The script's process gave an answer that is no result."
MAX_LINE = 16 * 2 ** 20
MAX_LEFT_BYTES = 4 * 2 ** 30  # (What a script may write in its folder: a full disk would stop an acquisition.)
# What the compute process gets of the caller's environment: nothing of the person's, no keys or tokens.
KEPT_ENVIRONMENT = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS",
                    "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "PYTHONUTF8", "PYTHONIOENCODING",
                    "LD_LIBRARY_PATH", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")


@dataclass(frozen=True)
class Limits:
    """How far a run may go.

    Attributes:
        seconds: The longest a run may take, loading included.
        quiet: The longest a load may go without progress.
        start: The longest a process may take to start.
        ram_share: The share of the computer's RAM a process may use before it is ended; 0 for HeLab's own stop for
            analyses (Settings › Cache › RAM limits).
        idle: How long the processes wait for the next run.
        printed: How many characters of a script's ``print`` are kept.
    """
    seconds: float = 600.0
    quiet: float = 120.0
    start: float = 60.0
    ram_share: float = 0.0
    idle: float = 300.0
    printed: int = 2000


@dataclass(frozen=True)
class RunRequest:
    """One run.

    Attributes:
        path: The run's folder.
        analysis: The analysis's ID; "" with ``folder``, for a folder that holds a single one.
        action: Its action ("" for its only one).
        settings: The settings to change from their defaults, by name.
        picture: Whether to draw the plot as a PNG too.
        folder: The script folder the analysis is in ("" for a bundled one). Its code runs in a compute process of
            its own, and only where the operating system can close that in.
        origin: What the answer calls that folder ("yours", "agent").
        links: Whether shot files that are links are followed.
        within: With this allowed folder, ``path`` is a name below it (``helab.headless.browse``), looked up in the
            reader; links are never followed then.
        unread: Whether nobody has read the script in ``folder`` (an agent wrote it): it then runs only where the system
            keeps it from every other file (``barrier.Barrier.whole``), which Windows can't.
    """
    path: str
    analysis: str
    action: str = ""
    settings: Mapping[str, Any] = field(default_factory=dict)
    picture: bool = False
    folder: str = ""
    origin: str = "script folder"
    links: bool = True
    within: AllowedFolder | None = None
    unread: bool = False


@dataclass(frozen=True)
class Outcome:
    """A completed run.

    Attributes:
        answer: What was run and what came out, as plain values (``helab.headless.compute``'s ``answer_of``).
        arrays: The numbers of its tables and grids at full precision, by the ``array`` names in ``answer``.
        figures: Its interactive figures: name, meaning and Plotly figure.
        picture: The plot as PNG bytes (b"" without one).
    """
    answer: Mapping[str, Any]
    arrays: Mapping[str, npt.NDArray[Any]]
    figures: Sequence[Mapping[str, Any]] = ()
    picture: bytes = b""

    def output(self, name: str) -> Mapping[str, Any]:
        """The description of the output called ``name`` (``KeyError`` if there is none)."""
        for item in self.answer["outputs"]:
            if item["name"] == name and item["kind"] != "figure":
                found: Mapping[str, Any] = item
                return found
        raise KeyError(name)

    def column(self, table: str, name: str) -> npt.NDArray[Any]:
        """A table's column (``KeyError`` if there is none)."""
        for item in self.output(table)["columns"]:
            if item["name"] == name:
                return self.arrays[item["array"]]
        raise KeyError(name)


class Child:
    """One of the two processes."""

    def __init__(self, kind: str, config: Mapping[str, Any], temp: str, runs: str, limits: Limits, settings: RunSettings,
                 cancel: threading.Event | None = None) -> None:
        from helab.utils.ram_limits import RamLimits
        self.kind, self.limits, self.temp = kind, limits, temp
        self.share = limits.ram_share or RamLimits.checked(settings.ram_limits).analysis_stop / 100
        self.most = int(self.share * settings.total_ram) if settings.total_ram else 0
        self.number = 0
        self.refused: list[str] = []
        self.barrier = ""
        self._group_ended = False
        path = os.path.join(temp, f"config-{secrets.token_hex(4)}.json")
        with open(path, "x", encoding="utf-8") as file:
            json.dump({**config, "temp": temp, "runs": runs}, file)
        frozen = bool(getattr(sys, "frozen", False))
        command = [sys.executable, *([FROZEN_ARGUMENT, kind] if frozen else ["-P", "-m", f"helab.headless.{kind}"]), path]
        compute = kind == "compute"
        readable = barrier.readable_here(runs, *config.get("folders", ())) if compute else None
        command, extra = barrier.wrapped(command, [temp, *(() if compute else (runs,)), *config.get("sqlite", ())], readable)
        environment = ({name: os.environ[name] for name in KEPT_ENVIRONMENT if name in os.environ} if compute
                       else dict(os.environ))
        self.errors = open(os.path.join(temp, "errors.txt"), "w+b")
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, cwd=temp,
                                        env={**environment, **extra}, start_new_session=os.name == "posix",
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # (Few: a process that floods the stream waits, and is ended when its time is up.)
        self.answers: queue.Queue[dict[str, Any] | None] = queue.Queue(16)
        self.listener = threading.Thread(target=self._listen, args=(self.process.stdout,), name=f"Headless{kind}", daemon=True)
        self.listener.start()
        try:
            ready = self._wait(None, limits.start, limits.start, cancel)
            if not ready.get("ready"):
                raise HeadlessError.from_json(ready["error"])
        except BaseException:
            self.end()
            raise
        self.barrier = str(ready.get("barrier", ""))
        if ready.get("why"):
            LOG.info("headless %s: not closed in by the system: %s", kind, ready["why"])

    def _listen(self, stream: IO[bytes] | None) -> None:
        assert stream is not None
        try:
            while line := stream.readline(MAX_LINE):
                if not isinstance(answer := json.loads(line), dict):
                    break  # (Not the protocol either.)
                self.answers.put(answer)
        except (OSError, ValueError, RecursionError, MemoryError):  # (Closed, or not the protocol: who waits ends the process.)
            pass
        finally:
            self.answers.put(None)

    def alive(self) -> bool:
        """Whether the process runs. One that has ended takes what it started with it."""
        if self.process.poll() is None:
            return True
        self._end_group()
        return False

    def request(self, message: Mapping[str, Any], seconds: float, quiet: float, cancel: threading.Event | None,
                progress: Callable[[Mapping[str, Any]], None] | None = None) -> dict[str, Any]:
        """Its answer to ``message``. A process that is cancelled, too slow, too big or gone is ended first."""
        self.number += 1
        stream: BinaryIO | IO[bytes] | None = self.process.stdin
        assert stream is not None
        try:
            lines.send(stream, {**message, "id": self.number})  # type: ignore[arg-type]
        except OSError:
            pass  # (It ended: ``_wait`` says why.)
        try:
            answer = self._wait(self.number, seconds, quiet, cancel, progress)
        except HeadlessError:
            self.end()
            raise
        # (A script can write to the stream in the process's place.)
        try:
            self.refused = [str(item) for item in answer.get("refused", ())]
            error = HeadlessError.from_json(answer["error"]) if "error" in answer else None
            if error is None and not isinstance(answer["done"], dict):
                raise TypeError("not an answer")
        except (KeyError, TypeError, ValueError, AttributeError) as problem:
            self.end()
            raise HeadlessError("failed", ODD_ANSWER) from problem
        if error is not None:
            raise error
        done: dict[str, Any] = answer["done"]
        return done

    def _wait(self, number: int | None, seconds: float, quiet: float, cancel: threading.Event | None,
              progress: Callable[[Mapping[str, Any]], None] | None = None) -> dict[str, Any]:
        started = heard = measured = time.monotonic()
        while True:
            try:
                answer = self.answers.get(timeout=0.1)
            except queue.Empty:
                answer = {}
            # (Looked at whatever came: a process that never stops talking has the same limits.)
            now = time.monotonic()
            if cancel is not None and cancel.is_set():
                raise HeadlessError("cancelled", "The run was cancelled.")
            if now - started > seconds:
                raise HeadlessError("timed_out", f"The run was stopped after {seconds:,.0f} s.")
            if answer is None:
                # (Its last words can quote a script or name a folder: for the log alone.)
                LOG.warning("headless %s ended by itself: %s", self.kind, self.last_words())
                raise HeadlessError("crashed", "The process ended by itself.")
            if not answer and now - heard > quiet:
                raise HeadlessError("timed_out", f"Nothing was heard for {quiet:,.0f} s, so the run was stopped. Is its drive "
                                                 "connected?")
            all_of_it = now - measured > 1.0
            if all_of_it or not answer:
                self._measure(all_of_it)
                measured = now if all_of_it else measured
            if not answer:
                continue
            heard = now
            if number is not None and answer.get("id") != number:
                continue
            if "progress" in answer:
                if progress is not None and answer["progress"] and isinstance(answer["progress"], dict):
                    progress(answer["progress"])
                continue
            return answer

    def _measure(self, all_of_it: bool) -> None:
        """Stop a process that uses too much RAM or, looked at once a second (``all_of_it``), disk or RAM with whatever
        it started."""
        if self.most and self._ram(all_of_it) > self.most:
            raise HeadlessError("out_of_memory", f"The run was stopped: it used over {self.share:.0%} of this computer's RAM.")
        if all_of_it and self.kind == "compute" and _size(self.temp) > MAX_LEFT_BYTES:
            raise HeadlessError("too_large", f"The run was stopped: it wrote over {MAX_LEFT_BYTES // 2 ** 30} GiB.")

    def _ram(self, with_children: bool) -> int:
        import psutil
        total = 0
        try:
            process = psutil.Process(self.process.pid)
            for one in (process, *(process.children(recursive=True) if with_children else ())):
                total += int(one.memory_info().rss)
        except psutil.Error:
            pass
        return total

    def last_words(self) -> str:
        """The end of what it wrote to standard error, for the log."""
        try:
            self.errors.flush()
            self.errors.seek(0, os.SEEK_END)
            self.errors.seek(max(0, self.errors.tell() - 4000))
            return self.errors.read().decode("utf-8", "replace")
        except (OSError, ValueError):
            return ""

    def _end_group(self) -> None:
        """End whatever is in the process's own group, were the barrier to have let something start or not to be there. Once:
        the number can belong to others later."""
        if sys.platform == "win32" or self._group_ended:
            return
        import signal
        self._group_ended = True
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except OSError:
            pass  # (Nothing is left.)

    def end(self) -> None:
        """End the process (it holds nothing that needs tidying) and wait until it is gone."""
        self._end_group()
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(END_WAIT)
        except subprocess.TimeoutExpired:  # (Stuck in the system, on a drive that doesn't answer: it ends when that does.)
            LOG.warning("headless %s doesn't end yet", self.kind)
        deadline = time.monotonic() + 2.0
        while self.listener.is_alive() and time.monotonic() < deadline:  # (It may wait for room to put a last line.)
            try:
                self.answers.get(timeout=0.02)
            except queue.Empty:
                pass
        for stream in (self.process.stdin, self.errors):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass


class Headless:
    """Runs analyses without a window (see the module)."""

    def __init__(self, limits: Limits = Limits(), settings: Callable[[], RunSettings] = read_run_settings) -> None:
        self.limits = limits
        self._settings = settings
        self._reader: Child | None = None
        self._reads: tuple[str, ...] = ()
        self._compute: Child | None = None
        self._home = ""
        self._instance: Any = None
        self._count = 0
        self._lock = threading.RLock()
        self._timer: threading.Timer | None = None
        self.refused: list[str] = []

    def __enter__(self) -> Headless:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.close()

    def run(self, request: RunRequest, cancel: threading.Event | None = None,
            progress: Callable[[Mapping[str, Any]], None] | None = None) -> Outcome:
        """Load the run, compute, and give what came out. ``progress`` hears ``{"read", "files"}`` while it loads.

        Raises:
            HeadlessError: Why it couldn't; ``code`` says what kind.
        """
        with self._lock:
            started = time.monotonic()
            settings = self._settings()
            self._open(settings)
            self._count += 1
            copied = os.path.join(self._home, "runs", str(self._count))
            out = ""
            try:
                reader = self._reading(settings, cancel)
                reader.request({"load": request.path if request.within else os.path.abspath(request.path), "out": copied,
                                "settings": settings.to_json(), "links": request.links, **_within(request.within)},
                               self.limits.seconds, self.limits.quiet, cancel, progress)
                compute = self._computing(settings, request.folder, cancel, request.unread)
                out = os.path.join(compute.temp, f"out-{self._count}")
                left = max(1.0, self.limits.seconds - (time.monotonic() - started))
                answer = compute.request({"run": copied, "out": out, "analysis": request.analysis, "action": request.action,
                                          "settings": dict(request.settings), "picture": request.picture,
                                          "print": self.limits.printed, "own": bool(request.folder)}, left, left, cancel)
                self.refused = [*reader.refused, *compute.refused]
                if request.folder:
                    compute.end()  # (First, so nothing a script left running changes the files while they are read.)
                    if compute.process.poll() is None:
                        raise HeadlessError("timed_out", "The script's process doesn't end, so its result isn't read.")
                    _believable(answer)
                    answer["analysis"] = {**answer["analysis"], "origin": request.origin}  # (Said here, not by the script.)
                answer["closed_in_by"] = compute.barrier
                return _outcome(answer, out)
            except HeadlessError as error:
                if request.folder and "origin" in error.details:
                    error.details["origin"] = request.origin
                raise
            finally:
                if request.folder:
                    self._end_compute()
                for folder in filter(None, (copied, out)):
                    shutil.rmtree(folder, ignore_errors=True)
                self._rest()

    def runs(self, within: AllowedFolder, under: str = "", page: int = 1, cancel: threading.Event | None = None) -> dict[str, Any]:
        """One page of the folders right below ``under`` in an allowed folder, with their shots counted by kind of file."""
        return self._ask_reader({"runs": under, "page": max(1, page), **_within(within)}, cancel)

    def check(self, within: AllowedFolder, run: str, cancel: threading.Event | None = None,
              progress: Callable[[Mapping[str, Any]], None] | None = None) -> dict[str, Any]:
        """What is missing or odd in a run: shot numbers, raw shots without TXY, empty, unreadable and far-off ones."""
        return self._ask_reader({"check": run, **_within(within)}, cancel, progress)

    def _ask_reader(self, message: Mapping[str, Any], cancel: threading.Event | None,
                    progress: Callable[[Mapping[str, Any]], None] | None = None) -> dict[str, Any]:
        with self._lock:
            settings = self._settings()
            self._open(settings)
            self._count += 1
            copied = os.path.join(self._home, "runs", str(self._count))
            try:
                return self._reading(settings, cancel).request({**message, "out": copied, "settings": settings.to_json(), "links": False},
                                                       self.limits.seconds, self.limits.quiet, cancel, progress)
            finally:
                shutil.rmtree(copied, ignore_errors=True)
                self._rest()

    def catalogue(self, folder: str = "", cancel: threading.Event | None = None, unread: bool = False) -> dict[str, Any]:
        """The analyses and their settings: the bundled ones, and with ``folder`` that script folder's too:
        ``{"analyses": […], "errors": […]}``. Loading a folder runs its files' own code, closed in; ``unread`` as in ``RunRequest``."""
        with self._lock:
            settings = self._settings()
            self._open(settings)
            try:
                return self._computing(settings, folder, cancel, unread).request({"catalogue": True}, self.limits.start, self.limits.start, cancel)
            finally:
                if folder:
                    self._end_compute()
                self._rest()

    def temporary(self) -> str:
        """HeLab's temp folder, which this session's own is in. Known also while HeLab's settings can't be used."""
        from helab.utils import constants
        return constants.DIR_TEMPS

    def close(self) -> None:
        """End both processes and remove their folder."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            for child in (self._reader, self._compute):
                if child is not None:
                    child.end()
            self._reader = self._compute = None
            if self._home:
                _remove(self._home)
                self._home = ""
            if self._instance is not None:
                self._instance.unlock()
                self._instance = None

    # The processes

    def _open(self, settings: RunSettings) -> None:
        """Register as a running HeLab and make the session's own folder, unless that is done."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._instance is not None:
            return
        from helab.utils.cache_locks import startup, update_in_progress
        from helab.utils.constants import app_folder
        deadline = time.monotonic() + 30.0

        def wait() -> None:
            if time.monotonic() > deadline:
                raise HeadlessError("cache", "HeLab is moving its disk cache. Try again when it has finished.")
            time.sleep(0.2)
        _, instance = startup(app_folder(), lambda token: "", wait)
        # (Registered first, the updater's lock second: ``cache_locks.update_in_progress``.)
        if update_in_progress(app_folder()):
            instance.unlock()
            raise HeadlessError("updating", "HeLab is being updated. Try again when it has finished.")
        base = os.path.join(settings.temps, FOLDER)
        home = os.path.join(base, f"{os.getpid()}-{secrets.token_hex(4)}")
        try:
            remove_left(base)
            for place in _databases(settings):
                try:
                    if count := barrier.usual_label(place):
                        LOG.warning("%d entries of a cache folder had the low integrity level and have the usual one again", count)
                except (OSError, barrier.BarrierUnavailable) as error:
                    raise HeadlessError("barrier", "HeLab's disk cache is open to closed-in processes on this computer, and that "
                                                   f"can't be put right: {error}") from error
            for name in ("runs", "reader"):
                os.makedirs(os.path.join(home, name), mode=0o700)
        except BaseException as error:  # (Nothing is left half open: the next call starts again.)
            shutil.rmtree(home, ignore_errors=True)
            instance.unlock()
            if isinstance(error, OSError):
                raise HeadlessError("failed", f"HeLab's temp folder can't be used: {error.strerror or type(error).__name__}.") from error
            raise
        self._home, self._instance = home, instance

    def _reading(self, settings: RunSettings, cancel: threading.Event | None = None) -> Child:
        places = _databases(settings)
        if self._reader is not None and (not self._reader.alive() or self._reads != places):
            self._reader.end()
            self._reader = None
        if self._reader is None:
            # (Beside its own folder it writes the copies: the compute process may read those, never change them.)
            self._reader = Child("reader", {"sqlite": list(places)}, os.path.join(self._home, "reader"),
                                 os.path.join(self._home, "runs"), self.limits, settings, cancel)
            self._reads = places
        return self._reader

    def _computing(self, settings: RunSettings, folder: str, cancel: threading.Event | None = None, unread: bool = False) -> Child:
        if folder or self._compute is not None and not self._compute.alive():
            self._end_compute()
        if self._compute is None:
            # (A new folder each time, which ``mkdir`` makes or fails: a script could have put a link in the last one's place.)
            temp = os.path.join(self._home, f"compute-{secrets.token_hex(8)}")
            os.mkdir(temp, 0o700)
            try:
                self._compute = Child("compute", {"folders": [os.path.abspath(folder)] if folder else [], "need_barrier": bool(folder),
                                                 "need_whole": bool(folder) and unread},
                                      temp, os.path.join(self._home, "runs"), self.limits, settings, cancel)
            except BaseException:
                _remove(temp)
                raise
        return self._compute

    def _end_compute(self) -> None:
        """The compute process, and all a script may have left in its folder."""
        if self._compute is not None:
            self._compute.end()
            _remove(self._compute.temp)
            self._compute = None

    def _rest(self) -> None:
        self._timer = threading.Timer(self.limits.idle, self.close)
        self._timer.daemon = True
        self._timer.start()


def _remove(folder: str) -> None:
    """Remove ``folder``, or what a script put in its place, never what a link leads to."""
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)  # (Refuses a link.)
        for remove in (os.unlink, os.rmdir):  # (A link; a junction.)
            try:
                remove(folder)
            except OSError:
                pass
        if sys.platform != "win32" or not os.path.lexists(folder):
            return
        time.sleep(0.1)  # (Windows can keep a file a moment longer than the process that had it open.)


def _databases(settings: RunSettings) -> tuple[str, ...]:
    """The folders of the databases a run reads, where SQLite may make its ``-shm`` beside one: the store's, and the
    converted TXY's indexes."""
    from helab.io_ops.convert import FOLDER_NAME
    bases = [os.path.dirname(settings.store)] if settings.store else []
    return tuple(folder for folder in (settings.store, *(os.path.join(base, FOLDER_NAME) for base in (*bases, settings.temps)))
                 if folder and os.path.isdir(folder))


def _believable(answer: Mapping[str, Any]) -> None:
    """``HeadlessError`` unless what a script's process answered has the form of a result: callers use its IDs."""
    good = (isinstance(answer.get("analysis"), dict) and isinstance(answer.get("run"), dict) and isinstance(answer.get("notes"), list)
            and isinstance(answer.get("outputs"), list) and all(isinstance(item, dict) for item in answer["outputs"])
            and re.fullmatch("[0-9a-f]{12}", str(answer.get("result_id"))) is not None
            and re.fullmatch("[0-9a-f]{64}", str(answer.get("data_sha256"))) is not None)
    if not good:
        raise HeadlessError("failed", ODD_ANSWER)


def _arrays(file: BinaryIO) -> dict[str, npt.NDArray[Any]]:
    """The arrays in ``columns.npz``. ``ValueError`` for one whose header says anything but what follows it: how much is made
    room for, and how long a list of it gets, never comes from the header alone."""
    import numpy as np
    with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as whole:
        # (Counted first: opening the archive makes an object for each entry.)
        if sum(1 for _ in zip(re.finditer(b"PK\x01\x02", whole), range(MAX_ARRAYS + 1))) > MAX_ARRAYS:
            raise ValueError("too many arrays")
    found: dict[str, npt.NDArray[Any]] = {}
    with zipfile.ZipFile(file) as archive:
        entries = archive.infolist()
        if any(entry.compress_type != zipfile.ZIP_STORED for entry in entries):
            raise ValueError("not as HeLab saves it")
        if sum(entry.file_size for entry in entries) > MAX_OUTPUT_BYTES:
            raise too_large("tables")
        for entry in entries:
            with archive.open(entry) as stream:
                version = np.lib.format.read_magic(stream)
                if version not in ((1, 0), (2, 0)):
                    raise ValueError("not as HeLab saves it")
                read = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
                shape, _, dtype = read(stream)
                body = entry.file_size - stream.tell()
                if dtype.kind not in "biufUS" or any(length < 0 for length in shape) or math.prod(shape) * dtype.itemsize != body \
                        or math.prod(length or 1 for length in shape) > max(MAX_EMPTY, body):
                    raise ValueError("an array that isn't what its header says")
                stream.seek(0)
                array: npt.NDArray[Any] = np.lib.format.read_array(stream, allow_pickle=False)
                found[entry.filename.removesuffix(".npy")] = array
    return found


def _fits(outputs: Sequence[Mapping[str, Any]], arrays: Mapping[str, npt.NDArray[Any]]) -> bool:
    """Whether the arrays have the shapes that the tables and grids they belong to say."""
    for item in outputs:
        if item["kind"] == "table":
            rows = item["rows"]
            if type(rows) is not int or any(arrays[column["array"]].shape != (rows,) for column in item["columns"]):
                return False
        elif item["kind"] == "grid":
            x, y, z = (arrays[item[axis]["array"]].shape for axis in ("x", "y", "z"))
            if len(x) != 1 or len(y) != 1 or z != (*y, *x) or item["shape"] != list(z):
                return False
    return True


def too_large(name: str) -> HeadlessError:
    """The error for a result whose ``name`` take too much."""
    return HeadlessError("too_large", f"The result's {name} are over {MAX_OUTPUT_BYTES // 2 ** 20} MiB, or would be once read.")


def _outcome(answer: dict[str, Any], out: str) -> Outcome:
    """What the compute process left in ``out``. Its files are data, whoever wrote them: read without pickle, only up to
    ``MAX_OUTPUT_BYTES`` (``MAX_READ_BYTES`` in RAM), and never through a link, which could stand for any file of the person's."""
    from helab.headless.compute import COLUMNS_FILE, OUTPUTS_FILE, PICTURE_FILE

    def small(name: str, size: int) -> None:
        if size > MAX_OUTPUT_BYTES:
            raise too_large(name)
    columns, figures = os.path.join(out, COLUMNS_FILE), os.path.join(out, OUTPUTS_FILE)

    def opened(path: str) -> BinaryIO:
        # (Looked at once it is open, and never through a link: what is read is what was looked at.)
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise ValueError("not a file")
        file = os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)), "rb")
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            file.close()
            raise ValueError("not a file")
        return file
    try:
        for folder in (os.path.dirname(out), out):
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                raise ValueError("not a folder")
        with opened(columns) as file:
            small("tables", os.fstat(file.fileno()).st_size)
            found = _arrays(file)
        if not _fits(answer["outputs"], found):
            raise ValueError("not the numbers it describes")
        with opened(figures) as file:
            small("figures", os.fstat(file.fileno()).st_size)
            text = file.read()
            if VALUE_BYTES * sum(map(text.count, (b",", b":", b"[", b"{"))) > MAX_READ_BYTES:
                raise too_large("figures")
            drawn = json.loads(text.decode("utf-8"))["figures"]
        picture = b""
        if answer.pop("picture", ""):
            with opened(os.path.join(out, PICTURE_FILE)) as file:
                small("pictures", os.fstat(file.fileno()).st_size)
                picture = file.read()
            if not picture.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("not a picture")
    except (OSError, ValueError, KeyError, TypeError, MemoryError, RecursionError, zipfile.BadZipFile) as error:
        raise HeadlessError("failed", "The result's numbers couldn't be read.") from error
    return Outcome(answer, found, tuple(drawn), picture)


def _within(folder: AllowedFolder | None) -> dict[str, Any]:
    return {} if folder is None else {"within": {"path": folder.path, "root": folder.root, "label": folder.label}}


def _size(folder: str) -> int:
    """The bytes in the files below ``folder``."""
    total = 0
    for place, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(place, name)).st_size
            except OSError:
                pass
    return total


def remove_left(base: str) -> None:
    """Remove the folders of sessions whose process has ended without tidying (their names hold its PID)."""
    import psutil
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        number, dash, token = name.partition("-")
        if dash and number.isdigit() and len(token) == 8 and int(number) != os.getpid() and not psutil.pid_exists(int(number)):
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)



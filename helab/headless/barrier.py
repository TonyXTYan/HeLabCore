"""What keeps a headless process from changing anything: a guard inside Python, and the operating system.

Two layers, because neither is enough alone:

- ``install_guard``: a Python audit hook (it can't be removed once set) that refuses every write Python tells of, rename,
  delete, date change, writable database, program start and network connection outside the folders the process
  is given, with a message that says so. It stops mistakes. It isn't a sandbox: code that goes around Python
  (Qt's ``QFile``, ``ctypes``) isn't seen by it.
- ``close_in``: the operating system refuses instead, whatever the code does. Linux: Landlock (kernel 6.2 or
  later) and a filter on system calls, set by the process on itself. macOS: the process is started through ``sandbox-exec`` (``wrapped``).
  Windows: the process gives up its integrity level (low), which may write nothing but folders marked low, and
  may start no program. The process that runs HeLab's own code alone, on the person's cache, keeps its level: any low
  process could write to a folder marked for it.

What the system's layer covers differs, and ``Barrier`` says what holds here:

=========  =============================  ==============================  =======================
System     Writes outside its folders     Reads outside the readable ones Network
=========  =============================  ==============================  =======================
Linux      refused                        refused                         refused
macOS      refused                        refused                         refused
Windows    refused on local drives; a     not refused                     not refused
           network drive's server decides
=========  =============================  ==============================  =======================

"Readable" is the software alone (``readable_here``): Python, its packages, HeLab, the system's libraries and fonts. Whether a
file is there, its size and dates, and the names of connected drives can be seen everywhere.

Landlock doesn't cover a file's dates, mode and attributes, nor local sockets, through which another program can be asked to
start one: the filter refuses those, and every new process. macOS lets a process lower the priority of the person's other
programs, which slows them and changes no file: no rule of a profile is known that refuses it.

Standard library only, and nothing of HeLab's: it runs before any other import, since on Linux it holds only
for threads started later.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import errno
import os
import platform
import sys
from typing import Any, Callable, Iterable, Sequence


class BarrierUnavailable(RuntimeError):
    """The operating system can't close the process in here; says why."""


@dataclass(frozen=True)
class Barrier:
    """What the operating system refuses a process now.

    Attributes:
        system: What does it: "Landlock", "sandbox-exec", "low integrity level", or "" for nothing.
        writes: Whether it refuses writes outside the process's folders. On Windows only on the computer's own drives: a
            network drive's server knows nothing of the process's integrity level.
        reads: Whether it refuses reads of data and home folders.
        network: Whether it refuses network connections.
    """
    system: str = ""
    writes: bool = False
    reads: bool = False
    network: bool = False

    @property
    def whole(self) -> bool:
        """Whether it keeps the process from every other file, on whatever drive: what code that nobody has read needs.
        Refusing writes alone isn't it (Windows), as they can go to a network drive past Python's guard."""
        return self.writes and self.reads


def can_be_whole() -> bool:
    """Whether this system has a barrier that can be ``Barrier.whole`` (whether it works here shows when it is set)."""
    return sys.platform in ("linux", "darwin")


# The guard inside Python

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Events whose path arguments must all be in a writable folder.
_CHANGES = frozenset({"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod", "os.chown", "os.lchown",
                      "os.chflags", "os.lchflags", "os.utime", "os.link", "os.symlink", "os.setxattr", "os.removexattr",
                      "shutil.rmtree", "shutil.move", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
                      "shutil.copytree", "shutil.chown", "shutil.make_archive", "shutil.unpack_archive",
                      "tempfile.mkstemp", "tempfile.mkdtemp"})
# Of those, the ones whose first path is only read.
_READS_FIRST = frozenset({"shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree", "os.symlink"})
# How many of their arguments are paths, and where the open folders are that those start from (``dir_fd``, -1 without one).
_FROM_FOLDERS: dict[str, tuple[int, tuple[int, ...]]] = {
    "os.remove": (1, (1,)), "os.rmdir": (1, (1,)), "os.mkdir": (1, (2,)), "os.chmod": (1, (2,)), "os.chown": (1, (3,)),
    "os.utime": (1, (3,)), "os.rename": (2, (2, 3)), "os.link": (2, (2, 3)), "os.symlink": (2, (-1, 2))}
# Events whose first path can be an open file, which may be open for reading alone.
_BY_NUMBER = frozenset({"os.chmod", "os.chown", "os.utime", "os.setxattr", "os.removexattr", "os.chflags"})
_PROGRAMS = frozenset({"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
                       "os.startfile", "pty.spawn", "_winapi.CreateProcess"})
_NETWORK = frozenset({"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
                      "socket.gethostbyname", "socket.gethostbyaddr"})


def private_environment(temp: str) -> None:
    """Before HeLab's own modules are imported: every folder they or a library might make is in ``temp``, HeLab's
    settings are an empty file there, and Qt draws without a display. Nothing of the person's is used or changed
    (importing ``helab.utils.constants`` makes the saved folders and moves old ones)."""
    for name in ("HELAB_DIR_TEMPS_OVERRIDE", "HELAB_DIR_CACHES_OVERRIDE", "HELAB_APP_DIR_OVERRIDE", "HOME", "USERPROFILE",
                 "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
                 "MPLCONFIGDIR", "NUMBA_CACHE_DIR", "TMPDIR", "TEMP", "TMP"):
        folder = os.path.join(temp, "own", name.lower())
        os.makedirs(folder, mode=0o700, exist_ok=True)
        os.environ[name] = folder
    if sys.platform == "win32":
        # (Python 3.11 asks ``cmd /c ver`` once for what ``platform`` says, which it can't once it may start no program.)
        platform.uname()
    os.environ["HELAB_TEST_SETTINGS_FILE"] = os.path.join(temp, "own", "settings.ini")
    os.environ["HELAB_NO_CONSOLE_FILE"] = "1"
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.dont_write_bytecode = True


def install_guard(writable: Iterable[str], refused: Callable[[str], None] = lambda what: None) -> None:
    """Refuse, from now on and for good, every change Python makes outside ``writable`` (folders), every
    program start and every network connection, with ``PermissionError``. ``refused`` hears of each (a short
    text), for tests and for the record."""
    folders = tuple(os.path.normcase(os.path.realpath(folder)) for folder in writable)
    devices = {os.path.normcase(os.devnull)}

    def inside(path: Any) -> bool:
        if isinstance(path, int):
            return True  # (An open file: it was checked when it was opened.)
        try:
            text = os.fsdecode(path)
        except (TypeError, ValueError):
            return False
        if os.path.normcase(text) in devices:
            return True
        # (The folder resolved, the last part as it is: a link is judged by where it is, or a new link inside
        # could stand for a file outside; a file reached through a link is judged by where it leads.)
        for real in (os.path.realpath(text), os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(text))),
                                                          os.path.basename(text))):
            place = os.path.normcase(real)
            if not any(place == folder or place.startswith(folder.rstrip("\\/") + os.sep) for folder in folders):
                return False
        return True

    def stop(what: str) -> None:
        refused(what)
        raise PermissionError(errno.EACCES, f"HeLab reads only here: {what}")

    def hook(event: str, arguments: tuple[Any, ...]) -> None:
        if event == "open":
            path, mode, flags = arguments
            wants = isinstance(flags, int) and flags & _WRITES or isinstance(mode, str) and any(c in mode for c in "wax+")
            if wants and not inside(path):
                stop(f"write to {_short(path)}")
        elif event in _CHANGES:
            paths: list[Any] = [item for item in arguments if isinstance(item, (str, bytes, os.PathLike))]
            if event in _FROM_FOLDERS:
                count, places = _FROM_FOLDERS[event]
                paths = [_from_folder(path, arguments[place] if 0 <= place < len(arguments) else -1)
                         for path, place in zip(arguments[:count], places) if not isinstance(path, int)]
            if event in _BY_NUMBER and isinstance(arguments[0], int):
                paths = [_opened(arguments[0])]
            for path in paths[1:] if event in _READS_FIRST else paths:
                if path is None or not inside(path):
                    stop(f"{event} on {_short(path)}")
        elif event in _PROGRAMS:
            stop("start a program")
        elif event in _NETWORK:
            stop("use the network")
        elif event == "sqlite3.connect":
            database = arguments[0]
            text = os.fsdecode(database) if isinstance(database, (str, bytes, os.PathLike)) else ""
            if text in (":memory:", "") or text.startswith("file:") and "?mode=ro" in text:
                return
            if text.startswith("file:") or not inside(text):
                stop("open a database for writing")
    sys.addaudithook(hook)


def _opened(number: int) -> str | None:
    """The path of the open file or folder ``number``; None when the system doesn't say."""
    try:
        if sys.platform == "linux":
            return os.readlink(f"/proc/self/fd/{number}")
        if sys.platform == "darwin":
            import fcntl
            return os.fsdecode(fcntl.fcntl(number, 50, bytes(1024)).rstrip(b"\0"))  # (F_GETPATH)
    except OSError:
        pass
    return None


def _from_folder(path: Any, number: Any) -> Any:
    """``path`` as it is meant from the open folder ``number`` (-1: from the current one). None when that isn't known."""
    if not isinstance(number, int) or number < 0 or os.path.isabs(os.fsdecode(path)):
        return path
    folder = _opened(number)
    return None if folder is None else os.path.join(folder, os.fsdecode(path))


def _short(path: Any) -> str:
    """The name of a path, never where it is."""
    try:
        return repr(os.path.basename(os.fsdecode(path)))
    except (TypeError, ValueError):
        return "a file"


# Linux: a filter on system calls (seccomp), for what Landlock leaves open

_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
# Calls refused whole, by what they would do (their numbers on each architecture).
_CALLS: dict[str, tuple[int, ...]] = {
    "x86_64": (
        57, 58, 59, 322,  # start a program: fork, vfork, execve, execveat
        200, 129, 297, 424, 434, 438, 101, 310, 311, 440, 312,  # act on another process: tkill, rt_(tg)sigqueueinfo, pidfd_*, ptrace…
        141, 251, 256, 279,  # setpriority, ioprio_set, migrate_pages, move_pages
        41, 425,  # reach a program that would act for this one: socket (as D-Bus has), io_uring_setup (no filter sees its requests)
        29, 30, 31, 67, 64, 65, 66, 220, 68, 69, 70, 71, 240, 241,  # memory, semaphores and messages shared by name
        248, 249, 250,  # the person's keys: add_key, request_key, keyctl
        254, 300, 272, 308, 298, 321, 323),  # watch folders (inotify, fanotify), unshare, setns, perf, bpf, userfaultfd
    "aarch64": (
        221, 281, 130, 138, 240, 424, 434, 438, 117, 270, 271, 440, 272, 140, 30, 238, 239, 198, 425,
        194, 195, 196, 197, 190, 191, 192, 193, 186, 187, 188, 189, 180, 181, 217, 218, 219,
        27, 262, 97, 268, 241, 280, 282)}
# Calls that change a file's mode, owner, times or attributes, which Landlock doesn't cover: by its name alone, any file.
_METADATA_CALLS: dict[str, tuple[int, ...]] = {
    "x86_64": (90, 91, 268, 452, 92, 93, 94, 260, 132, 235, 261, 280, 188, 189, 190, 197, 198, 199, 463, 466, 469),
    "aarch64": (52, 53, 452, 54, 55, 88, 5, 6, 7, 14, 15, 16, 463, 466, 469)}
# Calls whose first argument is a process: only this one (0 is it too, or its group). kill, tgkill, prlimit64 and sched_set… of
# affinity, scheduler, parameters and attributes. (A limit set on another program would make its writes fail, or end it.)
_ON_A_PROCESS: dict[str, tuple[int, ...]] = {"x86_64": (62, 234, 302, 203, 144, 142, 314),
                                             "aarch64": (129, 131, 261, 122, 119, 118, 274)}
_CLONE = {"x86_64": 56, "aarch64": 220}
_CLONE3 = 435
# Requests to fcntl and ioctl refused: a signal to another process when this one's pipe has data (F_SETOWN, F_SETSIG, F_SETOWN_EX,
# FIOSETOWN, SIOCSPGRP), a terminal's input (TIOCSTI), a file's flags and attributes (FS_IOC_SETFLAGS, FS_IOC_FSSETXATTR,
# FS_IOC_ENABLE_VERITY).
_FCNTL, _IOCTL = {"x86_64": 72, "aarch64": 25}, {"x86_64": 16, "aarch64": 29}
_FCNTL_REQUESTS = (8, 10, 15)
_IOCTL_REQUESTS = (0x8901, 0x8902, 0x5412, 0x40086602, 0x40046602, 0x401C5820, 0x40806685)


class _Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("yes", ctypes.c_uint8), ("no", ctypes.c_uint8), ("value", ctypes.c_uint32)]


class _Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("filter", ctypes.POINTER(_Filter))]


def call_filter(machine: str, pid: int, metadata: bool, leads: bool = True) -> list[tuple[int, int, int, int]]:
    """The filter's instructions (code, steps if so, steps if not, value) for process ``pid``. ``metadata``: whether files'
    modes and times may change; ``leads``: whether its process group is its own, which ``kill(0, …)`` then may signal. New
    threads are let through, new processes not."""
    load, equal, at_least, has, give = 0x20, 0x15, 0x35, 0x45, 0x06
    allow, refuse, unknown = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x00050000 | errno.ENOSYS
    number, architecture, first, second = 0, 4, 16, 24  # (Where ``struct seccomp_data`` has them; an argument's low half.)
    steps = [(load, 0, 0, architecture), (equal, 1, 0, _AUDIT_ARCH[machine]), (give, 0, 0, refuse), (load, 0, 0, number)]
    if machine == "x86_64":  # (The other set of numbers it knows, x32.)
        steps += [(at_least, 0, 1, 0x40000000), (give, 0, 0, refuse)]
    for call in (*_CALLS[machine], *(() if metadata else _METADATA_CALLS[machine])):
        steps += [(equal, 0, 1, call), (give, 0, 0, refuse)]
    # (Its flags are in memory, where a filter can't look; the C library then uses ``clone``.)
    steps += [(equal, 0, 1, _CLONE3), (give, 0, 0, unknown)]
    steps += [(equal, 0, 4, _CLONE[machine]), (load, 0, 0, first), (has, 1, 0, 0x00010000), (give, 0, 0, refuse), (give, 0, 0, allow)]
    for call in _ON_A_PROCESS[machine]:
        own = 0 if leads or call != _ON_A_PROCESS[machine][0] else pid
        steps += [(equal, 0, 5, call), (load, 0, 0, first), (equal, 2, 0, own), (equal, 1, 0, pid), (give, 0, 0, refuse), (give, 0, 0, allow)]
    for call, requests in ((_FCNTL[machine], _FCNTL_REQUESTS), (_IOCTL[machine], _IOCTL_REQUESTS)):
        steps += [(equal, 0, 2 * len(requests) + 2, call), (load, 0, 0, second)]
        for request in requests:
            steps += [(equal, 0, 1, request), (give, 0, 0, refuse)]
        steps += [(give, 0, 0, allow)]
    return [*steps, (give, 0, 0, allow)]


def _filter_calls(metadata: bool) -> None:
    """Refuse those calls from now on. After ``PR_SET_NO_NEW_PRIVS``, in the process's only thread."""
    if sys.platform != "linux":
        raise BarrierUnavailable("not Linux")
    machine = platform.machine()
    if machine not in _AUDIT_ARCH or sys.maxsize < 2 ** 32:
        raise BarrierUnavailable(f"HeLab knows no filter for {machine}")
    steps = [_Filter(*step) for step in call_filter(machine, os.getpid(), metadata, os.getpgrp() == os.getpid())]
    program = _Program(len(steps), (_Filter * len(steps))(*steps))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(22, ctypes.c_ulong(2), ctypes.byref(program), ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        raise BarrierUnavailable(f"seccomp: {os.strerror(ctypes.get_errno())}")


# Linux: Landlock (uapi/linux/landlock.h)

_LANDLOCK_CREATE, _LANDLOCK_ADD, _LANDLOCK_RESTRICT = 444, 445, 446  # (The same numbers on every architecture.)
_FS_EXECUTE, _FS_WRITE, _FS_READ, _FS_READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
_FS_REFER, _FS_TRUNCATE, _FS_IOCTL = 1 << 13, 1 << 14, 1 << 15
_FS_MAKE = sum(1 << bit for bit in range(4, 13))  # (Remove a folder or file, make each kind of file, a folder, a link.)
_LANDLOCK_LEAST = 3  # (6.2: before it, ``truncate`` wasn't covered.)


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]


class _PathAttr(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("access", ctypes.c_uint64), ("parent", ctypes.c_int32)]


def _landlock(writable: Sequence[str], readable: Sequence[str] | None) -> Barrier:
    if sys.platform != "linux":
        raise BarrierUnavailable("not Linux")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def call(number: int, *arguments: Any) -> int:
        result = int(libc.syscall(ctypes.c_long(number), *arguments))
        if result < 0:
            code = ctypes.get_errno()
            raise BarrierUnavailable(f"Landlock: {os.strerror(code)}")
        return result
    version = call(_LANDLOCK_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    if version < _LANDLOCK_LEAST:
        raise BarrierUnavailable(f"this kernel's Landlock is version {version}; {_LANDLOCK_LEAST} (Linux 6.2) is needed")
    if len(os.listdir("/proc/self/task")) != 1:
        raise BarrierUnavailable("it must be set before the process starts another thread")
    changes = _FS_WRITE | _FS_MAKE | _FS_REFER | _FS_TRUNCATE
    looks = _FS_EXECUTE | _FS_READ | _FS_READ_DIR
    handled = changes | (looks if readable is not None else 0) | (_FS_IOCTL if version >= 5 else 0)
    # (Network from version 4: TCP bind and connect. Scope from 6: no signals or abstract sockets to outside.)
    attributes = _RulesetAttr(handled, 3 if version >= 4 else 0, 3 if version >= 6 else 0)
    size = 24 if version >= 6 else 16 if version >= 4 else 8
    ruleset = call(_LANDLOCK_CREATE, ctypes.byref(attributes), ctypes.c_size_t(size), ctypes.c_uint32(0))

    def allow(path: str, access: int) -> None:
        try:
            descriptor = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            return  # (Not there: nothing to allow.)
        try:
            if not os.path.isdir(path):  # (A file takes only a file's rights.)
                access &= _FS_EXECUTE | _FS_READ | _FS_WRITE | _FS_TRUNCATE | _FS_IOCTL
            rule = _PathAttr(access & handled, descriptor)
            call(_LANDLOCK_ADD, ctypes.c_int(ruleset), ctypes.c_int(1), ctypes.byref(rule), ctypes.c_uint32(0))
        finally:
            os.close(descriptor)
    try:
        for folder in writable:
            allow(folder, looks | changes)
        allow(os.devnull, looks | changes | _FS_IOCTL)
        for folder in readable or ():
            allow(folder, looks)
        if libc.prctl(38, ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
            raise BarrierUnavailable("PR_SET_NO_NEW_PRIVS was refused")
        call(_LANDLOCK_RESTRICT, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    finally:
        os.close(ruleset)
    _filter_calls(metadata=readable is None)  # (SQLite sets the mode of a file it makes beside a database.)
    return Barrier("Landlock", True, readable is not None, True)


# macOS: sandbox-exec

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Set for a process started through ``wrapped``, which then knows it is closed in.
SANDBOXED_ENV = "HELAB_HEADLESS_SANDBOXED"
# Fonts, the system's log and names of users.
_MAC_SERVICES = ("com.apple.fonts", "com.apple.FontObjectsServer", "com.apple.FontServer", "com.apple.logd", "com.apple.system.logger",
                 "com.apple.diagnosticd", "com.apple.system.notification_center", "com.apple.system.opendirectoryd.libinfo",
                 "com.apple.bsd.dirhelper")


def _quoted(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(writable: Sequence[str], readable: Sequence[str] | None) -> str:
    """The profile ``sandbox-exec`` gets: later rules win. ``readable`` None: reads aren't limited."""
    def under(paths: Iterable[str]) -> str:
        return " ".join(f"(subpath {_quoted(os.path.realpath(path))})" for path in paths)
    rules = ["(version 1)", "(allow default)", "(deny network*)", "(deny process-fork)", "(deny file-write*)",
             "(deny signal)", "(allow signal (target self))"]
    # (Other programs act for one that asks: they start a third, or write its preferences, HeLab's settings with them. So only the
    # few are reached that a process without a window needs.)
    rules.append("(deny mach-lookup)")
    rules.append(f"(allow mach-lookup {' '.join(f'(global-name {_quoted(name)})' for name in _MAC_SERVICES)})")
    # (Not every macOS has a rule of each name. A second name or a clone of a file would be one in a writable folder.)
    rules += [f"(if (defined? '{name}) (deny {name}))" for name in (
        "lsopen", "appleevent-send", "job-creation", "user-preference-write", "user-preference-read", "file-link", "file-clone")]
    if readable is not None:
        # (Everything but what is named, folders' lists too. The writable folders by the same name: a rule for ``file-read-data`` is
        # asked before one for ``file-read*``, wherever it stands. A program's start reads the list of ``/``.)
        rules.append("(deny file-read-data)")
        rules.append(f'(allow file-read-data (literal "/") (literal "/dev/null") (literal "/dev/dtracehelper") '
                     f'{under([*readable, *writable])})')
        # (Another program's command line and environment, where a key can be.)
        rules += ["(if (defined? 'process-info*) (deny process-info*))", "(if (defined? 'process-info*) (allow process-info* (target self)))",
                  "(if (defined? 'sysctl-name-prefix) (deny sysctl-read (sysctl-name-prefix \"kern.procargs\")))"]
    rules.append(f'(allow file-read* file-write* {under(writable)} (literal "/dev/null") (literal "/dev/dtracehelper"))')
    # (The folders themselves stay where they are: a link in one's place would have the next process write where it leads.)
    rules.append(f"(deny file-write-unlink {' '.join(f'(literal {_quoted(os.path.realpath(path))})' for path in writable)})")
    return "\n".join(rules)


def wrapped(command: Sequence[str], writable: Sequence[str], readable: Sequence[str] | None) -> tuple[list[str], dict[str, str]]:
    """The command that starts ``command`` closed in, and what to add to its environment. The command itself
    everywhere but on a Mac (elsewhere the process closes itself in, ``close_in``)."""
    if sys.platform != "darwin" or not os.path.exists(SANDBOX_EXEC):
        return list(command), {}
    return ([SANDBOX_EXEC, "-p", sandbox_profile(writable, readable), *command],
            {SANDBOXED_ENV: "1"})


# Windows: a low integrity level, and a job that allows one process

def _need(ok: Any, what: str) -> None:
    if sys.platform == "win32" and not ok:
        raise BarrierUnavailable(f"{what}: {ctypes.FormatError(ctypes.get_last_error()).strip()}")


def _label(paths: Iterable[str], level: str) -> None:
    """Give ``paths`` (and what is made in them) the integrity level ``level`` (``LW`` low, ``ME`` the usual one)."""
    if sys.platform != "win32":
        raise BarrierUnavailable("not Windows")
    from ctypes import wintypes
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    _need(convert(f"S:(ML;OICI;NW;;;{level})", 1, ctypes.byref(descriptor), None), "the folder's label")
    get_sacl = advapi32.GetSecurityDescriptorSacl
    get_sacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p),
                         ctypes.POINTER(wintypes.BOOL)]
    present, defaulted, sacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
    _need(get_sacl(descriptor, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)), "the folder's label")
    set_info = advapi32.SetNamedSecurityInfoW
    set_info.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p]
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    try:
        # (Of the list that also holds what is audited, only the label is replaced: LABEL_SECURITY_INFORMATION.)
        for path in paths:
            if code := set_info(ctypes.create_unicode_buffer(path), 1, 0x10, None, None, None, sacl):
                raise BarrierUnavailable(f"the folder's label: {ctypes.FormatError(code).strip()}")
    finally:
        free(descriptor)


def level_in(entries: bytes) -> int | None:
    """The integrity level (the last number of its SID) that a system access list gives; None without one. ``entries`` is the
    whole ``ACL``. Other entries (what is audited) are passed over, and a label that is only for what is made inside."""
    if len(entries) < 8:
        return None
    size, count = min(int.from_bytes(entries[2:4], "little"), len(entries)), int.from_bytes(entries[4:6], "little")
    place = 8
    for _ in range(count):
        length = int.from_bytes(entries[place + 2:place + 4], "little")
        if length < 4 or place + length > size:
            break
        kind, flags, sid = entries[place], entries[place + 1], entries[place + 8:place + length]
        # (SYSTEM_MANDATORY_LABEL_ACE_TYPE; not INHERIT_ONLY_ACE; S-1-16-<level>.)
        if kind == 0x11 and not flags & 0x08 and len(sid) >= 12 and sid[:8] == bytes((1, 1, 0, 0, 0, 0, 0, 16)):
            return int.from_bytes(sid[8:12], "little")
        place += length
    return None


def is_low(path: str) -> bool:
    """Windows: whether ``path`` has the low label, so a process closed in here could change it."""
    if sys.platform != "win32":
        return False
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_info = advapi32.GetNamedSecurityInfoW
    get_info.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32, *[ctypes.c_void_p] * 5]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    if code := get_info(path, 1, 0x10, None, None, None, ctypes.byref(sacl), ctypes.byref(descriptor)):
        if code in (2, 3):  # (Not there.)
            return False
        raise BarrierUnavailable(f"the folder's label: {ctypes.FormatError(code).strip()}")
    try:
        if not sacl.value:
            return False
        level = level_in(ctypes.string_at(sacl.value, int.from_bytes(ctypes.string_at(sacl.value + 2, 2), "little")))
        return level is not None and level <= 0x1000
    finally:
        kernel32.LocalFree(descriptor)


def usual_label(folder: str) -> int:
    """Windows: give ``folder`` and everything in it the usual integrity level back, where it has the low one; how many had.
    Only a trial version from before release marked HeLab's cache low."""
    if not is_low(folder):
        return 0
    inside = [os.path.join(place, name) for place, folders, files in os.walk(folder) for name in (*folders, *files)]
    _label([folder], "ME")  # (What inherited the low label follows.)
    left = [path for path in inside if is_low(path)]
    _label(left, "ME")
    return 1 + len(left)


def one_process() -> None:
    """Windows: a job that lets this process start no other, for good (``JOB_OBJECT_LIMIT_ACTIVE_PROCESS``)."""
    if sys.platform != "win32":
        raise BarrierUnavailable("not Windows")
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class BasicLimits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("least", ctypes.c_size_t), ("most", ctypes.c_size_t), ("processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    _need(job, "the job")
    limits = BasicLimits(flags=0x8, processes=1)
    _need(kernel32.SetInformationJobObject(job, 2, ctypes.byref(limits), ctypes.sizeof(limits)), "the job")
    _need(kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()), "the job")
    # (The job lasts as long as the process. Closed: with the handle, code in the process could take the limit off.)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _need(kernel32.CloseHandle(job), "the job")


def _low_integrity(writable: Sequence[str]) -> Barrier:
    if sys.platform != "win32":
        raise BarrierUnavailable("not Windows")
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _label(writable, "LW")
    one_process()

    # The process's own level, last: S-1-16-4096.
    class Label(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]
    sid = ctypes.c_void_p()
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _need(advapi32.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)), "the integrity level")
    token = wintypes.HANDLE()
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _need(advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0080 | 0x0008, ctypes.byref(token)), "the token")
    advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    label = Label(sid.value, 0x20)
    _need(advapi32.SetTokenInformation(token, 25, ctypes.byref(label), ctypes.sizeof(label) + advapi32.GetLengthSid(sid)),
         "the integrity level")
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(token)
    return Barrier("low integrity level", True, False, False)


def close_in(writable: Sequence[str], readable: Sequence[str] | None) -> Barrier:
    """Have the operating system refuse this process every write outside ``writable`` and, where it can, every
    read outside ``readable`` and ``writable`` (None: reads aren't limited, for HeLab's own code) and the network, from now on
    and for good. Call it first, before any other import: on Linux only threads started later are held.

    Raises:
        BarrierUnavailable: It can't here; nothing changed that matters.
    """
    if sys.platform == "linux":
        return _landlock(writable, readable)
    if sys.platform == "darwin":
        if os.environ.get(SANDBOXED_ENV) != "1":
            raise BarrierUnavailable("the process wasn't started through sandbox-exec")
        return Barrier("sandbox-exec", True, readable is not None, True)
    if sys.platform == "win32":
        if readable is None:
            # (HeLab's own code, which reads the cache. The low level needs its folders marked low, open then to every process
            # with that level: never those.)
            one_process()
            return Barrier("one process")
        return _low_integrity(writable)
    raise BarrierUnavailable(f"HeLab knows no way on {sys.platform}")


# Of a folder Python is installed in, what it and its packages are in: the folder itself can be ``/usr``, or a person's own.
_PYTHONS_PARTS = ("lib", "lib64", "lib32", "pyvenv.cfg", "Python", "Resources", "Frameworks")
# (Python's ``mimetypes`` stops at one that is there and can't be read.)
_MIME_TYPES = tuple(f"/etc/{place}mime.types" for place in ("", "httpd/", "httpd/conf/", "apache/", "apache2/")) \
    + tuple(f"/usr/local/{place}/mime.types" for place in ("etc", "etc/httpd/conf", "lib/netscape"))
# The system's software: libraries, fonts, time zones. Never a folder that also holds what people or services keep.
_LINUX_SYSTEM = (
    "/usr/lib", "/usr/lib64", "/usr/lib32", "/usr/share", "/usr/local/lib", "/usr/local/lib64", "/usr/local/share/fonts",
    "/lib", "/lib64", "/lib32", "/nix/store",
    "/etc/ld.so.cache", "/etc/fonts", "/var/cache/fontconfig", "/etc/localtime", "/etc/os-release",
    "/etc/ssl/openssl.cnf", "/etc/pki/tls/openssl.cnf", *_MIME_TYPES,
    # (Of /proc, this process's own folder and the computer's facts: never another process's.)
    "/proc/self", "/proc/cpuinfo", "/proc/meminfo", "/proc/stat", "/proc/filesystems", "/proc/sys/vm/overcommit_memory",
    "/sys/devices/system", "/dev/urandom", "/dev/random")
_MAC_SYSTEM = (
    "/System/Library", "/System/Cryptexes", "/System/iOSSupport", "/System/Volumes/Preboot", "/Library/Apple", "/Library/ColorSync",
    "/Library/Fonts",
    "/usr/lib", "/usr/share", "/private/var/db/dyld", "/private/var/db/timezone", "/private/etc/ssl/openssl.cnf", *_MIME_TYPES,
    # (What Homebrew's and MacPorts' Python links to: not their ``etc`` and ``var``, where services keep databases.)
    *(f"{place}/{part}" for place in ("/opt/homebrew", "/usr/local") for part in ("Cellar", "Frameworks", "lib", "opt")),
    "/opt/local/lib", "/opt/local/libexec", "/opt/local/Library/Frameworks",
    "/dev/urandom", "/dev/random", "/dev/zero", "/dev/autofs_nowait")


def _import_roots() -> list[str]:
    """Where Python, its packages, HeLab and the system's libraries are: what any process needs to read."""
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    roots = [*(os.path.join(prefix, part) for prefix in (sys.prefix, sys.base_prefix, sys.exec_prefix) for part in _PYTHONS_PARTS),
             sys.executable, getattr(sys, "_base_executable", ""), os.path.join(here, "helab"),
             *(entry for entry in sys.path if entry and os.path.isabs(entry) and "site-packages" in entry)]
    if bundle := getattr(sys, "_MEIPASS", ""):
        roots.append(str(bundle))
        # (macOS: the app's data files are in Contents/Resources, linked to from the folder of its libraries.)
        contents = os.path.dirname(os.path.dirname(os.path.realpath(sys.executable)))
        if sys.platform == "darwin" and os.path.basename(contents) == "Contents":
            roots.append(contents)
    roots += _LINUX_SYSTEM if sys.platform == "linux" else _MAC_SYSTEM if sys.platform == "darwin" else ()
    return list(dict.fromkeys(os.path.realpath(root) for root in roots if root and os.path.exists(root)))


def readable_here(*folders: str) -> list[str]:
    """What a compute process may read: Python and its packages, the system's libraries, and ``folders``."""
    return [*_import_roots(), *(os.path.realpath(folder) for folder in folders)]

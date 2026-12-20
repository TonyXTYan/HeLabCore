from __future__ import annotations
import hashlib
import importlib.machinery
import importlib.util
import inspect
import logging
import os
import sys
import sysconfig
import time
import traceback
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import invalidate_caches
from typing import Any, Dict, List, Optional, Tuple, Type

from types import ModuleType

from helab.analysis.identity import file_hash
from helab.scripts.base import HelabAnalysisScript, ScriptMetadata


def _described(error: BaseException) -> str:
    """An import's failure for one line: a syntax error with its kind and place, as Python writes it
    ("SyntaxError: invalid syntax (counts.py, line 12)"), else its message."""
    if isinstance(error, SyntaxError):
        return f"{type(error).__name__}: {error}"
    return str(error)


# The script modules being imported now (``_importing``), to refuse an overlapping load of one.
_IMPORTING: set[str] = set()


@contextmanager
def _importing(name: str, module: ModuleType) -> Iterator[None]:
    """``module`` in ``sys.modules`` under ``name`` while its file runs, then whatever held ``name``
    before put back (normally nothing), whether it loaded or failed.

    Python's own machinery expects a module being imported to be in ``sys.modules``: a ``@dataclass``
    in a file with ``from __future__ import annotations`` looks its module up there as the class is
    made, and fails without it. Afterwards the module isn't left there: a script is loaded from its
    file, not imported, and its name is its file's name only, so two folders' ``analysis.py`` would
    otherwise share one entry, and a reload would find the old one. (So ``typing.get_type_hints``
    can't resolve a script class's string annotations later; HeLab never asks for them.)

    Loads run one at a time (the GUI thread loads and reloads the folders); a second load of the same
    name while one runs is refused here rather than waited for, so it can't replace the entry the
    first one is using."""
    if name in _IMPORTING:
        raise ScriptLoadError(f"{name} is already being loaded")
    previous = sys.modules.get(name)
    held = name in sys.modules
    _IMPORTING.add(name)
    sys.modules[name] = module
    try:
        yield
    finally:
        if held and previous is not None:
            sys.modules[name] = previous
        else:
            sys.modules.pop(name, None)
        _IMPORTING.discard(name)


class ScriptLoadError(Exception):
    """Raised when there is an error loading a script; ``details`` is its traceback ("": none)."""

    def __init__(self, message: str, details: str = "") -> None:
        super().__init__(message)
        self.details = details


@dataclass(frozen=True)
class LoadError:
    """A script file (or a remembered folder) that didn't load: what the Scripts panel shows, one
    line (``line``) with the traceback in its tooltip (``details``)."""
    path: str
    message: str
    details: str = ""

    def line(self) -> str:
        return f"{os.path.basename(self.path) or self.path}: {self.message}"


NO_SCRIPT = "No HelabAnalysisScript subclass found"  # (A file without script classes.)
Stamp = Tuple[Tuple[str, int, int], ...]  # (file, size, modification time in ns) of each file


def _normal(path: str) -> str:
    return os.path.normpath(os.path.abspath(path))


def _protected_roots() -> Tuple[str, ...]:
    """Folders whose modules a reload never unloads, even inside a script folder: HeLab's package and
    the interpreter's standard library and site-packages."""
    roots = {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}  # helab/
    paths = sysconfig.get_paths()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        if paths.get(key):
            roots.add(paths[key])
    return tuple(sorted(_normal(root) for root in roots))


def _inside(path: str, folder: str) -> bool:
    """Whether ``path`` is ``folder`` or below it (as the OS compares names)."""
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _same(first: str, second: str) -> bool:
    return os.path.normcase(first) == os.path.normcase(second)


def _source_file(module: object) -> str:
    """A module's file, normalised ("" if it has none: a namespace package, a built-in)."""
    try:
        file = getattr(module, "__file__", None)
    except Exception:  # (A module object with an odd ``__getattr__``.)
        return ""
    return _normal(file) if isinstance(file, str) and file else ""


# The user's script folders (and below), whose modules import from source alone (``_SourceOnlyLoader``).
_SOURCE_ONLY: set[str] = set()
# The SHA-256 of each source ``_SourceOnlyLoader`` read (normcase path): the code that ran, hashed without
# another read of its file (GT-6). Written by whichever thread imports (a helper imported in ``compute`` too).
_READ_DIGESTS: Dict[str, str] = {}
# A folder's test import's reads (``FolderReads``) are used for its import this long after they were taken;
# older, or missing, the import reads the folder as before.
READS_SECONDS = 10.0
READ_FILES = 2000  # A folder with more files than this answers no reads (the answer stays small).


@dataclass(frozen=True)
class FolderReads:
    """What a folder's test import read (``helab.scripts.probe``), so the GUI's import of it right after doesn't
    list, stat and hash the folder again on the GUI thread (GT-6): its ``.py`` names, and for those and its helper
    modules' files (normcase path) their size, modification time (ns) and SHA-256. No file's bytes."""
    folder: str
    taken_at: float  # time.time()
    names: Tuple[str, ...]
    files: Dict[str, Tuple[int, int, str]]

    def to_json(self) -> Dict[str, Any]:
        return {"folder": self.folder, "taken_at": self.taken_at, "names": list(self.names),
                "files": {path: list(entry) for path, entry in self.files.items()}}

    @staticmethod
    def from_json(value: object) -> Optional["FolderReads"]:
        """The reads in a probe's answer, None if absent or malformed."""
        try:
            assert isinstance(value, dict)
            names, files = value["names"], value["files"]
            assert isinstance(names, list) and isinstance(files, dict) and len(files) <= READ_FILES
            return FolderReads(str(value["folder"]), float(value["taken_at"]), tuple(str(name) for name in names),
                               {str(path): (int(entry[0]), int(entry[1]), str(entry[2]))
                                for path, entry in files.items()})
        except (AssertionError, KeyError, TypeError, ValueError, IndexError):
            return None

    def fresh(self, directory: str) -> bool:
        """Whether these are ``directory``'s, taken within ``READS_SECONDS``."""
        age = time.time() - self.taken_at
        return _same(self.folder, directory) and -1.0 <= age <= READS_SECONDS

    def entry(self, path: str) -> Optional[Tuple[int, int, str]]:
        return self.files.get(os.path.normcase(_normal(path)))


def _forget_digests(directory: str) -> None:
    """Drop ``directory``'s recorded digests (its files import again). Iterates a copy (one C call under the GIL):
    another folder's ``compute`` may import a helper, adding a digest from the worker thread, meanwhile (GT-26)."""
    folder = os.path.normcase(directory)
    for path in [path for path in list(_READ_DIGESTS) if _inside(path, folder)]:
        _READ_DIGESTS.pop(path, None)


def _fresh(reads: Optional[FolderReads], directory: str) -> Optional[FolderReads]:
    return reads if reads is not None and reads.fresh(directory) else None
_PROTECTED = _protected_roots()


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Imports a module of a user's script folder from its source, never from ``__pycache__`` and
    never writing one: Python checks a cached ``.pyc`` by the source's whole-second time and size, so
    an edit saved within a second of the last load (``VALUE = 1`` to ``VALUE = 2``) would reload the
    old code; and HeLab writes nothing into the user's folders."""

    def get_code(self, fullname: str) -> Any:
        path = self.get_filename(fullname)
        data = self.get_data(path)
        _READ_DIGESTS[os.path.normcase(_normal(path))] = hashlib.sha256(data).hexdigest()
        return self.source_to_code(data, path)


def _source_only_finder(path: str) -> importlib.machinery.FileFinder:
    """``sys.path_hooks``' entry for the user's script folders and their packages (others: the next hook)."""
    if not isinstance(path, str) or not path:
        raise ImportError("not a script folder")
    path = _normal(path)
    # (Never the interpreter's or HeLab's folders inside a script folder: their modules aren't helpers.)
    if not any(_inside(path, folder) for folder in _SOURCE_ONLY) or any(_inside(path, root) for root in _PROTECTED):
        raise ImportError("not a script folder")
    return importlib.machinery.FileFinder(
        path, (importlib.machinery.ExtensionFileLoader, importlib.machinery.EXTENSION_SUFFIXES),
        (_SourceOnlyLoader, importlib.machinery.SOURCE_SUFFIXES))


def _source_only(directory: str) -> None:
    """Import ``directory``'s modules (and its packages') from source from now on."""
    _SOURCE_ONLY.add(directory)
    if _source_only_finder not in sys.path_hooks:
        sys.path_hooks.insert(0, _source_only_finder)
    for entry in [entry for entry in sys.path_importer_cache if isinstance(entry, str) and entry
                  and _inside(_normal(entry), directory)]:
        del sys.path_importer_cache[entry]  # (Finders made before: the hook makes them again.)


class ScriptsManager:
    """Manages loading and organizing HeLab analysis scripts.

    This class is responsible for:
    1. Loading Python script files containing HeLab analysis scripts
    2. Organizing scripts into groups for easy management
    3. Maintaining metadata about each script
    4. Providing access to script classes and their metadata
    5. Reloading the user's script folders (live scripts): their scripts and helper modules

    The manager maintains three main data structures:
    - _scripts: Maps script ids to script classes
    - _metadata: Maps script ids to script metadata
    - _groups: Maps group names to lists of script ids

    A script id uniquely identifies a HelabAnalysisScript subclass, since a
    single file may define more than one script class (and thus share a
    file_path).

    Scripts must be subclasses of HelabAnalysisScript and provide valid metadata
    through the get_metadata() method including a name and group.

    **The user's folders** (``folders``: those loaded with Load Scripts…) are recorded, and each is
    on ``sys.path`` while it is loaded, at its end (HeLab's and installed modules keep their names),
    so a script imports modules beside it (``import helpers``), at import or later in ``compute``.
    Those are the folder's **helper modules** (``helper_modules``): every ``sys.modules`` entry whose
    file is inside the folder, never HeLab's own nor the interpreter's (``_protected_roots``), even
    when the folder holds them. Loading a folder again (``load_directory``, ``reload``) unloads its
    helper modules first, so they import fresh from disk with its scripts. HeLab's bundled
    analyses (``load_module``) are never reloaded. The folder's modules (its scripts too) import
    from their source alone, never a ``__pycache__`` (``_SourceOnlyLoader``). When a folder's files imported helper modules,
    each of its scripts records as its ``file_hash`` the hash of its file's hash and every helper
    module's (D1: a helper's change is new code too, for result reuse and presets' notes).

    What didn't load is kept (``errors``) with its traceback, for the Scripts panel.
    """

    def __init__(self) -> None:
        self._scripts: Dict[str, Type[HelabAnalysisScript]] = {}
        self._metadata: Dict[str, ScriptMetadata] = {}
        self._groups: Dict[str, List[str]] = {}  # group -> list of script paths
        self._folders: List[str] = []  # The user's folders, as added (normalised)
        # A session-only selection limits every stage, including stale/missing probe reads.
        self._selected: Dict[str, Tuple[str, ...]] = {}
        self._preexisting_modules: Dict[str, set[str]] = {}
        self._added_paths: set[str] = set()
        self._errors: Dict[str, LoadError] = {}  # File (or folder not found) -> why it didn't load
        # Each folder's files known as helper modules (by an import now or before): a helper whose script
        # fails to import isn't imported, and isn't a failure either.
        self._helper_files: Dict[str, Dict[str, str]] = {}  # Folder (normcase) -> {normcase file: file}
        self._loaded_at: Dict[str, float] = {}  # Script id -> when its code was loaded (wall clock)
        # Every class loaded from a user folder, this load's and earlier ones' while alive -> its folder.
        self._class_folders: "weakref.WeakKeyDictionary[type, str]" = weakref.WeakKeyDictionary()
        self._protected = _PROTECTED
        # While ``load_directory`` loads a file: its folder's fresh test-import reads (``FolderReads``), or None.
        self._reads: Optional[FolderReads] = None

    # The user's folders (live scripts)

    @staticmethod
    def normal(directory: str) -> str:
        """A folder's path as the manager records it."""
        return _normal(directory)

    def select_files(self, directory: str, names: Tuple[str, ...]) -> None:
        """Limit a directory to explicitly trusted Python entry points for this session."""
        if not names or any(os.path.basename(name) != name or not name.endswith(".py") for name in names):
            raise ValueError("Choose Python files directly inside the script folder")
        key = os.path.normcase(_normal(directory))
        # A file may live directly in a broad directory such as the user's home.
        # Leave modules already there alone, but include later imports during compute.
        if key not in self._selected:
            self._preexisting_modules[key] = set(self.helper_modules(directory))
        self._selected[key] = tuple(sorted(set(names)))

    def selected_files(self, directory: str) -> Tuple[str, ...]:
        """Selected entry points, or an empty tuple for a whole folder."""
        return self._selected.get(os.path.normcase(_normal(directory)), ())

    def _entries(self, directory: str, reads: Optional[FolderReads]) -> Tuple[str, ...]:
        selected = self.selected_files(directory)
        if selected:
            return selected
        return reads.names if reads is not None else tuple(os.listdir(directory))

    def folders(self) -> List[str]:
        """The user's script folders loaded (or tried) so far, in the order added."""
        return list(self._folders)

    def errors(self) -> List[LoadError]:
        """What didn't load: each file (or a folder not found), in path order."""
        return [self._errors[path] for path in sorted(self._errors)]

    def folder_of(self, script_id: str) -> str:
        """The user folder a script was loaded from ("" for HeLab's bundled analyses, or not loaded)."""
        directory = os.path.dirname(script_id.rpartition("::")[0])
        return next((folder for folder in self._folders if _same(folder, directory)), "")

    def script_ids(self, directory: str) -> List[str]:
        """The ids of the scripts loaded from ``directory`` (by the file each was loaded from, its id's
        first part, not the path its metadata gives, which a script may set to anything)."""
        directory = _normal(directory)
        return [script_id for script_id in self._metadata
                if _same(os.path.dirname(script_id.rpartition("::")[0]), directory)]

    def class_folder(self, script_class: type) -> str:
        """The user folder a script class was loaded from, by this load or an earlier one ("": a bundled
        analysis', or unknown)."""
        return self._class_folders.get(script_class, "")

    def loaded_at(self, script_id: str) -> float:
        """When the script's code was loaded (wall clock; 0: unknown)."""
        return self._loaded_at.get(script_id, 0.0)

    def helper_modules(self, directory: str) -> Dict[str, str]:
        """The folder's helper modules now: name -> file (``sys.modules`` entries whose file is inside
        it, never ``helab``'s, the standard library's or site-packages')."""
        directory = _normal(directory)
        found: Dict[str, str] = {}
        preexisting = self._preexisting_modules.get(os.path.normcase(directory))
        for name, module in list(sys.modules.items()):
            if preexisting is not None and name in preexisting:
                continue
            if name == "helab" or name.startswith("helab."):
                continue
            file = _source_file(module)
            if file and _inside(file, directory) and not any(_inside(file, root) for root in self._protected):
                found[name] = file
        return found

    def watched_files(self, directory: str, reads: Optional[FolderReads] = None) -> List[str]:
        """The files whose change reloads ``directory``: its ``.py`` files and its helper modules'. ``reads``:
        its test import's, used instead of listing it while fresh."""
        directory = _normal(directory)
        fresh = _fresh(reads, directory)
        try:
            names = self._entries(directory, fresh)
        except OSError:
            names = ()
        files = {os.path.join(directory, name) for name in names if name.endswith(".py")}
        known = self._helper_files.get(os.path.normcase(directory), {})
        return sorted(files | set(self.helper_modules(directory).values())
                      | {file for file in known.values() if self._is_file(file, fresh)})

    @staticmethod
    def _is_file(path: str, reads: Optional[FolderReads]) -> bool:
        return (reads is not None and reads.entry(path) is not None) or os.path.isfile(path)

    @staticmethod
    def stamp(files: List[str], reads: Optional[FolderReads] = None) -> Stamp:
        """Each file's (path, size, modification time in ns); one that can't be statted is left out. ``reads``:
        a folder's test import's, whose stats are used for its files (caller checks they're fresh)."""
        stamps = []
        for file in files:
            entry = reads.entry(file) if reads is not None else None
            if entry is not None:
                stamps.append((file, entry[0], entry[1]))
                continue
            try:
                status = os.stat(file)
            except OSError:
                continue
            stamps.append((file, status.st_size, status.st_mtime_ns))
        return tuple(stamps)

    def folder_reads(self, directory: str) -> Optional[FolderReads]:
        """What the GUI's import of ``directory`` would read again, from this (the test import's) process:
        ``FolderReads``; None if it can't be listed or has over ``READ_FILES`` files."""
        directory = _normal(directory)
        try:
            names = sorted(name for name in self._entries(directory, None) if name.endswith(".py"))
        except OSError:
            return None
        paths = [os.path.join(directory, name) for name in names] + self._know_helpers(directory)
        if len(paths) > READ_FILES:
            return None
        taken_at = time.time()  # (Before the stats: the reads are as old as their oldest.)
        files: Dict[str, Tuple[int, int, str]] = {}
        for path in paths:
            try:
                status = os.stat(path)
            except OSError:
                continue
            digest = _READ_DIGESTS.get(os.path.normcase(_normal(path))) or file_hash(path)
            files[os.path.normcase(_normal(path))] = (status.st_size, status.st_mtime_ns, digest)
        return FolderReads(directory, taken_at, tuple(names), files)

    def add_folder(self, directory: str, reads: Optional[FolderReads] = None) -> bool:
        """Record a user folder and load it. A folder that isn't there (or can't be listed) is recorded with
        an error ("folder not found"; it loads on a later ``reload`` once it is back). Whether it loaded.
        ``reads``: its test import's (``FolderReads``), used while fresh."""
        directory = _normal(directory)
        try:
            self.load_directory(directory, reads)
        except (ValueError, OSError) as error:
            if not any(_same(folder, directory) for folder in self._folders):
                self._folders.append(directory)
            self._clear_directory_scripts(directory)
            self._clear_errors(directory)
            self._errors[directory] = LoadError(directory, "folder not found" if isinstance(error, ValueError)
                                                else f"can't be read ({error.strerror or error})")
            return False
        return True

    def skip_folder(self, directory: str, message: str, details: str = "") -> None:
        """Record a user folder that isn't imported now (Q49.3 (b): its test import in a separate process hung
        or crashed): its scripts leave the lists, its errors become this one (``message``, ``details``); its
        helper modules and place on ``sys.path`` stay as they were (nothing of it was imported)."""
        directory = _normal(directory)
        if not any(_same(folder, directory) for folder in self._folders):
            self._folders.append(directory)
        self._clear_directory_scripts(directory)
        self._clear_errors(directory)
        self._errors[directory] = LoadError(directory, message, details)

    def reload(self, folders: Optional[List[str]] = None) -> List[str]:
        """Load every user folder again (or those of ``folders``); the folders that loaded."""
        chosen = list(self._folders) if folders is None else [_normal(folder) for folder in folders]
        return [folder for folder in chosen if self.add_folder(folder)]

    def remove_folder(self, directory: str) -> None:
        """Forget a user folder: its scripts, errors and helper modules, and its place on ``sys.path``
        (its files are untouched)."""
        directory = _normal(directory)
        self._clear_directory_scripts(directory)
        self._unload_helpers(directory)
        self._clear_errors(directory)
        self._folders = [folder for folder in self._folders if not _same(folder, directory)]
        self._helper_files.pop(os.path.normcase(directory), None)
        key = os.path.normcase(directory)
        self._selected.pop(key, None)
        self._preexisting_modules.pop(key, None)
        if key in self._added_paths:
            self._added_paths.remove(key)
            sys.path[:] = [entry for entry in sys.path
                           if not (isinstance(entry, str) and entry and _same(_normal(entry), directory))]

    def load_directory(self, directory: str, reads: Optional[FolderReads] = None) -> None:
        """Load all Python files from a directory that contain valid analysis scripts.

        This method:
        1. Scans the given directory for .py files
        2. Clears any existing scripts from this directory, its errors and its helper modules
        3. Attempts to load each .py file as a script, in name order, the folder on ``sys.path``
        4. Organizes loaded scripts into groups

        Scripts must:
        - Be a .py file
        - Contain a class that inherits from HelabAnalysisScript
        - Provide valid metadata through get_metadata()

        Args:
            directory: Path to directory containing Python script files
            reads: Its test import's reads, taken in another process (``FolderReads``): while fresh, the folder
                isn't listed, statted or hashed here again (GT-6); missing or stale, it is, as before.

        Raises:
            ValueError: If directory doesn't exist
            ScriptLoadError: If script loading fails
        """
        fresh = _fresh(reads, _normal(directory))
        if fresh is None and not os.path.isdir(directory):
            raise ValueError(f"Not a directory: {directory}")

        # Normalize so re-loading the same directory via a differently
        # spelled (but equivalent) path is recognized as the same directory.
        directory = _normal(directory)
        if not any(_same(folder, directory) for folder in self._folders):
            self._folders.append(directory)

        # Clear existing scripts from this directory, and its helper modules: they import fresh (those
        # imported since the last load, lazily in a run too, are known helpers from now on: L4).
        self._clear_directory_scripts(directory)
        self._clear_errors(directory)
        self._know_helpers(directory, fresh)
        self._unload_helpers(directory)
        _source_only(directory)
        _forget_digests(directory)
        invalidate_caches()  # (A helper file added since the last import is found.)
        if not any(isinstance(entry, str) and entry and _same(_normal(entry), directory) for entry in sys.path):
            sys.path.append(directory)
            self._added_paths.add(os.path.normcase(directory))

        failed: Dict[str, str] = {}  # Logged once the folder's helper modules are known (they aren't failures).
        for filename in sorted(self._entries(directory, fresh)):
            if not filename.endswith('.py'):
                continue

            file_path = os.path.join(directory, filename)
            self._reads = fresh
            try:
                self._load_script_file(file_path)
            except ScriptLoadError as e:
                failed[file_path] = str(e)
                self._errors[file_path] = LoadError(file_path, str(e).removeprefix("Failed to load script: "),
                                                    e.details)
            except Exception as e:
                logging.error(f"Unexpected error loading {file_path}: {e}")
                self._errors[file_path] = LoadError(file_path, f"{type(e).__name__}: {e}", traceback.format_exc())
            finally:
                self._reads = None
        # A file without scripts that the folder's scripts import (now or before) is a helper module, not a failure.
        helpers = {os.path.normcase(file) for file in self._know_helpers(directory, fresh)}
        for path, error in list(self._errors.items()):
            if os.path.normcase(path) in helpers and error.message == NO_SCRIPT:
                del self._errors[path]
        for path, message in failed.items():
            if path in self._errors:
                logging.warning(f"Failed to load script {path}: {message}")
        self._fold_helper_hashes(directory, fresh)

    def _know_helpers(self, directory: str, reads: Optional[FolderReads] = None) -> List[str]:
        """The folder's known helper files that are still there: those imported now, and those seen imported
        before (a helper a script imports only in ``compute`` is known once a run imported it)."""
        known = self._helper_files.setdefault(os.path.normcase(directory), {})
        for file in self.helper_modules(directory).values():
            known[os.path.normcase(file)] = file
        return sorted(file for file in known.values() if self._is_file(file, reads))

    @staticmethod
    def _digest(path: str, reads: Optional[FolderReads]) -> str:
        """``path``'s SHA-256: with fresh reads, from what this import read or the test import's; else read now."""
        if reads is None:
            return file_hash(path)
        entry = reads.entry(path)
        return _READ_DIGESTS.get(os.path.normcase(_normal(path))) or (entry[2] if entry else "") or file_hash(path)

    def _fold_helper_hashes(self, directory: str, reads: Optional[FolderReads] = None) -> None:
        """D1: when the folder's files imported helper modules (now, or seen before: L4), each of its scripts'
        ``file_hash`` is the hash of its file's hash and every helper's (its path in the folder, and hash)."""
        helpers = sorted((os.path.relpath(file, directory).replace(os.sep, "/"), self._digest(file, reads))
                         for file in self._know_helpers(directory, reads))
        if not helpers:
            return
        for script_id in self.script_ids(directory):
            metadata = self._metadata[script_id]
            text = "\n".join([metadata.file_hash, *(f"{name}:{digest}" for name, digest in helpers)])
            metadata.file_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _clear_errors(self, directory: str) -> None:
        for path in [path for path in self._errors
                     if _same(path, directory) or _same(os.path.dirname(path), directory)]:
            del self._errors[path]

    def _unload_helpers(self, directory: str) -> None:
        for name in self.helper_modules(directory):
            sys.modules.pop(name, None)

    def _clear_directory_scripts(self, directory: str) -> None:
        """Remove all scripts from the specified directory"""
        for script_id in self.script_ids(directory):
            self._remove_script(script_id)

    def _remove_script(self, script_id: str) -> None:
        """Remove a script and its metadata"""
        if script_id in self._scripts:
            metadata = self._metadata.get(script_id)
            if metadata and metadata.group in self._groups:
                self._groups[metadata.group].remove(script_id)
                if not self._groups[metadata.group]:
                    del self._groups[metadata.group]
            del self._scripts[script_id]
            self._loaded_at.pop(script_id, None)
            if script_id in self._metadata:
                del self._metadata[script_id]

    def _load_script_file(self, file_path: str) -> None:
        """Load and validate a single script file (``_reads``: its folder's fresh test-import reads, if any)."""
        reads = self._reads
        try:
            # Hashed before it runs: the hash identifies the code that made a result. (With fresh reads, from
            # the bytes its import read, below: no read of its own.)
            digest = file_hash(file_path) if reads is None else ""
            # Import the module
            name = f"helab.scripts.dynamic.{os.path.basename(file_path)}"
            spec = importlib.util.spec_from_file_location(name, file_path, loader=_SourceOnlyLoader(name, file_path))
            if not spec or not spec.loader:
                raise ScriptLoadError("Could not create module spec")

            module = importlib.util.module_from_spec(spec)
            with _importing(name, module):
                spec.loader.exec_module(module)
            self._register_module(module, file_path, digest or self._digest(file_path, reads))
        except (Exception, SystemExit) as e:
            # SystemExit too: a script that exits at import (sys.exit, argparse on HeLab's argv)
            # fails alone, never Load Scripts… or HeLab.
            details = traceback.format_exc()
            raise ScriptLoadError(f"Failed to load script: {e!r}" if isinstance(e, SystemExit)
                                  else f"Failed to load script: {_described(e)}", details)

    def load_module(self, module: ModuleType) -> None:
        """Register the scripts of an already imported module (HeLab's bundled analyses,
        imported normally so that packaged builds include them)."""
        file_path = os.path.normpath(os.path.abspath(module.__file__ or module.__name__))
        try:
            self._register_module(module, file_path, file_hash(file_path))
        except Exception as e:
            raise ScriptLoadError(f"Failed to load script: {e}")

    def _register_module(self, module: ModuleType, file_path: str, digest: str) -> None:
        # Find HelabAnalysisScript subclasses. A single file may define
        # more than one script class, so all matches are loaded.
        found_any = False
        abstract: List[str] = []
        for name, obj in inspect.getmembers(module):
            if (inspect.isclass(obj) and
                issubclass(obj, HelabAnalysisScript) and
                obj != HelabAnalysisScript and
                obj.__module__ == module.__name__):
                if inspect.isabstract(obj):
                    # A helper base class the file's scripts share, or a script missing a method.
                    abstract.append(f"{obj.__qualname__} (missing {', '.join(sorted(obj.__abstractmethods__))})")
                    continue

                # Create instance to get metadata
                script = obj()
                metadata = script.get_metadata()

                # Validate metadata
                if not metadata.name or not metadata.group:
                    raise ScriptLoadError("Script metadata missing name or group")

                found_any = True
                script_id = f"{file_path}::{obj.__qualname__}"
                metadata.script_id = script_id
                metadata.file_hash = digest

                # Store script class and metadata
                self._scripts[script_id] = obj
                self._metadata[script_id] = metadata
                self._loaded_at[script_id] = time.time()
                if folder := self.folder_of(script_id):
                    self._class_folders[obj] = folder

                # Update groups
                if metadata.group not in self._groups:
                    self._groups[metadata.group] = []
                self._groups[metadata.group].append(script_id)

                logging.info(f"Loaded script {metadata.name} from {file_path}")

        if not found_any:
            raise ScriptLoadError(NO_SCRIPT if not abstract
                                  else f"No complete script: abstract {'; '.join(abstract)}")
        if abstract:
            logging.info(f"Skipped abstract classes in {file_path}: {'; '.join(abstract)}")

    def get_groups(self) -> List[str]:
        """Get list of all script groups"""
        return list(self._groups.keys())

    def get_scripts_in_group(self, group: str) -> List[ScriptMetadata]:
        """Get metadata for all scripts in a group"""
        if group not in self._groups:
            return []
        return [self._metadata[path] for path in self._groups[group]]

    def get_script(self, script_id: str) -> Optional[Type[HelabAnalysisScript]]:
        """Get script class by script id"""
        return self._scripts.get(script_id)

    def get_script_metadata(self, script_id: str) -> Optional[ScriptMetadata]:
        """Get script metadata by script id"""
        return self._metadata.get(script_id)

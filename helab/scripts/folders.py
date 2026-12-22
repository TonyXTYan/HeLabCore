"""Each of the user's script folders has its own helper modules: ``import calibration`` in a script means the
``calibration.py`` beside it, whatever other script folders hold.

Python knows a module by its name alone, so two folders' ``calibration.py`` can't both be ``calibration`` in
``sys.modules``. Each folder's modules are therefore imported as submodules of a package of the folder's own,
``helab.scripts.folders.<folder's name>_<hash of its path>`` (this module is the parent of those packages). A script
still writes ``import calibration``: the code of a folder's files runs with a copy of the builtins whose
``__import__`` looks in the folder first (``ScriptFolder``). A function keeps the builtins of the module it was
defined in, so an import inside ``compute``, on any thread and at any time, finds the same folder. The finding,
loading and locking are Python's own, so packages, submodules, relative and circular imports work as usual.

What a folder's file may not replace is as it was when the folders were at the end of ``sys.path``: a file named as
a module of HeLab, the standard library or an installed package (``random.py``) isn't used, the installed one is.

A module that is neither beside the script nor installed may be in another script folder: with all of them on ``sys.path``
that worked, so it still does when only one of them has it. When several do, the import fails and names them.

Standard library only (``PURE`` in ``tests/test_headless_imports.py``)."""
from __future__ import annotations

import builtins
import hashlib
import importlib
import importlib.machinery
import json
import os
import re
import sys
import sysconfig
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import Any, Dict, List, Optional, Tuple

# A parent package without files of its own: its children are the folders' packages, put in ``sys.modules`` here.
__path__: List[str] = []
# The folders' packages for a process this one starts (``multiprocessing`` pickles a helper's function by its module's
# name): {package's name: folder}, as JSON.
ENVIRONMENT = "HELAB_SCRIPT_FOLDERS"

_PREFIX = f"{__name__}."
_real_import = builtins.__import__
_real_import_module = importlib.import_module
# Where installed modules are, before a script can add to ``sys.path``: what one folder's script adds there never
# decides what another folder's ``import`` means.
_INSTALLED_PATH = list(sys.path)
_FOLDERS: Dict[str, "ScriptFolder"] = {}  # A folder's path (normcase) -> its imports
# The user's script folders (and below), whose modules import from source alone (``_SourceOnlyLoader``).
_SOURCE_ONLY: set[str] = set()
# The SHA-256 of each source ``_SourceOnlyLoader`` read (normcase path): the code that ran, hashed without
# another read of its file (GT-6). Written by whichever thread imports (a helper imported in ``compute`` too).
_READ_DIGESTS: Dict[str, str] = {}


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


_PROTECTED = _protected_roots()


def package_name(directory: str) -> str:
    """The folder's package: its name, for reading, and a hash of its path (the same in every session)."""
    readable = re.sub(r"[^0-9A-Za-z]+", "_", os.path.basename(directory)).strip("_")[:24] or "folder"
    key = os.path.normcase(directory).encode("utf-8", "surrogatepass")
    return f"{_PREFIX}{readable}_{hashlib.sha256(key).hexdigest()[:12]}"


def _installed(name: str) -> bool:
    """Whether top-level module ``name`` is HeLab's, the standard library's or an installed package's (a folder
    without ``__init__.py`` doesn't count, nor a script folder that is on ``sys.path`` itself)."""
    for finder in list(sys.meta_path):
        find_spec = getattr(finder, "find_spec", None)
        if find_spec is None:
            continue
        spec = find_spec(name, _INSTALLED_PATH if finder is importlib.machinery.PathFinder else None)
        if spec is None or spec.loader is None:
            continue
        origin = spec.origin if spec.has_location else None
        return (not origin or not any(_inside(origin, key) for key in list(_FOLDERS))
                or any(_inside(origin, root) for root in _PROTECTED))
    return False


class _Importlib(ModuleType):
    """``importlib`` as a folder's files see it: ``import_module`` looks in the folder too; the rest is the real one."""

    def __init__(self, folder: "ScriptFolder") -> None:
        super().__init__("importlib", importlib.__doc__)
        self.import_module = folder.import_module

    def __getattr__(self, name: str) -> Any:
        return getattr(importlib, name)


class ScriptFolder:
    """The imports of one script folder (``directory``, normalised): its package's name and its files' builtins."""

    def __init__(self, directory: str) -> None:
        self.directory = directory
        self.package = package_name(directory)
        self.builtins: Dict[str, Any] = {}
        self._own: Dict[str, bool] = {}  # Top-level name -> whether it is the folder's, once settled
        self._importlib = _Importlib(self)
        self.renew()

    def renew(self) -> None:
        """Import the folder's modules anew from now on."""
        self._own.clear()
        self.builtins = {**vars(builtins), "__import__": self.import_name}
        for name in [name for name in list(sys.modules) if name == self.package or self.owns_module(name)]:
            sys.modules.pop(name, None)
        self._register()

    def _register(self) -> None:
        package = ModuleType(self.package, f"The helper modules of {self.directory}")
        package.__path__ = [self.directory]
        package.__package__ = self.package
        sys.modules[self.package] = package

    def owns_module(self, name: str) -> bool:
        """Whether ``name`` in ``sys.modules`` is one of the folder's modules."""
        return name.startswith(f"{self.package}.")

    def _finds(self, name: str) -> bool:
        """Whether ``import name`` in one of the folder's files means a module of the folder."""
        top = name.partition(".")[0]
        own = self._own.get(top)
        if own is None:
            spec = importlib.machinery.PathFinder.find_spec(f"{self.package}.{top}", [self.directory])
            own = spec is not None and not _installed(top)
            if own and spec is not None and spec.loader is None:
                # A plain subfolder: any module of that name goes first, as on ``sys.path``.
                found = importlib.machinery.PathFinder.find_spec(top)
                own = top not in sys.modules and (found is None or found.loader is None)
            if own or top in sys.modules:  # (Not there: a file added later may still be found.)
                self._own[top] = own
        if own and self.package not in sys.modules:  # (Removed from the list, its code still used by a plot.)
            _add(self)
            self._register()
        return own

    def import_name(self, name: str, globals: Optional[Mapping[str, object]] = None,
                    locals: Optional[Mapping[str, object]] = None, fromlist: Optional[Sequence[str]] = (),
                    level: int = 0) -> ModuleType:
        """``__import__`` for the folder's files."""
        package = self.package
        if level or not self._finds(name):
            try:
                module = _real_import(name, globals, locals, fromlist or (), level)
                return self._importlib if module is importlib else module
            except ModuleNotFoundError as error:
                other = self._only_other(name, error) if not level else None
                if other is None:
                    raise
                package = other
        full = f"{package}.{name}"
        if fromlist:
            return _real_import(full, globals, locals, fromlist, 0)
        _real_import_module(full)
        return sys.modules[f"{package}.{name.partition('.')[0]}"]

    def import_module(self, name: str, package: Optional[str] = None) -> ModuleType:
        """``importlib.import_module`` for the folder's files."""
        if name.startswith(".") or not self._finds(name):
            try:
                return _real_import_module(name, package)
            except ModuleNotFoundError as error:
                other = self._only_other(name, error)
                if other is None:
                    raise
                return _real_import_module(f"{other}.{name}")
        return _real_import_module(f"{self.package}.{name}")

    def _only_other(self, name: str, error: ModuleNotFoundError) -> Optional[str]:
        """After the usual import of ``name`` failed: the package of the one other script folder that has it, None if
        none does (or something else was missing); ``ImportError`` if several do."""
        top = name.partition(".")[0]
        if not top or error.name != top:
            return None
        found: List[ScriptFolder] = []
        plain_folders: List[ScriptFolder] = []
        for other in list(_FOLDERS.values()):
            spec = importlib.machinery.PathFinder.find_spec(f"{other.package}.{top}", [other.directory])
            if other is not self and spec is not None:
                (plain_folders if spec.loader is None else found).append(other)
        found = found or plain_folders  # (A subfolder without ``__init__.py`` comes last, as on ``sys.path``.)
        if len(found) > 1:
            raise ImportError(f"{top} isn't in this script's folder, and more than one other script folder has it: "
                              + ", ".join(sorted(other.directory for other in found)), name=top) from error
        return found[0].package if found else None


def _add(folder: ScriptFolder) -> None:
    _FOLDERS[os.path.normcase(folder.directory)] = folder
    _tell_children()


def _tell_children() -> None:
    if _FOLDERS:
        os.environ[ENVIRONMENT] = json.dumps({folder.package: folder.directory for folder in list(_FOLDERS.values())})
    else:
        os.environ.pop(ENVIRONMENT, None)


def folder(directory: str) -> ScriptFolder:
    """``directory``'s imports (normalised path), made the first time."""
    key = os.path.normcase(directory)
    if key not in _FOLDERS:
        _add(ScriptFolder(directory))
    return _FOLDERS[key]


def forget(directory: str) -> None:
    """Unload ``directory``'s modules and forget it. Its code still in use (an open plot's) goes on importing from
    the folder."""
    found = _FOLDERS.pop(os.path.normcase(directory), None)
    if found is not None:
        found.renew()
        sys.modules.pop(found.package, None)
        _tell_children()


def builtins_for(module: str, path: str) -> Optional[Dict[str, Any]]:
    """The builtins the module ``module`` read from ``path`` runs with: its folder's, by its package, else the
    innermost script folder it is in; None: the usual ones."""
    folders = list(_FOLDERS.values())
    found = [each for each in folders if each.owns_module(module)] or sorted(
        (each for each in folders if _inside(path, each.directory)),
        key=lambda each: len(each.directory), reverse=True)
    return found[0].builtins if found else None


def helper_name(module: str) -> str:
    """A module's name as the folder's files write it (``calibration``); another module's name as it is."""
    return plain(module) if module.startswith(_PREFIX) else module


def is_folders(module: str) -> bool:
    """Whether ``module`` is a folder's package or in one."""
    return module.startswith(_PREFIX)


def plain(text: str) -> str:
    """``text`` (an error's) with the folders' modules named as their files write them."""
    return re.sub(rf"{re.escape(_PREFIX)}\w+\.", "", text)


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Imports a module of a user's script folder from its source, never from ``__pycache__`` and
    never writing one: Python checks a cached ``.pyc`` by the source's whole-second time and size, so
    an edit saved within a second of the last load (``VALUE = 1`` to ``VALUE = 2``) would reload the
    old code; and HeLab writes nothing into the user's folders. The module runs with its script folder's
    builtins, so its imports look beside it (``ScriptFolder``)."""

    def get_code(self, fullname: str) -> Any:
        path = self.get_filename(fullname)
        data = self.get_data(path)
        _READ_DIGESTS[os.path.normcase(_normal(path))] = hashlib.sha256(data).hexdigest()
        return self.source_to_code(data, path)

    def exec_module(self, module: ModuleType) -> None:
        own = builtins_for(module.__name__, _normal(self.path))
        if own is not None:
            module.__dict__["__builtins__"] = own
        super().exec_module(module)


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


def import_from_source(directory: str) -> None:
    """Make ``directory`` a script folder: its files import from source, and look for modules in it first."""
    directory = _normal(directory)
    _source_only(directory)
    folder(directory)


def _from_parent() -> None:
    """In a process started by one with script folders: the same folders, so that a helper's function sent to it is
    found."""
    try:
        told = json.loads(os.environ.get(ENVIRONMENT, "{}"))
        directories = [str(directory) for directory in told.values()]
    except (AttributeError, ValueError):
        return
    for directory in directories:
        import_from_source(directory)


_from_parent()

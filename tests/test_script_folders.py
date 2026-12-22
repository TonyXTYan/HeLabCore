"""Each script folder has its own helper modules (``helab.scripts.folders``): ``import calibration`` in a script is
the ``calibration.py`` beside it, whatever other script folders hold, in what order they load, and whether the import
runs at load or later in ``compute``. Folders are written into ``tmp_path``.
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from helab.analysis.result_codec import type_name
from helab.scripts import folders
from helab.scripts.scripts_manager import NO_SCRIPT, LoadError, ScriptsManager
from test_scripts_folder import write
from test_scripts_reload import helper_of, restored_imports, uses, value_of  # noqa: F401  (a fixture)

pytestmark = pytest.mark.usefixtures("restored_imports")

# Every way a script may reach its helper: at its top, through another helper, and in ``compute``.
EVERY_IMPORT = '''
import calibration
import calibration as renamed
from calibration import VALUE
import through

class Uses(DatasetAnalysis):
    def get_metadata(self) -> ScriptMetadata:
        return self.create_metadata("Uses", "test", "Lab", __file__, "lab.uses", "1")

    def get_actions(self) -> List[str]:
        return ["Plot"]

    def compute(self, action_name: str, context: AnalysisContext) -> Any:
        import importlib
        import calibration as later
        import only_later
        from importlib import import_module
        return {calibration.VALUE, renamed.VALUE, VALUE, through.VALUE, later.VALUE, only_later.VALUE,
                importlib.import_module("calibration").VALUE, import_module("only_later").VALUE,
                __import__("calibration").VALUE}

    def render(self, result: AnalysisResult, parent: Optional[QWidget] = None) -> QWidget:
        return QLabel(str(result.data), parent)
'''


def lab_folder(folder: Path, value: object) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calibration.py").write_text(f"VALUE = {value!r}\n")
    (folder / "through.py").write_text("from calibration import VALUE\n")
    (folder / "only_later.py").write_text("import calibration\nVALUE = calibration.VALUE\n")
    write(folder, "uses.py", EVERY_IMPORT)
    return folder


def loaded(*directories: Path) -> ScriptsManager:
    manager = ScriptsManager()
    for directory in directories:
        manager.load_directory(str(directory))
    assert failures(manager) == []
    return manager


def failures(manager: ScriptsManager) -> list[LoadError]:
    """What didn't load, but for a helper only ``compute`` imports, listed until a run has."""
    return [error for error in manager.errors() if error.message != NO_SCRIPT]


def file_hash_of(manager: ScriptsManager, folder: Path) -> str:
    metadata = manager.get_script_metadata(f"{folder / 'uses.py'}::Uses")
    assert metadata is not None
    return metadata.file_hash


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")])
def test_two_folders_with_a_helper_of_one_name_each_use_their_own(tmp_path: Path, order: tuple[str, str]) -> None:
    alice, bob = lab_folder(tmp_path / "alice", 1), lab_folder(tmp_path / "bob", 2)
    manager = loaded(*(tmp_path / name for name in order))
    assert value_of(manager, alice) == {1} and value_of(manager, bob) == {2}
    # One is edited and reloaded: the other keeps its own modules, those imported in a run too.
    kept = helper_of(alice, "calibration")
    (bob / "calibration.py").write_text("VALUE = 3\n")
    assert manager.reload([str(bob)]) == [str(bob)] and failures(manager) == []
    assert value_of(manager, alice) == {1} and value_of(manager, bob) == {3}
    assert helper_of(alice, "calibration") is kept
    # And one is removed.
    manager.remove_folder(str(alice))
    assert value_of(manager, bob) == {3}
    assert "calibration" not in sys.modules


def test_each_scripts_hash_has_its_own_folders_helpers(tmp_path: Path) -> None:
    folder_paths = []
    for name, value in (("alice", 1), ("bob", 2)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "calibration.py").write_text(f"VALUE = {value}\n")
        uses(tmp_path / name, "calibration")
        folder_paths.append(tmp_path / name)
    alice, bob = folder_paths
    manager = loaded(alice, bob)
    for folder in (alice, bob):
        assert manager.helper_modules(str(folder)) == {"calibration": str(folder / "calibration.py")}
        assert str(folder / "calibration.py") in manager.watched_files(str(folder))
        script, helper = (hashlib.sha256((folder / name).read_bytes()).hexdigest()
                          for name in ("uses.py", "calibration.py"))
        assert file_hash_of(manager, folder) == hashlib.sha256(f"{script}\ncalibration.py:{helper}".encode()).hexdigest()
    before = file_hash_of(manager, alice), file_hash_of(manager, bob)
    (bob / "calibration.py").write_text("VALUE = 3\n")
    manager.reload()
    assert file_hash_of(manager, alice) == before[0] and file_hash_of(manager, bob) != before[1]


def test_imports_in_runs_on_several_threads_stay_apart(tmp_path: Path) -> None:
    """As several plots' first runs: every ``compute`` imports its folder's module for the first time at once."""
    directories = [lab_folder(tmp_path / f"folder{number}", number) for number in range(6)]
    manager = loaded(*directories)
    start = threading.Barrier(len(directories) * 3)
    seen: dict[tuple[int, int], object] = {}

    def run(number: int, turn: int) -> None:
        start.wait(timeout=60)
        seen[number, turn] = value_of(manager, directories[number])
    threads = [threading.Thread(target=run, args=(number, turn)) for number in range(6) for turn in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert seen == {(number, turn): {number} for number in range(6) for turn in range(3)}


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")])
def test_helper_packages_submodules_relative_and_circular_imports(tmp_path: Path, order: tuple[str, str]) -> None:
    for name in order:
        package = tmp_path / name / "tools"
        (package / "deep").mkdir(parents=True)
        (tmp_path / name / "calibration.py").write_text(f"import tools\nNAME = {name!r}\n\ndef fit():\n"
                                                        "    return tools.fit.NAME\n")
        (package / "__init__.py").write_text("from . import fit\n")
        (package / "fit.py").write_text("import calibration\nfrom .deep.inner import NAME\n\n"
                                        "def name():\n    return calibration.NAME\n")
        (package / "deep" / "inner.py").write_text(f"NAME = {name!r}\n")  # (A plain subfolder, without __init__.py.)
        (tmp_path / name / "first.py").write_text("import second\nNAME = 'first'\n")
        (tmp_path / name / "second.py").write_text("import first\n\ndef name():\n    return first.NAME\n")
        write(tmp_path / name, "uses.py", '''
import calibration
import first
import tools.deep.inner
import tools.fit as fit
from tools import fit as same
from tools.deep.inner import NAME
import os.path, xml.dom

class Uses(DatasetAnalysis):
    def get_metadata(self) -> ScriptMetadata:
        return self.create_metadata("Uses", "test", "Lab", __file__, "lab.uses", "1")

    def get_actions(self) -> List[str]:
        return ["Plot"]

    def compute(self, action_name: str, context: AnalysisContext) -> Any:
        assert fit is same is tools.fit and os.path.sep and xml.dom.Node and first.second.name() == "first"
        return {calibration.NAME, calibration.fit(), fit.name(), NAME, tools.deep.inner.NAME}

    def render(self, result: AnalysisResult, parent: Optional[QWidget] = None) -> QWidget:
        return QLabel(str(result.data), parent)
''')
    manager = loaded(*(tmp_path / name for name in order))
    for name in order:
        assert value_of(manager, tmp_path / name) == {name}
        assert {"tools", "tools.fit", "tools.deep.inner"} <= set(manager.helper_modules(str(tmp_path / name)))


def test_the_standard_library_and_installed_packages_keep_their_names(tmp_path: Path) -> None:
    """A folder's ``random.py`` or ``packaging.py`` isn't used, as when the folders were at the end of ``sys.path``."""
    import packaging
    import random
    for name in ("random", "packaging"):
        (tmp_path / f"{name}.py").write_text("raise RuntimeError('ran')\n")
    (tmp_path / "helper.py").write_text("import packaging, random\nVALUE = (random, packaging)\n")
    uses(tmp_path, "helper")
    manager = ScriptsManager()
    manager.load_directory(str(tmp_path))
    assert value_of(manager, tmp_path) == (random, packaging)
    assert list(manager.helper_modules(str(tmp_path))) == ["helper"]


def test_a_helper_only_another_folder_has_is_used_and_one_several_have_is_an_error(tmp_path: Path) -> None:
    """With every folder on ``sys.path``, a script could use a helper of another loaded folder: it still can, unless
    which one is meant isn't clear."""
    first, second, user = (tmp_path / name for name in ("first", "second", "user"))
    for folder in (first, second, user):
        folder.mkdir()
    (first / "lab_shared_a.py").write_text("import lab_inner_a\nVALUE = lab_inner_a.VALUE\n")
    (first / "lab_inner_a.py").write_text("VALUE = 1\n")
    write(second, "other.py", "VALUE = 0\n", header="")
    uses(user, "lab_shared_a")
    manager = loaded(first, second, user)
    assert value_of(manager, user) == 1
    assert helper_of(user, "lab_shared_a") is helper_of(first, "lab_shared_a")
    (second / "lab_shared_a.py").write_text("VALUE = 2\n")
    manager.reload()
    (error,) = failures(manager)
    assert Path(error.path) == user / "uses.py"
    assert error.message == ("lab_shared_a isn't in this script's folder, and more than one other script folder has it: "
                             f"{first}, {second}")


@pytest.mark.parametrize("statement, value", [
    ("import lab_plain_a.calibration", "lab_plain_a.calibration.VALUE"),
    ("from lab_plain_a import calibration", "calibration.VALUE"),
    ("from lab_plain_a.calibration import VALUE", "VALUE"),
    ("import importlib\ncalibration = importlib.import_module('lab_plain_a.calibration')", "calibration.VALUE")])
def test_a_subfolder_without_init_in_another_folder_is_used(tmp_path: Path, statement: str, value: str) -> None:
    """A subfolder of helpers needs no ``__init__.py``, in another script folder too; a module of its name in a third
    folder goes first, as on ``sys.path``."""
    first, second, user = (tmp_path / name for name in ("first", "second", "user"))
    for folder in (first / "lab_plain_a", second, user):
        folder.mkdir(parents=True)
    (first / "lab_plain_a" / "calibration.py").write_text("VALUE = 1\n")
    write(second, "other.py", "VALUE = 0\n", header="")
    uses(user, "calibration").write_text(
        uses(user, "calibration").read_text().replace("import calibration", statement).replace("calibration.VALUE", value))
    manager = loaded(first, second, user)
    assert value_of(manager, user) == 1
    (second / "lab_plain_a").mkdir()
    (second / "lab_plain_a" / "__init__.py").touch()
    (second / "lab_plain_a" / "calibration.py").write_text("VALUE = 2\n")
    manager.reload()
    assert failures(manager) == []
    assert value_of(manager, user) == 2


def test_a_script_folder_holding_helab_uses_the_running_helab() -> None:
    checkout = Path(folders.__file__).resolve().parents[2]
    imports = folders.folder(str(checkout))
    assert imports.import_name("helab.scripts.folders", fromlist=("folder",)) is folders
    assert imports.import_name("numpy") is sys.modules["numpy"]


def test_a_path_one_script_adds_doesnt_decide_anothers_import(tmp_path: Path) -> None:
    """Alice's script puts a shared folder on ``sys.path`` and imports from it; it holds a ``calibration.py`` too."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "calibration.py").write_text("VALUE = 'shared'\n")
    (shared / "lab_common_a.py").write_text("VALUE = 'common'\n")
    alice = tmp_path / "alice"
    alice.mkdir()
    write(alice, "uses.py", f'''
import sys
sys.path.insert(0, {str(shared)!r})
import calibration, lab_common_a
''' + (uses(alice, "calibration").read_text().replace("calibration.VALUE", "(calibration.VALUE, lab_common_a.VALUE)")))
    bob = lab_folder(tmp_path / "bob", 2)
    manager = loaded(alice, bob)
    assert value_of(manager, alice) == ("shared", "common")
    assert value_of(manager, bob) == {2}


def test_a_subfolder_a_script_puts_on_sys_path_still_imports_the_folders_helpers(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "lab_lib_a.py").write_text("import calibration\nVALUE = calibration.VALUE\n")
    (tmp_path / "calibration.py").write_text("VALUE = 1\n")
    script = uses(tmp_path, "lab_lib_a")
    script.write_text(script.read_text().replace(
        "import lab_lib_a", f"import sys\nsys.path.append({str(lib)!r})\nimport lab_lib_a"))
    manager = loaded(tmp_path)
    assert value_of(manager, tmp_path) == 1
    assert set(manager.helper_modules(str(tmp_path))) == {"calibration", "lab_lib_a"}
    (tmp_path / "calibration.py").write_text("VALUE = 2\n")
    manager.reload()
    assert value_of(manager, tmp_path) == 2


def test_a_script_folder_inside_another_keeps_its_own_helpers(tmp_path: Path) -> None:
    outer, inner = lab_folder(tmp_path / "lab", 1), lab_folder(tmp_path / "lab" / "bob", 2)
    manager = loaded(outer, inner)
    assert value_of(manager, outer) == {1} and value_of(manager, inner) == {2}
    kept = helper_of(inner, "calibration")
    manager.reload([str(outer)])
    assert helper_of(inner, "calibration") is kept and value_of(manager, inner) == {2}


def test_single_files_loaded_from_two_folders_use_their_own_helpers(tmp_path: Path) -> None:
    """Load File…: only the chosen file is a script, its helpers come from beside it."""
    alice, bob = lab_folder(tmp_path / "alice", 1), lab_folder(tmp_path / "bob", 2)
    manager = ScriptsManager()
    for folder in (alice, bob):
        manager.select_files(str(folder), ("uses.py",))
        manager.load_directory(str(folder))
    assert failures(manager) == []
    assert value_of(manager, alice) == {1} and value_of(manager, bob) == {2}
    (bob / "calibration.py").write_text("VALUE = 3\n")
    manager.reload()
    assert value_of(manager, alice) == {1} and value_of(manager, bob) == {3}


def test_a_folder_loaded_whole_then_by_file_still_reloads_its_helpers(tmp_path: Path) -> None:
    folder = lab_folder(tmp_path / "alice", 1)
    manager = loaded(folder)
    manager.select_files(str(folder), ("uses.py",))
    (folder / "calibration.py").write_text("VALUE = 2\n")
    manager.reload()
    assert value_of(manager, folder) == {2}


def test_two_spellings_of_a_path_are_one_folder(tmp_path: Path) -> None:
    folder = lab_folder(tmp_path / "alice", 1)
    manager = loaded(folder)
    (folder / "calibration.py").write_text("VALUE = 2\n")
    manager.load_directory(os.path.join(str(tmp_path), ".", "alice", ""))
    assert manager.folders() == [str(folder)] and value_of(manager, folder) == {2}
    assert folders.package_name(str(folder)) != folders.package_name(str(tmp_path / "Alice" / "x"))


def test_a_removed_folders_code_still_in_use_goes_on_importing(tmp_path: Path) -> None:
    """An open plot of a folder removed from the list keeps running its code, its first run in ``compute`` too."""
    folder = lab_folder(tmp_path / "alice", 1)
    manager = loaded(folder)
    script_class: Any = manager.get_script(f"{folder / 'uses.py'}::Uses")
    manager.remove_folder(str(folder))
    assert script_class().compute("Plot", None) == {1}


def test_an_import_error_names_the_helper_as_the_script_does(tmp_path: Path) -> None:
    (tmp_path / "calibration.py").write_text("VALUE = 1\n")
    write(tmp_path, "a.py", "from calibration import missing\n", header="")
    write(tmp_path, "b.py", "import calibration.nothing\n", header="")
    write(tmp_path, "c.py", "import lab_not_there\n", header="")
    manager = ScriptsManager()
    manager.load_directory(str(tmp_path))
    first, second, third = (error.message for error in manager.errors())
    assert first.startswith("cannot import name 'missing' from 'calibration'")
    assert second.startswith("No module named 'calibration.nothing'")
    assert third == "No module named 'lab_not_there'"


CLASSES = '''from __future__ import annotations
from dataclasses import dataclass
import importlib

@dataclass(frozen=True)
class Fit:
    value: int
    note: Note | None = None

@dataclass(frozen=True)
class Note:
    text: str

def fit(value):
    import calibration
    return Fit(value * calibration.VALUE)
'''


def test_helper_classes_pickle_and_keep_their_saved_name(tmp_path: Path) -> None:
    for name in ("alice", "bob"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "fits.py").write_text(CLASSES)
        uses(tmp_path / name, "fits")
    loaded(tmp_path / "alice", tmp_path / "bob")
    alice, bob = (helper_of(tmp_path / name, "fits") for name in ("alice", "bob"))
    assert alice.Fit is not bob.Fit
    for module in (alice, bob):
        found = module.Fit(3, module.Note("x"))
        assert pickle.loads(pickle.dumps(found)) == found and type(pickle.loads(pickle.dumps(found))) is module.Fit
        assert type_name(module.Fit) == "fits.Fit"  # (A saved result names it so, wherever the folder is.)
    # importlib.reload works on a helper too.
    imports = folders.folder(str(tmp_path / "alice"))
    assert imports.import_name("importlib").reload(alice) is alice and alice.Fit is not None


def test_a_helpers_function_runs_in_a_process_a_script_starts(tmp_path: Path) -> None:
    """``ProcessPoolExecutor`` in ``compute``, started afresh as on macOS and Windows: the function is found there by
    its module's name, and its own imports are its folder's."""
    for name, value in (("alice", 10), ("bob", 100)):
        lab_folder(tmp_path / name, value)
        (tmp_path / name / "fits.py").write_text(CLASSES + '''
def fits(values):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    with ProcessPoolExecutor(1, mp_context=get_context("spawn")) as pool:
        return [found.value for found in pool.map(fit, values)]
''')
    main = tmp_path / "main.py"
    main.write_text('''
import json, sys
from helab.scripts import folders
from helab.scripts.scripts_manager import ScriptsManager
if __name__ == "__main__":
    manager = ScriptsManager()
    for name in sys.argv[1:]:
        manager.load_directory(name)
    print(json.dumps([folders.folder(name).import_module("fits").fits([1, 2]) for name in sys.argv[1:]]))
''')
    root = str(Path(folders.__file__).resolve().parents[2])
    run = subprocess.run([sys.executable, str(main), str(tmp_path / "alice"), str(tmp_path / "bob")],
                         capture_output=True, text=True, timeout=100,
                         env={**os.environ, "PYTHONPATH": root})
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == [[10, 20], [100, 200]]
    assert not list(tmp_path.rglob("__pycache__"))


def test_a_folder_put_back_at_its_path_loads_again(tmp_path: Path) -> None:
    folder = lab_folder(tmp_path / "alice", 1)
    manager = loaded(folder)
    shutil.rmtree(folder)
    assert manager.reload() == []
    lab_folder(folder, 2)
    assert manager.reload() == [str(folder)] and value_of(manager, folder) == {2}

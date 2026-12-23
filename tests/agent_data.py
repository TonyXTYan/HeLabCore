"""A drive with a data root and runs for the agent tests, and a list that allows one folder of it. Not a test file."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path

import pytest

from headless_data import cloud_run
from helab.headless.barrier import can_be_whole
from helab.headless.access import Access, allow, read_access, write_access
from helab.headless.folder import find_root
from helab.utils.constants import app_folder
from helab_agent.service import script_folder_id

SCRIPT = '''from helab.scripts.quick import quickplot

@quickplot("Atoms per shot", xlabel="Shot", ylabel="Atoms")
def atoms(shots):
    return [(shot.id, len(shot.t_seconds)) for shot in shots]
'''


def drive(folder: Path) -> tuple[Path, str]:
    """``folder``, below the test's own data root, with ``open/run a`` (12 shots) and ``private/run b``; that root's UUID."""
    cloud_run(folder / "open" / "run a")
    cloud_run(folder / "private" / "run b", shots=2, seed=5)
    root = find_root(str(folder))
    assert root is not None
    return folder, root[1]


def allow_only(path: Path, root: str, label: str = "Beam time", scripts: tuple[Path, ...] = (), write_scripts: bool = True) -> str:
    """Allow ``path`` alone; its ID."""
    access = allow(Access(), str(path), root, label)
    write_access(app_folder(), replace(access, scripts=tuple(map(str, scripts)), write_scripts=write_scripts))
    return access.folders[0].id


def allow_nothing() -> None:
    write_access(app_folder(), Access())


def damage_access() -> None:
    Path(os.path.join(app_folder(), "agent-access.json")).write_text("{", encoding="utf-8")


needs_whole = pytest.mark.skipif(not can_be_whole(), reason="agents' scripts don't run on Windows")


def mine(folder: Path, source: str = SCRIPT) -> tuple[Path, str]:
    """A script folder of the person's with ``source``; what an agent calls its analysis."""
    folder.mkdir()
    (folder / "mine.py").write_text(source, encoding="utf-8")
    return folder, f"{script_folder_id(str(folder))}:quick.mine.atoms"


__all__ = ["mine", "needs_whole", "SCRIPT", "allow_nothing", "allow_only", "damage_access", "drive", "read_access"]

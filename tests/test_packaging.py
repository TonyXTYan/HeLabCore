"""pyproject.toml and setup.py: what a build makes of them, and what updaters already installed read in them."""
from __future__ import annotations

from email.parser import Parser
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from typing import Any
import zipfile

from helab._version import __version__
from helab.build_info import BUILD_INFO_FILENAME

ROOT = Path(__file__).resolve().parents[1]


def pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_setup_py_says_what_installed_updaters_look_for() -> None:
    """An update runs the installed version's updater. Up to v0.0.13a1 it reads only setup.py's text, by these very
    patterns: the first finds the oldest Python; the second (in main before pyproject.toml, never released) keeps an
    installed extra."""
    setup = (ROOT / "setup.py").read_text(encoding="utf-8")
    project = pyproject()["project"]
    oldest = re.search(r"""python_requires\s*=\s*['"]>=\s*(\d+)\.(\d+)""", setup)
    assert oldest is not None and project["requires-python"] == f">={oldest[1]}.{oldest[2]}"
    for extra in project["optional-dependencies"]:
        assert re.search(rf"[\"']{re.escape(extra)}[\"']\s*:", setup), extra


def test_a_wheel_has_the_package_its_commands_and_the_build_stamp(tmp_path: Path) -> None:
    """Built by the installed setuptools, from a copy (a build writes beside its source)."""
    source, wheels = tmp_path / "source", tmp_path / "wheels"
    source.mkdir()
    wheels.mkdir()
    for name in ("pyproject.toml", "setup.py", "README.md", "LICENSE"):
        shutil.copy(ROOT / name, source)
    for name in ("helab", "helab_agent"):
        shutil.copytree(ROOT / name, source / name, ignore=shutil.ignore_patterns("__pycache__"))
    (source / "tests").mkdir()  # (A folder that isn't a package stays out.)
    (source / "tests" / "test_nothing.py").touch()
    done = subprocess.run([sys.executable, "-c", "import sys; from setuptools.build_meta import build_wheel; "
                           "build_wheel(sys.argv[1])", str(wheels)], cwd=source, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=110)
    assert done.returncode == 0, done.stderr[-2000:]
    [built] = wheels.glob("*.whl")
    info = f"helab-{__version__}.dist-info"
    with zipfile.ZipFile(built) as wheel:
        names = set(wheel.namelist())
        metadata = Parser().parsestr(wheel.read(f"{info}/METADATA").decode())
        entries = wheel.read(f"{info}/entry_points.txt").decode()
        stamp = json.loads(wheel.read(f"helab/{BUILD_INFO_FILENAME}"))
    project = pyproject()["project"]
    assert (metadata["Name"], metadata["Version"]) == ("helab", __version__)
    assert metadata["Requires-Python"] == project["requires-python"]
    assert metadata.get_all("Provides-Extra") == list(project["optional-dependencies"])
    needs = metadata.get_all("Requires-Dist") or []
    assert len([line for line in needs if "extra ==" not in line]) == len(project["dependencies"])
    assert "helab = helab.entry:main" in entries and "agent = helab_agent.plugin:PLUGIN" in entries
    assert stamp["version"] == __version__ and stamp["built_at"]
    assert not (source / "helab" / BUILD_INFO_FILENAME).exists()
    assert {name.split("/")[0] for name in names} == {"helab", "helab_agent", info}
    # Every file of the package that HeLab reads at run time, not only its modules.
    wanted = {path.relative_to(source).as_posix() for package in ("helab", "helab_agent")
              for pattern in ("*.py", "*.svg") for path in (source / package).rglob(pattern)
              if "legacy_plotly" not in path.parts}
    assert wanted <= names, sorted(wanted - names)[:10]

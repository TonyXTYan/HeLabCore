"""The build step pyproject.toml can't hold: it stamps the commit into the built package. The package's details are in
pyproject.toml; what is repeated here is for updaters already installed, which read this file's text."""
from pathlib import Path
import sys

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        sys.path.insert(0, str(ROOT))  # (A build doesn't have the source on its path.)
        try:
            from helab.build_info import BUILD_INFO_FILENAME, write_build_info
        finally:
            sys.path.remove(str(ROOT))
        write_build_info(ROOT, Path(self.build_lib) / "helab" / BUILD_INFO_FILENAME)


setup(
    cmdclass={"build_py": BuildPy},
    # The updaters of v0.0.13a1 and before find the oldest Python by this line, in this form. Builds go by
    # pyproject.toml's requires-python; tests/test_packaging.py keeps the two the same.
    python_requires='>=3.11',
    # A checkout of main from just before pyproject.toml keeps an installed extra only if it finds its name here:
    # "agent": see pyproject.toml's [project.optional-dependencies].
)

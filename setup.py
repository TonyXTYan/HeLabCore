from pathlib import Path
import os
import sys

from setuptools import setup, find_packages
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from helab._version import __version__
from helab.build_info import BUILD_INFO_FILENAME, write_build_info


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        write_build_info(ROOT, Path(self.build_lib) / "helab" / BUILD_INFO_FILENAME)

with (ROOT / "README.md").open("r", encoding="utf-8") as fh:
    long_description = fh.read()

setup(
    name="helab",
    version=__version__,
    author="Tony Yan",
    author_email="tony.yan.dev@gmail.com",
    description="HELIUM Experiment Lab Information Unified Manager",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/TonyXTYan/HeLabCore",
    packages=find_packages(),
    cmdclass={"build_py": BuildPy},
    include_package_data=True,
    # The window's icon too (R-12; HeLab.spec bundles it for the packaged app).
    package_data={"helab.resources": ["*.svg", "ai-icon.icns", "tabler/LICENSE", "tabler/outline/*.svg",
                                        "tabler/filled/*.svg"], "helab": [BUILD_INFO_FILENAME],
                  "helab.convert": ["builtin_profiles/*.json"]},
    install_requires=[
        "PyQt6>=6.7.1",
        "Pympler>=1.1",
        "packaging",
        # What helab imports at runtime; requirements.lock pins the tested versions, and
        # requirements.txt adds the development and build tools.
        "PyQt6-WebEngine",
        "PyQt6-Charts",  # Window > Memory usage's pie chart (helab/views/MemoryUsageWindow.py).
        "blosc",
        "coloredlogs",
        "dash",
        "matplotlib",
        "numpy",
        # pandas 3.1 raises on a TXY that ends in NUL bytes (an interrupted write) where 3.0 reads a NaN
        # row, which HeLab drops and flags; under 3.1 the whole shot fails (tests/test_txy_files.py).
        "pandas<3.1",
        "pillow",
        "plotly",
        "psutil",
        "pyqtgraph",
        "scipy",
        "uncertainties",
        "werkzeug",
    ],
    entry_points={
        "console_scripts": [
            "helab=helab.main:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3 :: Only",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: 3.14",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
    ],
    # CI tests 3.12, 3.13 and 3.14. The floor is 3.12: the cache code opens SQLite stores with
    # sqlite3.Connection.setconfig (3.12+) so that reading one never checkpoints it; current NumPy (2.5)
    # and SciPy (1.18) need 3.12 too. requirements.lock is compiled for 3.12 and up.
    # The in-app updater refuses an update that needs a newer Python than the running one by this line.
    python_requires='>=3.12',
)

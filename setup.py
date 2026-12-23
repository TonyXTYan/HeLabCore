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
                                        "tabler/filled/*.svg", "examples/Synthetic shots/d_txy_forc*.txt"], "helab": [BUILD_INFO_FILENAME],
                  "helab.convert": ["builtin_profiles/*.json"]},
    install_requires=[
        "PyQt6>=6.7.1",
        "Pympler>=1.1",
        "packaging",
        "zstandard",  # Zips packed with Zstandard (helab/archive/methods.py).
        # What helab imports at runtime; requirements.lock pins the tested versions, and
        # requirements.txt adds the development and build tools.
        "PyQt6-WebEngine",
        "PyQt6-Charts",  # Window > Memory usage's pie chart (helab/views/MemoryUsageWindow.py).
        "blosc",
        "coloredlogs",
        "dash",
        "matplotlib",
        "numpy",
        "pandas",
        "pillow",
        "plotly",
        "psutil",
        "pyqtgraph",
        "scipy",
        "uncertainties",
        "werkzeug",
    ],
    # What a plugin of HeLab's own needs besides, pinned by requirements-<extra>.lock. "helab agent" says so without it.
    extras_require={"agent": ["mcp>=2.4,<3"]},
    entry_points={
        "console_scripts": [
            "helab=helab.entry:main",
        ],
        # Its own plugins, off until turned on in Settings › Plugins (roadmaps/agent-server.md).
        "helab.plugins": [
            "agent = helab_agent.plugin:PLUGIN",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3 :: Only",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: 3.14",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
    ],
    # CI tests 3.11 to 3.14. On 3.11 the cache code reads SQLite stores with mode=ro, as it can't call
    # sqlite3.Connection.setconfig (3.12+) to stop a read checkpointing (helab/utils/sqlite_read.py), and
    # NumPy, SciPy and contourpy stay at their last 3.11 releases (2.4, 1.17, 1.3): requirements.lock,
    # compiled for 3.11 and up, pins those for 3.11 alone and one set for 3.12 to 3.14.
    # The in-app updater refuses an update that needs a newer Python than the running one by this line.
    python_requires='>=3.11',
)

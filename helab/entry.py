"""What the installed ``helab`` command runs (``setup.py``'s console script).

``helab.main`` handles the commands (``helab convert``, ``helab cache``, ``--help``…) as it is imported. The
command's own script is imported again by every process Python's ``spawn`` starts for it, the converter's workers
among them: were ``helab.main`` imported at that script's top, each worker would start the whole conversion over
instead of converting its shots. So this module imports it only when the command is run.
"""
from __future__ import annotations


def main() -> None:
    from helab.main import main as run
    run()

"""A folder's loaded data as HeLab holds it (``Dataset``): the window's (``FolderCache``) and a headless
run's (``helab.headless``). ``helab.analysis.dataset_view.build_view`` makes an analysis's input from one.

No Qt and no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt


@dataclass(eq=False)
class Dataset:
    """One load of a folder: its shots' events and what the load said of them.

    Attributes:
        path: The folder it was loaded from.
        signature: The hash of its TXY files' fingerprints, as the load reported it.
        data: Shot number → (n, 3) T/X/Y events, read-only by convention.
        metadata: The load's ``loaded`` event.
        epoch: The folder's epoch in ``FolderCache`` when it was loaded (0 elsewhere).
    """
    path: str
    signature: str
    data: dict[int, npt.NDArray[np.float64]]
    metadata: dict[str, Any]
    epoch: int

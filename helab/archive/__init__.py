"""Copying, moving and (later) packing run folders (``roadmaps/archives.md``).

``manifest``: a run's files with their SHA-256 and dates; ``diskio``: reading a copy back from the disk, not
from the computer's memory; ``records``: each copy's record in the app folder. No Qt here. The source and
destination I/O is ``helab.io_ops.transfer``'s, in a helper process.
"""

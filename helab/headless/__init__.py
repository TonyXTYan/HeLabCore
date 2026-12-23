"""Runs an analysis without HeLab's window, and gives the numbers the window's plot would.

``session.Headless`` is the way in: it reads HeLab's settings, starts the two child processes and gives back a
``session.Outcome``. Nothing here changes anything: not the data, the disk cache, a setting or a script.

- ``settings``: HeLab's settings as a run needs them (``RunSettings``), read in the calling process.
- ``folder``: what one run folder adds, read only: its data root, folder constants and TXY choice.
- ``reader``: the child process that reads a run and copies its shots to a private temporary folder. Only
  HeLab's own code runs in it.
- ``compute``: the child process that runs an analysis on that copy. It isn't told where the run is.
- ``barrier``: what keeps both from changing anything: a guard inside Python and the operating system's own.
- ``session``: starts, watches and ends the two.

Importing this package starts nothing and imports no Qt.
"""

# 2 · First use without a lab

## First experiment

With no explicit Live launch, a new tab tries the lab data folders HeLab knows first
(`constants.DEV_POTENTIAL_DATA_PATHS`) and falls back to the bundled examples folder
(`helab/views/FolderTabWidget.py`). Offer **Open data
folder** and **Try example data** in the empty plot area. Reuse the ordinary
folder reader, load controls and counts plot. Keep **File › Try example data**
available when another plot occupies the middle. Avoid stopping Live or reading
sources in cache-only mode. Keep the sample separate from the user’s data roots.

The [example guide](../../docs/getting-started/example.md) gives a first-time
user a numerical check. The three TXY files use SI units and contain 12, 24 and
18 events. The example is synthetic and ships with the app and wheel. Opening
a data folder must never by itself import Python found there.

## What would help us decide?

Watch a first-time user open the example, check all three counts, then open their own
folder. Repeat offline with an unavailable share. Check whether the app attempts any
unrelated lab path or writes anything into the example. Compare a bundled example
with a download in terms of accessibility, release size and maintenance.

Open questions include when to show the screen, how to reopen it, and whether a
short first-plot guide plus a ZIP would be sufficient.

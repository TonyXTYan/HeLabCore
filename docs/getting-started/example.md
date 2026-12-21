# Try HeLab with three synthetic shots

You can make the first plot without an internet connection, a lab account or a
detector. The events are synthetic. They illustrate file units and shot selection
and have no experimental interpretation.

## Count the events

1. Choose **Try example data** in the middle of the window or from the **File**
   menu. You can also select **Synthetic shots** in the initial folder tree.
   If your version lacks the menu item, use
   **File › Open** and paste the full path to the extracted `Synthetic shots` folder.
2. Wait until three shots load. If you just extracted the files, allow five
   seconds for them to settle and choose **Retry** if prompted. With automatic
   loading off, click **Load synthetic shots** or right-click the folder in
   the tree and choose **Load data**. Keep **File › Work Offline**
   off for this exercise. That option restricts HeLab to cached data, even for
   local files. Finish any Live session before switching tabs.
3. Click **Plot counts per shot**. If the button is unavailable,
   in the **Scripts** panel choose **Basic Plots** in the group list, then **Plot**
   beside **Counts per shot**. Use all shots
   and the shot ID on the horizontal axis.

The line rises to twice the first count and then drops by six events.

| Shot ID | Events | Mean arrival time (ms) |
| --- | ---: | ---: |
| 1 | 12 | 100 |
| 2 | 24 | 120 |
| 3 | 18 | 110 |

Each row of a TXY file gives time after the trigger in seconds, followed by X
and Y in metres. In shot 1 the times run from 0.099890 to 0.100110 s in equal
steps. Their midpoint is 0.100000 s, or 100 ms. The count is the number of rows.

## Compare two shots with a shared script

Use the extracted example ZIP for this part. Keep it separate from acquisition
folders. The archive contains the same three TXY files, a script, a reference
table and an optional detector profile.

1. Read `scripts/mean_t.py` before loading it. Python code runs during import.
   In the **Scripts** panel, click **Load Scripts…** and select only the extracted `scripts` folder.
2. Choose **My scripts** in the group list, then **Plot** beside **Mean arrival time**. Leave **Minimum events**
   at 10. Compare all three points with `reference.csv`. Allow 0.001 ms for
   numerical differences.
3. In the plot settings set **Shots** to **range**, **From shot** to 2 and
   **To shot** to 3. Rerun the plot. Only two points should remain, at
   120 and 110 ms. Their difference is 10 ms.
4. Restore all shots and reset **From shot** to 0. Try **Minimum events** of
   20. Only shot 2 passes. Restore 10 before comparing with the table again.

Share the unchanged ZIP with a colleague and compare the values. HeLab remembers
script folders. Use **Remove from the list** in the script folder menu before
deleting the extracted example. If the first import times out, try **Reload**
after startup.

## Adapt and share the example

Keep the original ZIP as a reference. Extract a working copy under any name.
Put your own analysis in the copy’s `scripts` folder, give it a distinct
`analysis_id` and record the settings and reference values you expect. Keep
the working folder and any Python dependencies separate from acquisition data.

For a simple check, make a copy of the original archive on a second computer.
Load only its reviewed scripts and repeat the two-shot selection. Compare
the values and units with the table. When updating a script, use **Reload**,
check the plot’s script version and repeat with the original settings. If the
result changes unexpectedly, restore the original files and reload again.

If a script fails to load, inspect the error in **Scripts**. A missing local
helper should travel with the script. For an extra Python package, use the
Python installation of HeLab and install it in that environment. A separate
Python environment cannot add packages to a compiled app. The built-in counts
plot remains available while you resolve a script error.

## Optional profile exercise

The TXY files already contain converted events. No calibration or profile
change is needed for either plot. To practise sharing a profile on a test
installation, import `profiles/tutorial-detector.json` under **Settings › TXY
converter › Profiles**. Compare its hash on both computers. It is an uncalibrated
copy of the built-in matlab-2019 settings. Leave the active conversion profile
unchanged and keep this example out of experimental use.

## Open your own data

Use **File › Open** for your own TXY folder and run a new plot. An open plot
keeps the dataset it ran on. Check the new plot’s folder label before using it.

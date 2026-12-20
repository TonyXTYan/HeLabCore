# Draft 4 · A public example another lab can adapt

**Possible teaching material.** Test whether a researcher can reproduce a plot with
a colleague using only public instructions and synthetic data.

A candidate example folder could contain a short README, the existing mean arrival
time script, a sample exported detector profile, and a reference result with units.
The [script tutorial](../../docs/how-to/write-a-script.md) already provides a starting
point. If draft 2 supplies synthetic data, reuse it. Keep the example independent of
any real calibration, address, credential or private repository.

## Two possible paths

1. Download a ZIP and follow the current [manual sharing guide](../../docs/how-to/share-scripts.md).
   Copy the folder to a second machine. Compare the profile hash and expected result.
2. Optionally put those files under version control, make a reviewed change, update
   the other computer and reproduce the original result from a previous revision.

A manifest example would only make sense if draft 3 is adopted. A separate template
repository is another option if users need its own release cycle.

## Evidence to collect

Can a new group rename the example without breaking analysis IDs or imports? Can
someone with only a packaged app complete the tutorial? Try an extra Python dependency
and record the recovery steps. Compare a downloadable folder with maintaining a second
repository. Consider checking the tutorial script against the example automatically.

# 4 · Share a public example

## First experiment

The [walkthrough](../../docs/getting-started/example.md) uses the same synthetic
shots as [first use](02-standalone.md). The ZIP contains a README, the mean
arrival time analysis from the [tutorial](../../docs/how-to/write-a-script.md),
an uncalibrated example profile and a CSV of reference values. Derive the
archive from the same sources whether it comes from a manual build or directly
from a checkout with `python docs/hooks/first_plot.py HeLab-example.zip`.

One researcher should be able to extract a working copy under a different name,
load the reviewed script, reproduce shots 2 and 3 and recover from a broken
import. Keep the original archive for comparison. A second computer with only
the packaged app should be sufficient for that same exercise.

## Two possible paths

1. Download a ZIP and follow the current [manual sharing guide](../../docs/how-to/share-scripts.md).
   Copy the folder to a second machine. Compare the profile hash and expected result.
2. Optionally put those files under version control, make a reviewed change, update
   the other computer and reproduce the original result from a previous revision.

A manifest example would only make sense if draft 3 is adopted. A separate template
repository is another option if users need its own release cycle.

## Possible extensions, pending drafts 3, 5 and 7

Try sharing the profile and diagnostic as a lab example. A project example could
select two synthetic shots and compute their mean arrival times separately. Include
the selection, units and expected values so the project can run without the lab
folder. For a [paper example](07-paper-packs.md), preserve that exact selection and
the recipe for one figure. Ask a reader to regenerate it after the project example
has moved on. Would one annotated ZIP teach all three uses?

## Evidence to collect

Can a new group rename the example without breaking analysis IDs or imports? Can
someone with only a packaged app complete the tutorial? Try an extra Python dependency
and record the recovery steps. Compare a downloadable folder with maintaining a second
repository. Compare both with the existing script and profile sharing guide.

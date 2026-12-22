# Packaged updates and lab trials

**Draft ideas · 2026-12-21.** Possible evidence for the
[1.0.0 milestone](README.md). The platform scope and acceptance criteria remain open.

## Updating between experiments

The [packaged app](../../docs/how-to/update.md) already checks for releases and
links to the download. A proposed **Update and restart** action would let the
operator choose a quiet moment. Checking could stay automatic. Installing or
restarting during an experiment would require the operator's explicit approval.

The [updater design](../app-updates.md) leaves the update mechanism and proof
of origin open. A trial could verify the publisher and archive before switching
versions, keep the previous installation available and restore it if startup
fails. Decide how a lab can stay on an approved version while others try a
newer build.

## Proposed trials

| Trial | Evidence to collect |
| --- | --- |
| Fresh install | On a clean lab PC, extract the release, launch offline and open the bundled manual and [synthetic shots](../../docs/getting-started/example.md). |
| Reference analysis | Confirm counts of 12, 24 and 18 and mean arrival times of 100, 120 and 110 ms. Repeat a trusted local analysis on a lab reference run. Keep private data and results with the lab. |
| Upgrade | Start from an earlier packaged build, defer the offer, then accept it when idle. Confirm the new version and commit in About and repeat the analysis. |
| Recovery | Try an interrupted download, an invalid archive and a failed first launch. Verify the previous app still works, settings and scripts survive, and original data are unchanged. |
| Restore | Return to the previous build after a successful update. Check that it handles any newer cache safely and can reopen the reference run. |

Record the OS, build pair and results separately. Start with a Windows lab PC
and repeat on macOS and Ubuntu before claiming the same behaviour there.
Keep real MATLAB and Wolfram checks separate from the default install trial.

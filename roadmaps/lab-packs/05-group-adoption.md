# Draft 5 · Organising lab and project work

**Optional field study.** Would a lab maintain a shared setup if the public app
already runs independently? A pilot could start with the manual approach in draft 4.

Choose two computers and one analysis with a known result. Agree on a shot selection,
profile hash, constants with units, expected output and numerical tolerance. Compare
clean setup on one computer with a working installation on the other. Note time spent,
undocumented choices and differences in the selected TXY sources.

Then try a reviewed calibration change and return to the original setup. Check whether
each scientist can identify the version used for each result. Avoid changing the live
acquisition machine or its settings during an experiment.

## What could stay shared?

Try keeping common diagnostics and calibration history in one lab folder, with
a folder per project for its shot lists, fit models and exploratory plots. Compare
this with maintaining one shared set of scripts. Try promoting a useful project
diagnostic to the lab without changing older results.

Would one private repository be sufficient? A project with outside collaborators
could move to its own repository or travel as a reviewed archive. Check that it
can run with only the files those collaborators may access. For publication,
try extracting one [paper snapshot](07-paper-packs.md) without sharing the whole
project history.

A group might maintain private guides for onboarding, approved profiles and dates,
updates, recovery and per-machine exceptions. Its data, hardware details and validation
records stay with the group. A public report could reproduce the same problem with
synthetic inputs.

Would the group prefer independent app and calibration updates? Who reviews a
calibration? What evidence justifies changing a working setup? The group decides
whether to proceed, revise the example or keep manual configuration.

# Draft 7 · Paper packs and reproducible publications

**Discussion only.** Could a reader regenerate one figure without access to the
authors’ private lab or project repositories? Start with a documented folder and
one synthetic result. A dedicated pack type, export command and publication
workflow are all open questions.

## What would a reader need?

For each figure panel or table, a possible record could include

- the observable, units, shot selection, exclusions and order of analysis steps
- input identifiers and checksums, where to obtain the data and any access limits
- the actual analysis scripts and helpers, their hashes, the HeLabCore version
  and the Python environment or packaged build used
- the selected TXY source, detector profile and hash, effective parameters with
  units, overrides and random seeds where relevant
- the plotting recipe, reference numbers, uncertainties where applicable and
  the numerical tolerance for comparing a rerun with the original.

Explore reusing [analysis sequences and result records](../reproducible-workflows.md#analysis-sequences-and-result-records).
For a figure spanning several tabs, capture each panel’s own project (if any) and
the code actually used. A [Quick Script](../quick-scripts.md) may live outside
version control or have changed since the last successful run. If its original
source is unavailable, flag the gap before export. For an external analysis,
record the wrapper, runtime, dependencies and access requirements too.

## A small experiment

1. Take the [synthetic project example](04-public-example.md). Save the values
   behind one figure and the files and instructions needed to reproduce them.
2. Change the project selection and update the lab calibration. Give another
   researcher the saved example on a clean computer with no lab checkout.
3. Ask them to review the code, verify the inputs and regenerate the figure.
   Compare the underlying numerical values within the recorded tolerance.
4. Substitute a different profile or remove a shot. Can the reader identify the
   mismatch before treating the output as a reproduction? Could they still run
   a clearly labelled variation without modifying the saved example?

## Decisions still open

Would a README and versioned ZIP suffice, or would a guided rerun in HeLab help?
Could one snapshot cover results from multiple projects? Which dependencies
can be redistributed and which need stable external references?

A public archive could include only reviewed, shareable files. When data are
restricted, explain how to request access and which checks remain possible
without it. A synthetic demonstration alone cannot verify a published measurement.
Consider preserving each released archive unchanged and linking any corrected
version to its predecessor with a record of affected results.

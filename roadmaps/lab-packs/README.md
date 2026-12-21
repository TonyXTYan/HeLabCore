# Standalone use and optional lab, project and paper packs

**First experiment · 20 December 2026.** Work on 2, 4 and 6 starts with
[three bundled shots and a shared script](../../docs/getting-started/example.md).
Try opening the example without lab access, then compare the built-in counts and
the script’s mean arrival times with known values on another installation.

**3, 5 and 7 remain drafts.** One decision for draft 3 is settled. Each tab can have
one active project or none. No pack format, loader, lab rollout or publication
workflow has been chosen. The numbering groups related questions. Scope, names,
order and release plans remain open.

[Quick Scripts](../quick-scripts.md) will work with or without a project. The initial
plan covers single Python files and a lightweight function interface. The [MATLAB and Wolfram trial](../analysis-job-runner.md#candidate-language-adapters)
is independent of packs.

## What works now

A [standalone install](../../docs/getting-started/install.md) opens a folder of TXY shots.
Researchers can [load trusted Python scripts](../../docs/how-to/write-a-script.md)
and [share profiles](../../docs/how-to/share-scripts.md) manually. HeLab remembers local
script folders. A profile import copies the file. Updating a shared folder does not update
that copy. These existing steps are the baseline for any comparison.

| Draft | Question to answer |
| --- | --- |
| [2 · Standalone experience](02-standalone.md) | Can a new user get a meaningful plot without lab access? |
| [3 · Optional packs](03-optional-packs.md) | How could packs work independently or share selected settings? |
| [4 · Public examples](04-public-example.md) | Can a second group adapt a lab setup, run a project and reproduce a figure? |
| [5 · Lab and project organisation](05-group-adoption.md) | What belongs to the group and what belongs to one investigation? |
| [6 · Validation](06-validation.md) | Which combinations have actually been tested? |
| [7 · Paper packs](07-paper-packs.md) | Can a reader reproduce a published result without the original lab setup? |

## Three possible uses for a pack

| Purpose | Possible contents | When things change |
| --- | --- | --- |
| Lab | Detector profiles with validity dates, apparatus constants and common diagnostics | The group reviews updates for future runs. |
| Project | Shot selections, analysis scripts, models and presets for one investigation | Collaborators choose when to adopt a new calibration or method. |
| Paper | The exact inputs, code, settings and instructions behind selected figures and tables | Preserve each published version and identify corrections separately. |

These could be uses of one format, or ordinary folders with good documentation.
A project could stand alone or use a specific lab revision. One project could
produce several papers, and a paper could draw from several projects. Sharing a
repository need not imply sharing every setting or updating everything together.

## How the ideas relate

Draft 2 can stand alone. A manual example in draft 4 could test demand before building
anything in draft 3. A group could try draft 5 today using the manual steps. Draft 6
suggests comparisons throughout. Draft 7 could start with a single figure from draft 4.
If documentation alone solves the problem, a new configuration format may add
more maintenance than value.

Keep product priorities in the [roadmap index](../_readme.md). Keep site-specific
instructions, measurements and rollout decisions in the group's own records.

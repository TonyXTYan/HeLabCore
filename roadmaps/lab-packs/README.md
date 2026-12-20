# Standalone use and optional lab packs

**Draft ideas · 20 December 2026.** These are questions for discussion. The numbering
keeps the threads easy to refer to. Scope, names, order and even the need for each idea
are open. No phase here is approved for implementation or assigned to a release.

## What works now

A [standalone install](../../docs/getting-started/install.md) opens a folder of TXY shots.
Researchers can [load trusted Python scripts](../../docs/how-to/write-a-script.md)
and [share profiles](../../docs/how-to/share-scripts.md) manually. HeLab remembers local
script folders. A profile import copies the file. Updating a shared folder does not update
that copy. These existing steps are the baseline for any comparison.

| Draft | Question to answer |
| --- | --- |
| [2 · Standalone experience](02-standalone.md) | Can a new user get a meaningful plot without lab access? |
| [3 · Optional lab packs](03-optional-packs.md) | Does loading shared settings together prevent mistakes? |
| [4 · Public example](04-public-example.md) | Can a second group adapt the example independently? |
| [5 · Group adoption](05-group-adoption.md) | Does a shared setup reproduce a known result across computers? |
| [6 · Validation](06-validation.md) | Which combinations have actually been tested? |

## How the ideas relate

Draft 2 can stand alone. A manual example in draft 4 could test demand before building
anything in draft 3. A group could try draft 5 today using the manual steps. Draft 6
suggests comparisons throughout. If documentation alone solves the problem, a new
configuration format may add more maintenance than value.

Keep product priorities in the [roadmap index](../_readme.md). Keep site-specific
instructions, measurements and rollout decisions in the group's own records.

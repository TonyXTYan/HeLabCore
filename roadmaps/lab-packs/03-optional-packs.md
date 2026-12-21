# Draft 3 · Optional lab, project and paper packs

## One active project per tab

**Design decision · 2026-12-20.** Each tab can select one project or leave it unset.
Two tabs can analyse the same data under different projects. A new user can work
without any pack. The loader and configuration format remain drafts.

For example, open the synthetic shots twice. One project selects shots 2 and 3,
the other selects only shot 2. Run the same [Quick Script](../quick-scripts.md)
in each tab. Changing the first tab’s project must leave the second tab alone.

Proposed behaviour for existing plots and jobs

- Show the tab’s project alongside its script choices. Capture the project, input
  selection and effective settings when a run starts, including runs with no project.
- Keep a plot tied to that context when another tab gains focus or a script reloads.
  Applying a different project to the same data should be an explicit new run.
- If a project is unavailable on reopen, identify it and offer to locate it.
  Avoid rerunning a saved plot with unrelated defaults.

## Would a project need its own pack?

Compare three ways of managing a new analysis. Try each with a project that still
needs yesterday’s detector calibration after the group adopts a new one.

- Keep updating the lab folder if everyone uses the same scripts and settings.
- Put a project inside the lab folder if it shares access permissions but needs
  its own selections, helpers and presets. Could a subfolder alone be enough?
- Let a project work independently and optionally reference a reviewed lab
  revision. This could suit collaborators who only have access to the project.

A common format could describe all three purposes. A [paper snapshot](07-paper-packs.md)
could also be an export from a project, with no new loader. Compare both approaches
before choosing a format, dependency rules or even a pack manager.

## Would a project need its own pack?

Compare three ways of managing a new analysis. Try each with a project that still
needs yesterday’s detector calibration after the group adopts a new one.

- Keep updating the lab folder if everyone uses the same scripts and settings.
- Put a project inside the lab folder if it shares access permissions but needs
  its own selections, helpers and presets. Could a subfolder alone be enough?
- Let a project work independently and optionally reference a reviewed lab
  revision. This could suit collaborators who only have access to the project.

A common format could describe all three purposes. A [paper snapshot](07-paper-packs.md)
could also be an export from a project, with no new loader. Compare both approaches
before choosing a format, dependency rules or even a pack manager.

## Candidate interaction

A user selects a local folder, previews the proposed scripts, profiles, parameter
changes and compatibility warnings, then decides what to trust. They could disable
or forget it without deleting the folder. Opening experimental data should never
implicitly execute scripts. A Python import probe can detect some failures but
cannot sandbox code. Consider explicit review after code changes.

One possible manifest, **not a supported file format**, might look like this.

```toml
[pack]
id = "example.dld"
kind = "lab"
format_version = 1

[scripts]
folders = ["scripts"]

[configuration]
profiles = "profiles"
parameters = "parameters.json"
```

Paths could resolve relative to the selected folder. Consider rejecting absolute
paths and paths escaping the folder through links. Compare this design with keeping
the existing settings UI and importing a small JSON file without a manifest.

## Scientific behaviour to explore

- Try built-in defaults, then optional lab and project defaults, then explicit
  user, folder and plot choices. How should an explicitly chosen calibration interact
  with a later change? Distinguish an inherited value from an intentional override
  equal to the default.
- Show the effective value, units and source. Keep computer paths and cache budgets
  local. Compare copying a profile with referencing a versioned snapshot.
- Record the actual script and helper hashes, app version, effective parameters,
  profile hash and input sources with results. A Git revision can supplement file
  hashes when available. An edited working copy or ZIP may have no reliable revision.
- Test a changed calibration on a known shot. An old result must remain identifiable
  and a changed input must not reuse an incompatible calculation.

For example, a project might pin profile A while the lab switches to B. Could
the preview show both hashes, the proposed choice and its source? If A is missing,
try reporting which analyses need it and offering a separate run with B. A rerun
of a paper figure would still request A. Switching projects should leave the lab’s
defaults and unrelated projects intact.

## Decisions to revisit

Can tabs use different lab revisions? How should duplicate analysis IDs, missing dependencies,
incompatible versions and unavailable folders appear? Can the last working selection
be restored atomically? Would a GUI alone suffice? Any CLI flags, automatic reload
rules and version constraints are undecided. No package installation is assumed.

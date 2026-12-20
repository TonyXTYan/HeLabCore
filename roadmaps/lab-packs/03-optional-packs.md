# Draft 3 · Optional lab packs

**Design sketch only.** Today a group can use a reviewed folder of Python files and
import detector JSON separately. Is a single selection worth maintaining another format?

## Candidate interaction

A user selects a local folder, previews the proposed scripts, profiles, parameter
changes and compatibility warnings, then decides what to trust. They could disable
or forget it without deleting the folder. Opening experimental data should never
implicitly execute scripts. A Python import probe can detect some failures but
cannot sandbox code. Consider explicit review after code changes.

One possible manifest, **not a supported file format**, might look like this.

```toml
[lab]
id = "example.dld"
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

- Try built-in defaults, then group defaults, then explicit user, folder and plot
  choices. How should an explicitly chosen calibration interact with a later change?
  Distinguish an inherited value from an intentional override equal to the default.
- Show the effective value, units and source. Keep computer paths and cache budgets
  local. Compare copying a profile with referencing a versioned snapshot.
- Record the actual script and helper hashes, app version, effective parameters,
  profile hash and input sources with results. A Git revision can supplement file
  hashes when available. An edited working copy or ZIP may have no reliable revision.
- Test a changed calibration on a known shot. An old result must remain identifiable
  and a changed input must not reuse an incompatible calculation.

## Decisions to revisit

One active pack or several? How should duplicate analysis IDs, missing dependencies,
incompatible versions and unavailable folders appear? Can the last working selection
be restored atomically? Would a GUI alone suffice? Any CLI flags, automatic reload
rules and version constraints are undecided. No package installation is assumed.

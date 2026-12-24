# Versioning and the first lab release

**Draft · 2026-12-21, updated 2026-12-22.** Decided by Tony (2026-12-22): `0.1.0` is the
first stable release, once updating passes on a Windows lab PC. The other version numbers
and milestones below are open for discussion. The
[current release workflow](../app-versioning.md) still applies.

## What would 1.0.0 mean?

A researcher could install the packaged app on a fresh lab PC, plot a reference
run, use a local analysis script and update safely without Python, Git or a
developer. The standalone app would work without a private repository.

## Choosing X.Y.Z

| Change | Proposed rule | Example starting at 1.2.3 |
| --- | --- | --- |
| X · Major | A major change that may break compatibility. Explain any migration. | 2.0.0 |
| Y · Minor | Add a backwards-compatible feature. | 1.3.0 |
| Z · Patch | Fix a bug while preserving compatibility. | 1.2.4 |

For a release containing several changes, use the highest applicable level
and reset the lower numbers to zero. Keep the existing Python version spelling
in the app and add `v` for Git tags.

Before 1.0, agree on what researchers can rely on across minor and patch
updates. Candidates include documented script interfaces, supported input
formats and saved settings. If a bug fix changes a scientific result, call out
the affected calculation and give a reference example in the release notes.

## The sequence

| Version | What we would learn or deliver |
| --- | --- |
| `0.0.11a1` | Pre-release. Try updating a pip install from one release tag to the next. Passed on macOS (2026-12-22), Restore only in an isolated copy. |
| `0.0.12a1` | Pre-release. Fixes from that trial: an update shows its steps, and leftover or shared locks no longer stop it. |
| `0.0.13a1` | Pre-release. Fixes from a code review (#27 to #30): helper modules per script folder, `helab convert` with several shots waiting, loads held up by one bad file, settings and only copies kept, He-3's mass per folder or plot. |
| `0.0.14a1` | Pre-release. Cached data kept when it may be the only copy (#34, #46 to #48), a moved run's cache pointed at its new folder (#37), runs copied, moved and zipped with every file checked (#32, #33, #35, #36, #38), analyses without the window, plugins and the agent server (#39 to #42, #49). Then the update trial on a Windows lab PC. |
| `0.1.0` | First stable release. HeLab offers it with default settings. Includes the standalone example and Python Quick Scripts, with MATLAB and Wolfram as experimental integrations with local runtimes. |
| `0.1.1`, `0.1.2` … | Bug fixes. |
| `0.2.0`, `0.3.0` … | New features. |
| `1.0.0a1` | Exercise the packaged updater and recovery path for the first time. |
| `1.0.0b1` | Trial a feature-complete build on lab PCs. |
| `1.0.0rc1` | Repeat installation, upgrade, rollback and reference analysis on release candidates. |
| `1.0.0` | First packaged release that updates itself, ready for routine lab use. |

Alpha, beta and release candidate numbers can repeat with increasing suffixes.

Up to `0.0.14a1` every HeLabCore release is a pre-release, offered only where
**Settings › General › Include pre-releases** is on. An unsuffixed version such as
`0.1.0` is offered to everyone, so from then on a trial build needs a suffix
(`0.2.0a1`).

See [packaged updates and lab trials](lab-trials.md) for proposed checks.
[Optional packs](../lab-packs/README.md), an integrated editor and additional
languages could follow independently. Track priorities in the
[roadmap index](../_readme.md).

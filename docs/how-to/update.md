# Keep HeLab up to date

HeLab can tell you when a newer version is available. A HeLab run from source (a git checkout with its
venv), or installed with pip or uv from a release tag into a venv, can update itself and start again with
one button. A compiled HeLab (the `HeLab-<os>.zip` from a release) only checks: it links the download.

## See whether there is an update

HeLab asks GitHub once a day, 30 s after it starts, and at any time from **Help › Check for Updates…**.
When something newer is available:

- the status bar shows a small mark, `⬆ 0.0.9` (or `⬆ dev/v0.0.9 +3` when following a branch);
- the Help menu has an entry above Check for Updates…, `HeLab 0.0.9 is available…`.

Both open the update window. Nothing is downloaded or changed until you ask for it. If GitHub can't be
reached, the startup check says nothing and tries again at the next start; Check for Updates… says why.

**Help › About HeLab** shows the version status, where updates come from and when HeLab last checked.
The status is one of:

| Status | Means |
|---|---|
| Release 0.0.9 | This is exactly release 0.0.9, unchanged. |
| Pre-release 0.0.9a1 | The same, for an alpha, beta or release candidate. |
| Development version (based on 0.0.9) | Anything else: a branch ahead of a release, local changes, a local build. |
| … update available: 0.0.10 | Something newer is offered (below). |

## What HeLab updates to

Settings › General, **Updates from:**

- **The repository**: `TonyXTYan/HeLabCore`, where HeLab is developed and released. It is the only one, so
  **Default** names it too. A checkout of a copy of it under another name updates from it all the same; a pip
  install from anywhere else isn't updated in place (update it by hand).
- **What to follow** (a checkout only):
  - **The branch HeLab runs from** (the default on a branch): HeLab moves forward along that branch, only
    to a commit whose automatic tests passed on macOS, Windows and Ubuntu. It never skips back, never
    rewrites history, and never moves to a commit whose tests failed or haven't finished. It moves only to
    the branch's own commits, never to one that came in from another branch by a merge: after a merge,
    it waits for the merge's own tests.
  - **Releases**: HeLab moves from release to release (the default when the checkout is on a release, not
    a branch). The checkout leaves its branch; to work on a branch there again, check it out by hand.
  A compiled HeLab and a pip install always follow releases.
- **Include pre-releases**: offer alpha, beta and release-candidate versions too.

**Check for updates at start (once a day)** turns the startup check off; Check for Updates… still works.
In the update window, **Skip this version** stops the startup reminder for that version (or commit); a
newer one is offered again.

## Update and restart (a checkout)

1. Open the update window and click **Update and restart…**. HeLab first checks the checkout and fetches
   the update, without changing anything, and shows what will happen, or why it can't.
2. Click **Quit and update**. HeLab quits as File › Quit does: Live stops and its new shots are saved,
   and saves still running are finished first (the quit window shows them).
3. HeLab's updater, a small separate program, waits until HeLab and all its helper processes have
   exited, updates the checkout, and starts HeLab again. Only when the new version needs different
   packages (`requirements.lock`, `pyproject.toml` or `setup.py` changed) does it build a new venv first, beside the old one,
   which takes a few minutes; otherwise the venv is kept.

While the updater works, a small window shows each step and how long it has taken, and closes when HeLab is back.
Closing it doesn't stop the update. If your Python has no Tk, there is no window and the update goes on without it.

HeLab can't be started meanwhile: started by hand, HeLab (or `helab convert`) says it is being updated and stops,
and the update goes on. On macOS and Linux, `helab` typed in a terminal shows the steps until the end instead;
Ctrl-C stops watching, not the update. HeLab starts by itself when the update has finished.

The version you are leaving runs the update, so the window and the steps first show on the update after the one
that brings them.

When HeLab starts again, the status bar says it was updated. If anything went wrong, HeLab is put back as
it was and starts again, and a message says what happened, with the updater's log. (If the new version
couldn't start and its helper processes still ran two minutes later, it is left in place instead, and the
message says how to go back.)

HeLab won't update, and says why, when:

- it was started from an SSH session, or with administrator rights;
- the checkout has changes you haven't committed (the window offers **Stash my changes first**: they go
  into a git stash named `HeLab update <from> → <to>`, which HeLab never deletes; `git stash list` and
  `git stash apply` bring them back), or untracked files the update would overwrite;
- `git` isn't installed, or `uv` isn't when the venv must be rebuilt;
- the new version needs another Python version;
- another HeLab (a `helab convert`), a cache move or another update is running;
- a lock file left by a HeLab run from another account can't be read: the message names the file to delete;
- the checkout isn't on the branch it follows, has commits the repository's branch doesn't, or the release
  isn't on the repository's `main`.

## Update and restart (a pip install)

HeLab installed with pip or uv from a release tag of the repository into a venv, for example with

```bash
uv venv .venv
uv pip install "helab @ git+{repo_url}@v0.0.14a1" -c {repo_url}/raw/v0.0.14a1/requirements.lock
```

updates the same way, from release to release, with **Update and restart…** and **Quit and update**. HeLab
knows it was installed this way from what pip and uv record in the venv (the repository and the commit, and the
tag you asked for); there is nothing to set. Each update builds a new venv beside the old one (a few minutes, so `uv`
must be installed): the new release, installed by the commit HeLab checked, pinned to the versions in its own `requirements.lock`, and any other
package you installed into the venv, at the version it has (one you installed from a wheel or folder on
this PC is installed again from that file). HeLab checks that the new venv holds exactly
the release it found before it swaps it in, keeps the old venv for Restore, and starts again from the
folder that holds the venv. If the new version doesn't start, the old venv is put back.

Whatever installed HeLab (a script, a `requirements.txt`) isn't changed: running it again installs the
version it names. It won't update, and says why, when:

- it was installed from a folder, a branch, another site or in editable mode (`-e`): that is a checkout;
- updates are set to another repository than the one it was installed from (reinstall by hand to switch);
- `uv` isn't installed, or the release isn't on the repository's `main`;
- another package in the venv was installed from a file on this PC that is no longer there;
- the same reasons as a checkout: SSH or administrator rights, another Python version, another HeLab running.

## Restore the previous version

**Help › Restore previous version…** goes back to the version HeLab had before its last update, and to its
previous venv when that update built a new one. It quits and starts again the same way. Restoring again
undoes it. The version it left isn't offered again at start (as with **Skip this version**); a newer one
is. HeLab keeps one previous version; when a later update builds a new venv, the venv from before the
previous one is deleted once the new version has started.

The disk cache and the settings stay as they are: an older HeLab reads what a newer one wrote, and treats
anything it doesn't know as missing.

## What HeLab sends

Only `GET` requests to `api.github.com` (its releases, tags, branch comparisons and test results), saying
`HeLab/<version>`, and, when you update, `git fetch` from the repository. No account, token or telemetry.
GitHub allows 60 requests an hour from one network address; HeLab reuses its previous answers, which don't
count, so a lab sharing one address stays well below that.

## Do it by hand

A pip install, with HeLab closed: install the release you want again (as above), into the same venv.

From a checkout, with HeLab closed, fetch and check out the released tag. This example assumes
`v0.0.14a1` has been published and `origin` points to HeLabCore. Substitute the remote and release tag you want:

```bash
git fetch origin tag v0.0.14a1
git checkout --detach v0.0.14a1
uv pip install -r requirements.lock -e .   # only if requirements.lock, pyproject.toml or setup.py changed
```

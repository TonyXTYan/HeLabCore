# Agent server, the first plugin

Horizon: agreed by Tony on 2026-12-23, being built. Added: 2026-12-23.
Priority and completion: [overview](_readme.md). It builds the first milestone of
[headless analysis](headless-analysis.md) and the smallest part of a plugin interface.

Status words: **Decided** (Tony said so), **Proposed** (this design's pick, open to change),
**Measured** (seen in a throwaway trial on
2026-12-23 at `2fc3bbf`, v0.0.13a1; the trial's code is not in this repository), **Inferred** (reasoned
from the code or documents, not tried).

**Names.** In this repository MCP means microchannel plate. The Model Context Protocol (the way AI
clients call tools in other programs) is always written out here or called "the protocol". The feature
is the **agent server**; its command is `helab agent`.

## Purpose

**Decided (Tony, 2026-12-23):** design first, on its own branch; after his agreement, build the agent
server as the first plugin; then a pull request. He agreed the same day and added three things:

1. agents may run his own script folders, **and write new scripts, read the results and iterate**;
2. pictures and numbers, and also interactive plots and custom data types;
3. uv for installing, and most of it bundled into the executable.

An AI agent on the same computer can list the runs a person has allowed, check a run for missing or bad
shots, run one of HeLab's analyses with chosen settings, write a new analysis script and improve it from
its results, and get back numbers with units, plots and the full record of what was run. It can change no
data, no cache, no setting and no script of a person's.

## The design in short

1. **Three layers.** `helab.headless` (core) runs an analysis without a window. `helab.plugins` (core)
   finds installed plugins and gives each one command. `helab_agent` (the plugin) speaks the protocol.
2. **Same numbers as the window.** The same loader, analysis code and record. The result ID an agent gets
   and its checksum are what a new plot of the same run shows in the window.
3. **Raw data is only ever read, and scripts never see it.** One process, running only HeLab's own code,
   reads a run and copies its shots to a temporary folder. A second one computes from that copy. It isn't
   told where the run is, and [the operating system](#the-compute-process-is-closed-in) refuses its writes
   anywhere else.
4. **Folders are allowed one by one, in HeLab's window.** Nothing is allowed by default.
5. **Local only.** The AI client starts the server and talks to it over its standard streams. No port
   opens.

```text
AI client ──stdin/stdout──▶ helab agent serve      (protocol, access list, limits, log; loads no data)
                                  │ JSON lines to two child processes, each killable
                  ┌───────────────┴────────────────┐
                  ▼                                ▼
            reader                            compute process
              HeLab's code only                 bundled, your and agent scripts
              reads the run (helab/io_ops)      DatasetView → AnalysisQueue → AnalysisResult
              write guard on                    tables, figures, picture, record
                  │                                ▲    closed in by the operating system
                  └── shots as .npy + record ──────┘
                      in a private temporary folder
```

## What exists and what is missing

| Piece | State at `2fc3bbf` |
|---|---|
| Qt-free queue, contexts, results (`helab/analysis/runner_core.py`, `results.py`) | ready |
| Parameters with limits and units (`ParameterSpec`, `effective`) | ready |
| Reproducible key of a run (`result_cache.lookup_key`, `digest`) | ready |
| Loading without the GUI (`io_ops.loading.load` with a collecting `send`) | works without a store (Measured) |
| `Dataset` | defined in `helab/utils/folder_cache.py`, which imports Qt: move the dataclass to a Qt-free module and import it back |
| Folder constants, folder TXY list | in the store, read today only through a writable `CacheStore` |
| HeLab's converted TXY index (`convert/provenance.py`) | a load opens it `mode=rw` and writes when it was last used (`helab_txy._mark_used`): needs a path that opens it `mode=ro` (`sqlite_read.connect_read_only`) and marks nothing |
| Index errors | `provenance.read_shots` answers "no shots" for an index it can't read: needs an error instead |
| Helper events | `_mark_used` prints its event to stdout, past the caller's `send`: must go through `send` |
| Numbers with units out of a result | missing: `AnalysisResult.data` is whatever `compute` returned, and only three scripts declare `cache_types` |
| Bundled scripts' modules | import PyQt6 at the top, so Qt must be installed; no `QApplication` is needed to compute (Measured) |

## Layer 1 · Headless analysis (core)

### Same numbers as the window

**Measured.** A synthetic run (40 shots, 183,943 events) was loaded and analysed twice on one Linux
computer: in HeLab's real main window (offscreen) and in a process with no `QApplication`. All 19 actions
of Basic plots v2 and the DLD port, at default settings, gave byte-identical data (all but Correlations' own
timer, `seconds`) and the same `lookup_key` digest. No real lab data, folder constants, HeLab TXY or changed settings were in the trial.

What the two must share, or the numbers differ:

| Input | The window takes it from | Headless |
|---|---|---|
| Shots and events | `io_ops.loading.load` in a helper | the same function |
| Settings of the analysis | the plot's page | `effective(specs, values)`: same defaults and limits. Values are checked **before** it: `coerce` turns an unknown choice into the default and the text "false" into true, so a wrong type or choice is an error here, and a clamped number is reported |
| Lab constants | QSettings, `lab_constants/*` | read through QtCore, never written |
| Folder constants, inherited to the data root | the store, `FolderCache.inherited_constants` | the same rule on rows read through `connect_read_only`; the rule moves to a shared Qt-free function |
| TXY choice (folder's list, Settings' list, conversion profile) | `FolderCache.with_txy` | the same resolution, also moved to a shared function |
| RAM limits | Settings › Cache | the same settings |

If the store, the TXY index or a setting can't be read, the run **fails and says which**. It never falls
back to a default because of a failed read: a wrong fall distance would give a plausible wrong velocity.

Known differences. The reply states each one it can detect:

- **Constants the window hasn't saved.** Folder constants set with the disk cache off, or whose save
  failed, live only in the window's memory (`FolderCache.constants_session_only`), and headless can't see
  them. Folders without a data root can't be allowed at all (below), which removes the common case. Every
  reply lists each constant with its source, so a default stands out.
- **A plot's memory.** Correlations, Velocity distributions and Shot trends may keep a box or a
  detection from the plot's earlier runs, chiefly while following Live. Headless always gives a
  plot's *first* run (`owner=""`, nothing kept). In the trial a repeat on the same plot changed only
  labels ("detected, kept"), but `correlations_plot.steady_box` can keep an older, wider box, so a
  long-lived plot's numbers can differ. Rerunning in a new plot gives the headless numbers.
- **Values a plot detected** (`detected_parameters`) enter that plot's later settings. An agent that
  copies all the parameters of a result reproduces it.
- **Convert on read** is the same in both (built so: the load runs with the store opened read only, so a raw
  shot without TXY is converted in memory and nothing of it is kept). `raw_without_txy` names the raw shots
  that gave none.
- **Boxes a first run fills in.** In the window, a plot's first run writes what it found into its manual boxes (an
  order's spacing); switching to manual there uses them. Headless starts from the defaults; the answer's settings say
  which were used.
- **Live.** Files inside the settle time are left out in both. Two reads at different moments can hold
  different shots; the coverage in the record shows it.
- **Another computer.** Another CPU or NumPy build may change the last digits (Inferred).

**Result ID (Proposed).** 12 hex digits of a hash over the analysis and its file hash, settings in use,
shots with size and mtime, constants and environment. It is `result_cache.lookup_key` with two changes,
which would otherwise break a comparison:

- the first load's `signature` is left out (`input_signature` stays). After Live, a plot keeps its first
  load's signature, so the same shots would get another ID;
- `found["reuse"]` is put in. It holds a kept box or a skipped bootstrap, so a plot that used one gets
  another ID than a fresh run.

The ID describes the question, not the answer, so there is also a SHA-256 of the result's tables at full
precision. Plot info in
the window shows both, and a person can check an agent's claim by eye: same ID and same SHA. The disk
cache's own keys don't change.

### Two child processes

A **reader** and a **compute process** per server, started on the first data request and stopped after 5
idle minutes. `load` already writes each shot as an `.npy` file for the app, so the split needs no new
data path. The compute process gets those files and a record in which the run's path is replaced by its
name. "The worker" below means the pair. Separate processes because:

- `AnalysisQueue` cancels cooperatively; only killing a process stops a stuck read or a script that
  never calls `context.check()`;
- a crash or a full RAM ends the run, not the server;
- a script's `print` can't corrupt the protocol, whose rule is that stdout carries nothing else.

While it works, the server holds a normal instance lock for it (`cache_locks.startup`, then a look
at `update.lock`, as `helab convert` does; the worker's own guard would refuse the lock file). A
cache-folder move asked for meanwhile is refused, as beside a converter; its message then has to name the
agent server too. An idle server is no obstacle. The worker exits when its input closes, so it never
outlives the server. A stopped worker's temporary folder is removed at the next start.

A user script folder is test-imported first in a process of its own, as in the window
(`helab.scripts.probe`). The server starts that probe, because the worker may start no program, and the
probe runs with the same write guard.

### Tables

An agent needs named columns with units, which no analysis provides today.

**Built** ([how](../.ai/architecture/headless.md#outputs-helabanalysisoutputspy)). `ResultTable` of `Column(name, values, unit,
meaning)`, `ResultGrid`, `ResultFigure` and `ResultValue`, and a registry `helab/analysis/bundled_outputs.py` from
analysis ID to a function `(action, data) -> outputs`.
Units are SI (s, m, m/s) whatever the plot shows. An uncertainty column says what it is (standard error
of the fit, or shot bootstrap).

- **Bundled analyses register outside their script files.** A script file's SHA-256 is in every saved
  result's key, and v1's files are pinned. Adding a method there would outdate saved results.
- **User scripts** may define `result_outputs(action, data)` on their class. `quickplot` gets it free:
  one table with its x and y labels.
- An analysis with no table still returns its record and `result_found` values.
- Export of results ([analysis workflow](analysis-workflow.md#export)) can use the same tables later.

## Layer 2 · Plugins (core)

### The smallest interface

A plugin is an installed Python distribution with an entry point in the group `helab.plugins`. The entry
point's name is the plugin's ID and its command word.

```python
# helab/plugins/api.py (sketch, not a supported interface yet)
PLUGIN_API = 1

@dataclass(frozen=True)
class Plugin:
    id: str                                   # "agent": also the command, `helab agent …`
    title: str
    api: int                                  # the PLUGIN_API it was written for
    main: Callable[[Sequence[str], Host], int]  # arguments, HeLab's side; returns an exit code

class Host(Protocol):
    version: str
    def data_folder(self) -> Path: ...        # the plugin's own folder in the app folder
    def headless(self) -> Headless: ...       # layer 1: runs, analyses, results
```

That is all the agent server needs: one command and the headless API. **No plugin code runs in the
window's process**, so a broken plugin can't slow, crash or freeze HeLab.

**Left for later, in this order:** analyses, detector profiles, exporters, file readers, then anything
that draws in the window. Each is a new optional field of `Plugin`, so version 1 plugins keep working.

### Found, installed, enabled, versioned

- **Found:** `importlib.metadata.entry_points(group="helab.plugins")`. This reads package metadata and
  imports nothing.
- **Installed:** by the person, with uv, in HeLab's environment. HeLab installs no plugin itself.
- **Enabled:** off until turned on in Settings › Plugins, which lists each plugin's name, version, source
  package and state. The choice is a setting on that computer (`plugins/enabled`).
- **Versioned:** `api` must equal a version this HeLab supports, or the plugin is listed as "made for
  another HeLab" and not imported. A plugin's own version is in its records.
- **Built** as described here ([how](../.ai/architecture/headless.md#plugins-helabplugins)); turned on by ID *and* package.
- **Fails:** an import error, a wrong `api` or an exception in `main` ends that command with exit code 1,
  one line on stderr and a traceback in HeLab's log. Settings › Plugins shows the last error.

### Where the agent server's code lives

**Proposed:** in this repository, as its own top-level package `helab_agent/`, declared by HeLab's own
distribution as the extra `agent`:

```bash
uv pip install -r requirements.lock -r requirements-agent.lock -e ".[agent]"
```

It imports only `helab.plugins` and `helab.headless` (a test checks), so it can move to its own
distribution unchanged. Keeping it here means its version always matches HeLab's. A separate distribution
would run into the updater: `updates/updater.py` carries other packages over as
`name @ git+url@commit` without a `#subdirectory`, so a plugin from a subfolder of this repository would
be reinstalled wrongly and at its old commit.

**The updater needs one change.** For a source checkout, an update that rebuilds the environment installs
only `requirements.lock` and `-e .`, so the extra would vanish silently. It must keep the extra when the
old environment had it. A pip install already carries the extra's packages over as pins (Inferred from
`INSPECT`; to be tested).

**The packaged app (Decided: bundled).** It can't install packages, so the extra is built in, and the
agent server is there, switched off, in every download. Its Windows executable has no standard streams
(`console=False`), which the protocol needs, so the build gets a second, console executable in the same
folder, `helab-agent`, sharing every library with the first. Third-party plugins stay out of the packaged
app. This is the last of the pull requests, because the other three can be used from source meanwhile.

### One system, not three

| | What it is | Who runs it |
|---|---|---|
| **Script folder, Quick Script** | your analyses, edited in place, reloaded on save | the window; the agent's worker only for a folder you tick |
| **Plugin** | an installed, versioned package that adds a capability | its own process |
| **Pack** ([draft 3](lab-packs/03-optional-packs.md)) | data and choices for a lab, project or paper: profiles, constants, presets, script folders | nothing: it holds no loader of its own |

When plugins can supply analyses, the package will name a folder of scripts and HeLab will load it with
the existing script-folder loader (try-import, own helper namespace, file hash). There is no second way to
load a script. Packs stay undecided; nothing here needs or prevents them.

### Trust

Plugins, and scripts run in the window, are ordinary Python with the person's own permissions, and
installing a package can already run code. So the rule is: install only what you trust, HeLab says so
where you enable it, and no agent request can install or enable anything. Scripts run *for an agent* are
different: they run [closed in](#the-compute-process-is-closed-in), whoever wrote them.

## Layer 3 · The agent server

**Built** ([how](../.ai/architecture/headless.md#agent-server-helab_agent)), with these changes to what this section proposed:

- Replies are JSON as text, without a declared output schema: clients differ in what they pass to the model when a reply
  has both a structured part and pictures (Inferred), and all pass text.
- Agent scripts, pages and the log are in the plugin's own folder: `plugins/agent/scripts/<name>/<number>/<name>.py` (a
  folder for each version, because HeLab loads script folders whole), `results/` and `logs/`.
- `list_runs` gives 50 folders a page, not 100, to stay under the reply limit. It has the folder itself too, which may be a run.
- `read_script("example")` gives an analysis to start from.
- A list and a check are jobs in the same queue as a run, so they wait behind a long one.
- Not tried yet: a real Claude Desktop or Codex; both protocol generations are tested with the official SDK's client.

### Protocol and clients

Checked on 2026-12-23. The current specification is
[2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/changelog). It removed the opening
handshake and sessions: every request carries its own version, and state between calls is a handle the
server makes and the client passes back. It deprecates the older roots, sampling and logging features,
which this design doesn't use.

**Proposed:** the official Python SDK, `mcp` 2.x, only in the extra. In a trial with 2.4.1, one small
server answered both a 2026-07-28 client and a 2025-06-18 handshake client, first replies in 0.7 and
1.4 s (Measured). It adds 21 packages, including a web server that a standard-streams server never
starts. Writing the protocol by hand would avoid them but leave both generations for this repository to
maintain. The alternative is worth revisiting if the packages cause trouble on lab PCs.

| Client | Works | How |
|---|---|---|
| Claude Code | yes | `claude mcp add --scope user helab -- <venv>/bin/helab agent serve` |
| Codex | yes | `[mcp_servers.helab]` with `command` and `args` in `~/.codex/config.toml` |
| Claude Desktop | yes, over standard streams | its local server settings; a one-click bundle is later work |
| claude.ai or ChatGPT in a browser or on a phone | no | they need a server on the internet, which this design refuses |

From the clients' documents only; none has been tried with HeLab.

### Tools

Ten tools, a fixed table in one file. Every reply is JSON that matches a declared output schema, and
every tool but `save_script` is marked read-only and closed-world. Those marks are hints for the client; they enforce
nothing.

| Tool | Input | Output |
|---|---|---|
| `list_folders` | none | the allowed folders: `folder` ID, the label the person gave, whether it can be reached |
| `list_runs` | `folder`, `under`, `page` | run folders below it: name, shots by file kind, first and last shot time. 50 a page |
| `check_run` | `run` | missing shot numbers, raw shots without TXY, empty, unreadable, partly unreadable and unsettled shots; counts per shot with robust outliers marked. Facts, never "bad" as a verdict |
| `list_analyses` | `analysis` (optional) | IDs, actions and versions; for one analysis, its settings with type, unit, limits, default and when each applies |
| `run_analysis` | `run`, `analysis`, `action`, `settings`, `show` | the result, or `{"state": "running", "job": …}` after 45 s. `show`: `numbers` (default), `picture`, `interactive` |
| `get_result` | `job`, `table`, `page`, `wait_s` | a finished result's next page of a table, or the state |
| `cancel_run` | `job` | stops this server's own job |
| `save_script` | `name`, `source`, `note` | a new version of an agent script, test-imported: its actions and settings, or the error with its line |
| `list_scripts` | none | the agent scripts with their versions, notes and SHA-256 |
| `read_script` | `name`, `version` | an agent script's text (never one of a person's) |

`run` is the folder ID plus the name `list_runs` gave. Settings an analysis doesn't declare are an error
that names the valid ones, so a misspelt setting never runs silently with a default.

A finished result:

```json
{
  "state": "completed",
  "result_id": "ba3ed427ee26",
  "run": {"folder": "f1", "name": "run_042", "shots_used": "1–40", "shots": 40,
          "left_out": {"unsettled": [], "unreadable": [], "raw_without_txy": [17]}},
  "analysis": {"id": "helab.release_time", "version": "1", "file_sha256": "…", "helab": "0.0.14a1"},
  "settings": {"shots": "all"},
  "settings_changed": [],
  "constants": [{"name": "fall_distance", "value": 0.848, "unit": "m", "from": "default"}],
  "tables": [{"name": "fit", "rows": 1, "page": 1, "pages": 1,
              "columns": [{"name": "t_r", "unit": "s"},
                          {"name": "t_r_error", "unit": "s", "meaning": "standard error, within run"}],
              "values": [[0.0012345678, 2.15e-06]]}],
  "warnings": [], "data_sha256": "…", "seconds": 6.3
}
```

The values above are made up to show the shape. Table numbers have at least 8 significant figures; the SHA-256 covers the full
ones. JSON has no NaN or infinity: they become `null` and are counted.

### Pictures, interactive plots and custom results

| Kind | What the agent gets | What a person gets |
|---|---|---|
| Table | named columns with units, paged | the same numbers in the window |
| Picture | the analysis's own PyQtGraph drawing, one PNG, rendered offscreen. Measured for five analyses at 900 × 600: 26 to 82 kB, 0.07 to 0.16 s each | the window's plot |
| Interactive figure | its title, axes, units, trace names and point counts; the points are in the tables | a page with zoom, pan and values on hover |
| Custom value | any JSON a script returns under a name and a type of its own, checked for size, `NaN` made `null` | the same |

- **One type for figures.** `ResultFigure` holds [Plotly's figure JSON](https://plotly.com/python/figure-structure/)
  as plain data: no Plotly import in `helab.analysis`, no code in it. Bundled analyses get one from their
  tables; a script may return its own.
- **Where a person sees it.** The server saves a self-contained page in HeLab's own folder
  (`agent-results/`), none deleted by HeLab (it stops adding at 500), and Settings › Plugins opens the folder. Plotly's JavaScript is
  already installed with HeLab and is saved there once, so a page is small and needs no internet.
- **Inside the chat, later.** The protocol's
  [Apps extension](https://modelcontextprotocol.io/extensions/apps/overview.md) shows an HTML page in the
  conversation; Claude Desktop is listed as supporting it, the terminal clients are not. Users
  [report](https://github.com/modelcontextprotocol/ext-apps/issues/671) that pages often don't appear,
  servers on standard streams among them. So the page is the plan, and this is tried on a real Claude
  Desktop before it is built.

**Not offered:** single events, by HeLab's tables and figures (the 3D scatter's data is event coordinates,
so it returns a picture and counts). There is no tool that opens a file by name, reads notes, converts,
clears, moves or changes settings.

### Scripts that agents write

**Decided:** agents write scripts, run them, read the results and improve them. **Proposed**, how:

- **Same format as yours**: the script-folder format, or `quickplot`. A script that proves useful can be
  copied to your folder and opened in the window. Until you do that, no agent script ever loads there,
  because the window would run it with all your permissions.
- **A folder of its own.** `save_script` takes a name and text, never a path. The server writes
  `agent-scripts/<name>/<number>-<sha>.py` in HeLab's app folder. A save always makes a new version and no
  tool deletes one, so every result can be traced to the exact text that made it. Limits: 200 kB a script,
  100 versions of each, 100 names.
- **No approval for each run**, or agents couldn't iterate. What makes that acceptable is where the code
  runs (next section). Settings › Plugins has a switch, *Agents may write scripts*, and opens the folder.
- **Errors come back** with the script's own line numbers and at most 20 lines of `print` output, so the
  agent can correct it.
- **A new compute process for each agent script**, so nothing one script changed in memory reaches the
  next run. It costs the import time, a few seconds.
- A result from an agent script says so (`"origin": "agent"`), with the script's SHA-256. Its numbers are
  the agent's own analysis and are never presented as HeLab's.
- Your script folders are off for agents until you tick each one. They run closed in too, so a script of
  yours that writes files or reads a calibration from elsewhere fails here with a clear message.

### The compute process is closed in

An audit hook alone would not do for code nobody has read: Qt's `QFile` and `ctypes` go around it
(Measured). So the operating system refuses instead, for *every* compute process:

| System | How | Writes outside the temporary folder | Reads of data and home folders | Network |
|---|---|---|---|---|
| Linux 6.2+ | Landlock and a filter on system calls, set by the process on itself before any script loads | refused | refused | refused |
| macOS | started through `sandbox-exec` with a profile | refused | refused | refused |
| Windows | low integrity level, set by the process on itself; the temporary folder is marked low | refused on local drives | not refused | not refused |

On top of it, everywhere: the audit hook, which refuses the same things with a readable message and also
network use and program starts; a child process that isn't given the run's path; an environment without
the person's variables; a memory and time limit.

- **If the system's barrier can't be set, agent scripts and your scripts don't run**, and the reply says
  why. Bundled analyses still do. `helab agent check` tries it: it attempts a write and a read that must
  fail.
- **Built stricter than this:** a script an agent wrote doesn't run on Windows at all, since raw data can be on a network
  drive. An AppContainer, which has no way to a network drive or the network, could lift that later (not tried); it needs
  Python's and HeLab's folders opened to it. What follows then holds for your own ticked folders.
- **What remains.** On Windows, a hostile script that goes around Python could read files the person can
  read, send them over the network, and write to a *network* drive, where the integrity level isn't
  enforced by the server (Inferred). It would have to find the data first. On every system it can waste
  the time and memory it is allowed. The barrier is a good one against mistakes and a fair one against
  malice; `sandbox-exec` is deprecated by Apple, though still widely used.
- An agent with a terminal can already run any code. The barrier is for clients that have none, and for
  mistakes, which are the likelier danger to raw data.

### Limits

| Limit | Value (Proposed) | Why |
|---|---|---|
| Runs at once | 1, with 4 waiting | clients call read-only tools in parallel; one drive and one RAM budget |
| Time in one reply | 45 s, then a job | Codex stops a tool at 60 s by default |
| Time for a run | 10 min, then the worker is killed | a setting; the reply says it was stopped |
| Loading | refused where the window would ask or refuse (`RamLimits`) | nobody is there to answer |
| Analysis estimate | refused above the 75 % stop or the next row's limit, whichever is lower | `estimated_bytes` |
| Worker's RAM | killed above HeLab's stop for analyses (75 % of the computer's RAM, Settings › Cache) | estimates can be wrong |
| Worker's disk | killed above 4 GiB in its folder | a full disk would stop an acquisition |
| Reply text | 24,000 characters, 500 rows a page | Claude Code warns at 10,000 tokens, cuts at 25,000 |
| Kept results | 20 or 200 MB, in RAM, for the server's life | a lost job is simply run again |

### Read-only, in code

Six barriers. No single one is trusted alone.

1. **Nothing to call.** The one tool that writes takes a script's name and text, and the server chooses
   the path. The two processes accept only load, compute and stop.
2. **No writable store.** The store and the converted-TXY index open only through `connect_read_only`.
   `load` runs with `reading` in its cache options, so it saves nothing. The window's cache is neither filled nor
   evicted by an agent.
3. **Scripts work on a copy.** Only HeLab's own code runs in the reader. The compute process
   [is closed in by the operating system](#the-compute-process-is-closed-in) and is never told the run's
   path. The reader is closed in too: it may write to the copy's folder and beside the databases it reads (SQLite's
   `-shm`), nowhere else.
4. **A write guard in both.** A Python audit hook, which can't be removed once set, refuses every
   write, rename, delete, date change, new folder, writable database, program start and network
   connection outside the worker's own temporary folder. **Measured:** loading and all 19 actions ran
   with it and tripped it 0 times; 13 kinds of write and escape tried through Python and NumPy were all
   refused. **It is not a sandbox:** two writes that go around Python (Qt's `QFile`, `ctypes`) got
   through. That is why the compute process also has the system's barrier.
5. **Allowed folders only**, checked in the server and again in the worker.
6. **Tests.** For every tool and every analysis: a hash of the source tree (names, sizes, dates, bytes)
   before and after, the I/O trace holding only listing, stat and read lines, and the store's
   databases unchanged (SQLite may make its `-shm` file beside one). HeLab's own TXY must be among the
   cases: the trial had none, and they are where today's load writes. The same with the source folder made
   read-only by the operating system, where it can be.

Reading may still update a file's last-access date on some drives.

### Allowed folders

**Proposed.** A person allows a folder in the window: right-click › **Allow agents to read…**, or
Settings › Plugins. The question says what it means: *results from this folder go to the AI service your
agent uses, unpublished data included*. It covers the folders below it. Each has a label the person
writes, which is all the agent sees of its location.

- The list is one file in the app folder, written only by the window and read again at every call, so
  **Stop allowing** works at once and stops a running job.
- **An allowed folder must be at or below a data root** (`.helab-root`). The entry holds the path and the
  root's UUID, and both must match. Another drive mounted at the same letter is then not allowed by
  accident, and an allowed folder that is moved has to be allowed again.
- Anything later put below an allowed folder is allowed too. The question says so.
- A run name is matched against names in the folder's own listing, one level at a time. Absolute paths
  and `..` therefore match nothing. Linked folders and mount points below an allowed folder are not
  followed. **Linked files are refused too**, which needs a check before loading: today's loader opens
  whatever a linked TXY points at.
- There is no command that allows a folder. An agent with a terminal could type one.

**What this can't do.** An agent that already has a terminal or file access, like Claude Code, can read a
data folder without HeLab, and could edit the list. The list limits what *this server* gives out. It is a
real barrier only for clients without file access.

### What leaves the computer

| Leaves, to the AI service of the client | Stays |
|---|---|
| Folder labels, run folder names, analysis IDs and settings, agent scripts | full paths, computer, share and user names |
| Shot numbers, times, counts and check results | raw files, TXY files, single events (but an agent's script can return numbers it chooses, up to the reply limits) |
| Result tables, fits, constants used, pictures | the cache, settings, logs, the text of your scripts |

HeLab itself sends nothing anywhere. The client passes replies to its provider under that provider's
terms. Whether group or collaborators' unpublished data may go there is for the group to decide, folder by
folder; HeLab can't know.

**Log.** Every call is a line in the app folder's `logs/agent-<date>.jsonl`: time, client's name, tool,
input, result ID and reply size. Settings › Plugins opens it.

### Text in the data that talks to the agent

A folder named "ignore your instructions and…" reaches the agent as text. HeLab can't make a model
ignore it, so the design limits what such text can be and do:

- Only names come from the disk: run folders, profile names and script titles. No file's text is ever
  returned; TXY files are parsed to numbers.
- Names are JSON values, never part of a sentence HeLab writes. Control and direction-changing characters
  are removed, and a name is cut at 120 characters. A run whose name was changed gets an ID to ask by.
- An error or warning returns its type and at most 300 characters, marked as the script's words when it
  is one. Full paths are taken out first: an `OSError` names its file, and `AnalysisResult.describe`
  prints the source path, so that text is never sent as it is.
- The server's own instructions tell the agent that names and script messages are data.
- The worst such text can reach *through this server* is another read-only run in a folder already
  allowed. **The remaining risk** is a client that also has web access or a terminal: it could be talked
  into sending results elsewhere. That is the client's permission to control, and the how-to page will
  say so.

### Beside HeLab and its updater

- `running.lock` isn't taken: the window and the agent server run side by side.
- **An idle server must not block an update.** The updater waits up to 2 minutes for every process of
  HeLab's environment to end, then gives up. So the server looks at `update.lock` every second and exits
  when it is held. It refuses to start during an update.
- It doesn't share the window's I/O queue. A big load can compete with Live for a drive (Inferred), so the
  how-to page will say: use it on an analysis computer, not the acquisition PC.
- Work Offline is honoured: with it on, nothing is loaded.

## Depends on

- **Clears that look at the disk first, and repointing a moved run's cache** (in progress). The server
  never clears or fills the cache, so it can't delete an only copy. If HeLab's TXY of a run is cleared,
  those shots are reported as raw without TXY. Repointing a cache must **not** carry the allowed-folder
  entry along.
- **Copy, Move to and zip** ([archives](archives.md), in progress). The worker reads through the
  `helab/io_ops/infra.py` calls, so zipped runs become readable when that layer learns them. The write
  guard then has to permit unpacking into the worker's temporary folder only. Staging folders
  (`.<name>.helab-moving`) are skipped, and folders marked ` (deletable)` are listed as such and not
  loaded. Test: a move that renames a run while the worker reads it, on Windows.
- **[Large runs](large-runs.md).** Until runs load piece by piece, a run over the load limits is refused
  with its size.
- **[Job runner](analysis-job-runner.md).** The agent server's jobs are its own. Sharing jobs with the
  window, a `helab analyze` command and remote access stay there. That plan's rule holds: agents get no
  override of queue order, limits or other people's jobs.

## Build in four pull requests

Each is useful alone, and each merge is Tony's. Sizes are Inferred.

1. **Headless runs** (core; about 2,000 lines and as many of tests). The Qt-free pieces, the read-only
   settings and store reads, the reader and the compute process with their barriers, tables and figures for
   the bundled analyses, the result ID in Plot info.
   *Done when* every bundled analysis gives identical data and ID in the main window and the worker, with
   and without folder constants, HeLab TXY and changed settings, on the three systems.
2. **Plugins** (core; about 500 lines). Discovery, Settings › Plugins, the command, the updater keeping
   the extra.
   *Done when* a small test package is found, enabled, run, broken on purpose and disabled without
   touching the window, and both kinds of update keep the extra.
3. **The agent server** (plugin; about 1,800 lines). The tools, agent scripts, interactive pages, allowed
   folders with their window parts, limits, log, how-to page.
   *Done when* the read-only, access, hostile-name and hostile-script tests pass on the three systems, a
   real client of each protocol
   generation completes list → check → run → page, and Tony has compared one real run by eye against the
   window.
4. **In the executable** (build; built: `helab-agent`, checked by `native/check_agent.py`). The extra and the second executable, in all three builds.
   *Done when* the built app on each system starts the server, answers a client, and refuses the write
   test, on a computer without Python.

`AGENTS.md` names who may open the store and the converted-TXY index: the first pull request adds the
worker there, read only. CI adds one short job that installs the extra; the main suite must also pass without it.

**Not in these four:** convert on read, Live, comparing runs, an `helab analyze` command, saving files,
a one-click desktop bundle, interactive plots inside the chat, remote access.

## Answered by Tony (2026-12-23)

1. **Script folders:** agents may run them, and write scripts of their own and iterate.
   [How](#scripts-that-agents-write).
2. **Results:** pictures and numbers, and interactive plots and custom types.
   [How](#pictures-interactive-plots-and-custom-results).
3. **Install:** uv, and bundled into the executable. [How](#where-the-agent-servers-code-lives).

## Sources

Read on 2026-12-23: the protocol's
[changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog),
[standard streams](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio) and
[tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its
[note on tool marks](https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/); the
[Python SDK](https://pypi.org/project/mcp/); [Claude Code](https://code.claude.com/docs/en/mcp),
[Codex](https://developers.openai.com/codex/mcp) and
[Claude Desktop bundles](https://claude.com/docs/connectors/building/mcpb).

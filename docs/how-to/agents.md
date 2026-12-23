# Let an AI agent analyse runs

An AI agent on your computer (Claude Code, Codex, Claude Desktop) can list your runs, check them, run HeLab's
analyses, write analyses of its own and read the numbers with their units. Through HeLab it can change
no data, cache, setting or script of yours, and is given runs only from the folders you allow. On Windows that doesn't hold for
[your own script folders](#your-own-script-folders), if you tick any.

!!! warning "Results leave this computer"
    Numbers, plots, folder names and settings go to the AI service your agent uses, unpublished data included. Allow a
    folder only if your group agrees to that. HeLab itself sends nothing.

Clients in a browser or on a phone can't use it: it never opens a port.

## Set it up

1. The downloaded app has all it needs. For HeLab run from its source folder, quit it and install the extra there:

    ```bash
    source venv/bin/activate        # Windows: venv\Scripts\activate
    uv pip install -r requirements.lock -r requirements-agent.lock -e ".[agent]"
    ```

2. Start HeLab. In Settings › **Plugins**, tick **agent** and press **Save**.
3. Right-click a folder in the folder list › **Allow agents to read…**. Give it a name: agents see that, never where it is. Links aren't
   followed, in it or on the way to it: allow the folder itself.
   The folder needs a [`.helab-root`](data-root.md) at or above it.
4. In a terminal, try it. This also prints the command for the next step:

    | HeLab | Command |
    |---|---|
    | macOS app | `/Applications/HeLab.app/Contents/MacOS/helab-agent check` |
    | Windows app | `& "C:\path\to\HeLab\helab-agent.exe" check` (PowerShell) |
    | Linux app | `/path/to/HeLab/helab-agent check` |
    | Source folder | `helab agent check` |

5. Tell your client how to start it: the same program with `serve`. For Claude Code, run the line `check` printed, such as:

    ```bash
    claude mcp add --scope user helab -- /Applications/HeLab.app/Contents/MacOS/helab-agent serve
    ```

    For Codex, in `~/.codex/config.toml`:

    ```toml
    [mcp_servers.helab]
    command = "/Applications/HeLab.app/Contents/MacOS/helab-agent"
    args = ["serve"]        # from a source folder: command = ".../venv/bin/helab", args = ["agent", "serve"]
    ```

    Claude Desktop takes the same command and arguments in its settings for local servers.

Then ask, for example: *List my runs in December, check the last one, and give me the release time with its uncertainty.*

## Check what it tells you

Every result has a **result ID**, 12 letters and digits. Ask the agent for it, plot the same analysis of the same run in
HeLab, and open the plot's **Plot info**: the same ID there means the same shots, settings, constants and code. The
SHA-256 beside it then says whether the numbers are the same too.

- A result names each constant it used and where its value came from. `default` means nobody set one for this run.
- A result from a script an agent wrote says so. It is the agent's own analysis, not one of HeLab's.
- `check_run` reports facts (missing shot numbers, counts far from the median). Whether a shot is bad is for you to say.

## Plots you can open

Asked for an *interactive* plot, the agent has HeLab save a page with zoom and values on hover. Settings › **Plugins** ›
**Open results folder** shows them; HeLab deletes none, and stops adding at 500 until you remove some. They need no internet.

## Scripts agents write

On macOS and Linux, agents save scripts in a folder of their own, every version, and run them on a copy of a run's shots.
The operating system closes those runs in. **On Windows agents can't write scripts**, because Windows can't keep one from
your network drives and other files: they run HeLab's analyses, and your script folders that you tick.

| | A script can't write outside its own folder, whatever the drive | It can't read your files | It can't use the network |
|---|---|---|---|
| macOS | yes | yes | yes |
| Linux (6.2 or later, x86-64 or ARM64) | yes | yes | yes |
| Windows (your ticked folders only) | on the computer's own drives; on a network drive only Python's own ways are stopped | **no** | **no**, only Python's own ways are stopped |

On macOS and Linux a script can read the copy of the run, its own folder and the software it runs on: Python and its packages,
HeLab, the system's libraries and fonts. Everything else is refused: your home folder, other people's, other drives and network
shares, HeLab's settings and cache, runs you didn't allow, passwords and keys of other programs. What stays visible:

- that a file or folder exists at a place the script guesses, its size and dates, and the names of connected drives,
- the software itself. Anything of yours put into Python's packages folder counts as software.

Where the system can't do this, scripts don't run and HeLab's own analyses still do. `check` tells you.

HeLab takes the places of your folders out of its replies. A script could still find ways to say where it runs, so give an
agent nothing whose folder name alone is a secret.

To use a script yourself, read it (Settings › **Plugins** › **Open scripts folder**), then copy it to
[your script folder](write-a-script.md): in the window it runs with all your permissions. **Agents may write scripts**
switches the whole thing off.

## Your own script folders

They are off for agents until you tick them in Settings › **Plugins**. Agents see their names, settings, what they print and
their error messages, not the files.

- **macOS and Linux:** they run closed in as in the table, so a script that reads a file from elsewhere fails there.
- **Windows:** a script can read any file you can, network drives included, and use the network. The list of folders you
  allowed doesn't hold for it. Tick a folder only if you trust every script in it with your other files and the network.

## Limits

- One run at a time, at most 10 minutes. A reply that takes over 45 seconds gives the agent a job to ask for again.
- Numbers are rounded to at least 8 significant figures in replies, never in the analysis. Long tables come in pages.
- When the client closes, the server and everything it runs end with it.
- The same [RAM limits](../reference/settings.md#cache) as in the window.
- An agent with a terminal, like Claude Code, can read any of your files without HeLab. The list of folders limits what
  *HeLab* gives it, nothing else.
- A folder's or a script's name reaches the agent as text, and text can try to talk an agent into things. Through HeLab
  it could only cause another analysis. If the same agent also browses the web, look at what it is allowed to do there.
- Use it on an analysis computer, not on the one that takes data: a big run read by an agent competes for the drive.

Stop at any time: Settings › **Plugins** › **Stop allowing** works at once and ends a run in progress. Turning **agent** off
there (then **Save**) ends the server too, also one that is running. Every call is
logged (**Open logs folder**).

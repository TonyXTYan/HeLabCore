# Install and open your first folder

## Download a release build

HeLab works with your own data and built-in plots. No private repository, Git or separate
Python installation is needed for the packaged app.

1. Open [Releases]({repo_url}/releases). Pick a version and expand **Assets**.
   An alpha is a pre-release. Choose an app archive rather than the source code.
2. Extract the entire ZIP. Keep the files in the extracted folder together.

    | System | Download | Launch |
    | --- | --- | --- |
    | macOS | `HeLab-macos.zip` | Move `HeLab.app` to Applications and open it. |
    | Windows | `HeLab-windows.zip` | Open `HeLab.exe` inside the extracted folder. |
    | Ubuntu | `HeLab-ubuntu.zip` | Run `./HeLab` in the extracted HeLab folder. If needed, run `chmod +x HeLab` first. |

3. Check the version under **Help › About HeLab**, then [open a data folder](#find-your-data-folder).
   Quit any running copy before switching installations.

## Install from source

For development or extra Python packages, install Git and [uv](https://docs.astral.sh/uv/).
HeLab supports Python 3.11 through 3.14. These steps use the release build's Python 3.13.

1. Install uv (once per computer), then open a **new** terminal so `uv` is found:

    ```bash
    # macOS / Linux
    curl -LsSf https://astral.sh/uv/install.sh | sh
    ```

    ```powershell
    # Windows
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    ```

2. Clone HeLab and create its Python 3.13 environment:

    ```bash
    git clone {repo_url}.git HeLabCore
    cd HeLabCore
    uv python install 3.13
    uv venv --seed --python 3.13 venv
    ```

3. Install and run the checkout using the commands for your platform.

    **macOS or Linux**

    ```bash
    uv pip install --python venv/bin/python -r requirements.lock -e .
    venv/bin/helab --version
    venv/bin/python -m helab
    ```

    **Windows PowerShell**

    ```powershell
    uv pip install --python .\venv\Scripts\python.exe -r requirements.lock -e .
    .\venv\Scripts\helab.exe --version
    .\venv\Scripts\python.exe -m helab
    ```

Repeat the last command from the checkout next time. For a tagged Python install, see
[Update and restart](../how-to/update.md#update-and-restart-a-pip-install).
On Windows, launch on the desktop. An elevated SSH session can create cache folders that
a normal launch cannot write to.

## Try the example first

With no Live folder set to open at launch, the first tab and new tabs show the
local examples folder. [Try three synthetic shots](example.md) or open your own
folder directly. If you previously relied on HeLab finding a mounted lab drive
at startup, open that path explicitly with **File › Open**.

If you open freshly extracted example files and see “TXY files are still being
written”, wait for the files to settle (five seconds by default) and choose
**Retry**. HeLab applies this check to every TXY folder.

## Find your data folder

Start with a folder of TXY shots such as `d_txy_forc1.txt`, one event per line
(time in seconds, X and Y in metres). For raw `d<N>.txt` files, first check your detector
profile and [convert to TXY](../how-to/convert-txy.md). Verify the [lab parameters](../reference/settings.md#lab-parameters)
for your experiment before interpreting physical quantities.

The window has three parts: the folder panel on the left, the plot area in the middle, and the
plot settings and **Scripts** panel on the right. The empty plot area suggests the next step.

To go to your data:

- type its path in the box at the top of the folder tab (for example `/Volumes/Data/2026/run 1`
  or `D:\data\run1`) and press Return, or
- use **File › Open**, or
- double-click folders in the tree. **Up Dir** in the left toolbar goes one level up, and
  **New Tab** opens another folder tab.

## Read the folder tree

The tree shows **Name**, **Modified**, **Counts** (shots found) and **Status** for each folder.
Counts and status appear once a folder has been checked: select it, or use **Check folder
status** in the left toolbar (its small arrow chooses folders in view, the current folder, or
subfolders to a depth). **View › Automatically Check Folder Status in View** does this for you;
it is off at first.

The status icon compares the raw `d<N>.txt` and TXY files in the folder:

- a green tick: every shot has both its raw and its TXY file;
- a yellow, amber or red icon: some shots have only one of the two (hover the row for details);
- a grey circle with a dot: no data files here, but some subfolders have data;
- a dashed circle: no data files here, and what its subfolders hold isn't known yet;
- a small grey dot: no data here at all.

Small badges beside the status icon tell you more. The ones you meet first:

- a green box: the folder's data is loaded in RAM;
- a package: the folder's data is in the disk cache (with a clock: the folder may have changed
  since);
- a blue anchor: the folder holds a `.helab-root`, so it and its subfolders can use the disk
  cache (see [Mark a data root](../how-to/data-root.md)).

Hover any row for a tooltip that spells out what is known about it, and when.

## Load a folder's shots

Select a folder: HeLab loads its TXY files into RAM by itself (**View › Toggle Auto Load to
RAM** turns this off). You can also right-click a folder and choose **Load data**.

The lines under the path box show the selected folder, how many TXY files were found and
loaded, and the folder's cache state. **Folder details**, below the tree, shows a running load's
progress and time left. Press Esc, or **Cancel** on that line, to stop a load.

If a folder is already in the disk cache, its data shows at once and the line says
"Checking for changes…" while HeLab checks the folder.

## Open your first plot

In the **Scripts** panel on the right, choose a group (for example **Basic Plots** or **DLD
Front Panel Port**) and click **Plot** beside a script such as "Counts per shot". The plot opens
in the middle, on the data the current tab has loaded; its settings show in the panel above the
scripts. If no data is loaded yet, the status bar says "load a folder's data first". Basic Plots
lists its versions, newest first: see [Plot a folder with Basic Plots](../how-to/basic-plots.md).

## Next steps

- Let HeLab keep loaded data on disk between sessions: [Mark a data root](../how-to/data-root.md).
- How the RAM and disk cache work: [How HeLab caches data](../explanation/cache.md).
- Follow new shots as they arrive: [Live](../how-to/live.md).
- Convert raw files to TXY: [Convert TXY](../how-to/convert-txy.md).
- Write your own analysis: [Write a script](../how-to/write-a-script.md).

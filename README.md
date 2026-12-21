# HeLabCore

HeLabCore is the public home of HeLab, the **H**elium **E**xperiment **L**ab **A**nalysis
**B**oard: a desktop app for looking at delay-line-detector (DLD) data from a cold-atom
experiment while it comes in.

[![python](https://img.shields.io/badge/python-3.13-blue.svg?style=flat&logo=python&logoColor=white)](https://docs.python.org/3/whatsnew/3.13.html)
[![pyqt6](https://img.shields.io/badge/pyqt-6-000000.svg?style=flat&logo=qt&logoColor=white)](https://www.riverbankcomputing.com/static/Docs/PyQt6/introduction.html)
[![ci](https://img.shields.io/github/actions/workflow/status/TonyXTYan/HeLabCore/dev-cicd.yml?label=ci&logo=githubactions&logoColor=white)](https://github.com/TonyXTYan/HeLabCore/actions/workflows/dev-cicd.yml)
[![licence](https://img.shields.io/github/license/TonyXTYan/HeLabCore?color=blue)](LICENSE)

HeLab was written for a metastable helium BEC experiment, whose detector records each atom as a
(time, x, y) event. It:

- browses folders of shots and loads each shot's TXY events, with a disk cache so large runs
  open quickly the second time;
- follows a folder live, plotting new shots as the experiment writes them;
- converts raw detector files (`d<N>.txt`, the TDC's pulse times) to TXY, reproducing the
  MATLAB converter the group used before (`helab convert`, also headless);
- runs analysis scripts as interactive plots, and lets you write your own.

## Start here

[Download HeLab](https://github.com/TonyXTYan/HeLabCore/releases) ·
[User manual](https://tonyxtyan.github.io/HeLabCore/) ·
[First plot](docs/getting-started/install.md#open-your-first-plot)

HeLab runs on its own. The packaged app includes Python, built-in analyses and an offline
manual. You can open your data without Git, an account or a lab repository.

1. Choose a release and expand **Assets**. An alpha is a pre-release. Download the ZIP for
   your system and extract the whole archive. The **Source code** links are for developers.
2. On macOS, open `HeLab.app`. On Windows, open `HeLab.exe` in the extracted folder.
   On Ubuntu, run `./HeLab` inside the extracted HeLab folder. Keep its supporting files together.
3. Use **File › Open** to select a folder with TXY shots. Once it loads, in the **Scripts**
   panel choose **Basic Plots** in the group list, then **Plot** beside **Counts per shot**. For raw pulses, start with the
   [converter guide](docs/how-to/convert-txy.md).

**No data yet?** Use **File › Try example data** and check for
12, 24 and 18 events. The [synthetic example guide](docs/getting-started/example.md)
also walks through a shared script. The built manual includes the example ZIP.
Older releases can open the extracted TXY folder with **File › Open**.

To create the same ZIP directly from this checkout, run the following from the
repository root. Only Python is needed. Choose a new filename to keep earlier
examples intact.

```bash
python docs/hooks/first_plot.py HeLab-example.zip
```

### Use your own experiment settings

- Check **Settings › Lab parameters** and **Settings › TXY converter** before interpreting
  results. A detector profile controls conversion. Lab parameters affect analysis.
- Choose **Load Scripts…** in the Scripts panel to add a trusted local folder. The
  [example analysis](docs/how-to/write-a-script.md) plots mean arrival time per shot.
- For a group, see [Share scripts and detector profiles](docs/how-to/share-scripts.md).
  A shared folder or private repository is optional.

HeLab's defaults (detector constants, conversion profiles, the analyses in `helab/scripts/`) are
examples from a helium BEC experiment. For another DLD setup, check the
[settings reference](docs/reference/settings.md) and choose or create a profile appropriate
to your detector.

## Install from source

Use this route to develop HeLab or install additional Python dependencies. Install Git first.

HeLab runs on Python 3.11, 3.12, 3.13 and 3.14; CI tests all four on macOS, Windows and Linux, and the
released app is built with 3.13. These steps use [uv](https://docs.astral.sh/uv/), which installs
Python by itself, so you don't need a system Python, conda or admin rights.

1. Install uv (once per computer), then open a **new** terminal so `uv` is on your `PATH`:

    ```bash
    # macOS / Linux
    curl -LsSf https://astral.sh/uv/install.sh | sh
    ```

    ```powershell
    # Windows
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    ```

2. Clone this repository and create a Python 3.13 environment (3.11, 3.12 or 3.14 work the same way):

    ```bash
    git clone https://github.com/TonyXTYan/HeLabCore.git
    cd HeLabCore
    uv python install 3.13
    uv venv --seed --python 3.13 venv
    ```

    `--seed` installs `pip` inside the environment. The commands below explicitly select
    this environment, so they also work without activation.

3. From the checkout, install the locked dependencies and the editable application.
   Choose the commands for your platform below.

    **macOS and Linux**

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

Repeat the last command to launch again. To use short commands such as `helab` or `pytest`,
activate this environment with `source venv/bin/activate` (macOS/Linux),
`.\venv\Scripts\Activate.ps1` (PowerShell) or `venv\Scripts\activate.bat` (cmd).
For the optional compiled converter, run `python native/build.py` in that environment
with a C compiler installed. For headless conversion see the [CLI reference](docs/reference/command-line.md).

Notes:

- Without uv: with Python 3.11, 3.12, 3.13 or 3.14 already installed, `python3.13 -m venv venv` (or that
  version's `python3.x`), activate the environment, then run
  `python -m pip install -r requirements.lock -e .`.
- On a shared lab PC, the bare `python` may be an old interpreter. Use the one in `venv`.
- On Windows, start HeLab from the desktop rather than over SSH: an administrator's SSH session
  runs elevated and can leave cache folders a normal launch can't write to.
- To run the app with no window (for example on a server), set `QT_QPA_PLATFORM=offscreen`.
- Cached raw pulses are kept in `.hlb` files. [docs/hlb-format.md](docs/hlb-format.md) describes
  them, with Python and MATLAB examples; `helab cache dump FILE.hlb` and
  `helab cache export FILE.hlb|--folder FOLDER --to npz|mat|csv` read them.
- Updating dependencies: edit `requirements.txt`, then refresh the lock with
  `uv pip compile requirements.txt --universal --python-version 3.11 --no-header --upgrade -o requirements.lock`
  and commit both. `--python-version 3.11` is the oldest Python HeLab supports, so the one lock
  serves 3.11 to 3.14. Where a package's newest release drops 3.11, the lock keeps its last 3.11
  release for 3.11 alone (NumPy, SciPy and contourpy today); a package with no release for one of
  them fails this step rather than CI.
  Keep `--no-header`: HeLab's in-app updater, up to 0.0.8, reads a `--python-version` in the lock's
  header as the only Python the new version runs on, and would refuse to update on any other.

## Your own data

HeLab never changes or deletes your raw files or existing TXY files. To try it, open a folder of
TXY files (`d_txy_forc<N>.txt`, one atom per line: time in seconds, x and y in metres) or raw
`d<N>.txt` files, as [the getting-started page](docs/getting-started/install.md) describes.

## Testing

Run the tests from the activated `venv`:

```bash
pytest                                              # all tests, one process
pytest tests/test_foo.py                            # one file
pytest -n 8 --reruns 5 --reruns-delay 1 --verbose   # in parallel (CI's exact options: .github/workflows/ci-test.yml)
```

`-n` runs worker processes ([pytest-xdist](https://pypi.org/project/pytest-xdist/)); use
`--reruns` with it ([pytest-rerunfailures](https://pypi.org/project/pytest-rerunfailures/)),
because parallel Qt and timing tests occasionally race. A test that passed only on a retry shows
as `RERUN`.

Tests run Qt headlessly (`offscreen`); set `HELAB_SHOW_GUI=1` to watch the windows.
`tests/test_typing.py` runs mypy and pyright, so type errors fail the suite. Test files ending in
`.disabled` are skipped on purpose.

Some tests need real detector data that isn't in this repository, and skip without it:

- `tests_sample_data/`: pairs of raw `d<N>.txt` files and the `d_txy_forc<N>.txt` the original
  MATLAB converter wrote from them, used to check HeLab's converter byte for byte. Drop such a
  folder of your own into the checkout to run these tests.
- HeLab's larger test data set (`HELAB_TESTDATA`, see `tests/test_convert_testdata.py`) is
  private; CI downloads it only when it has the token.

On Windows, if pytest crashes during clean-up with `WinError 5` for `pytest-current`, give each
run its own scratch folder: `pytest --basetemp="$env:TEMP/helab-pytest-fresh"`.

## User manual

Read the [published manual](https://tonyxtyan.github.io/HeLabCore/) for released versions.
For changes on this branch, see [`docs/`](docs/index.md). It uses [MkDocs](https://www.mkdocs.org/) and the
Material theme. Its tools are separate from the app's:

```bash
uv pip install -r requirements-docs.lock     # mkdocs-material, mkdocstrings, mike, ruff
mkdocs serve                                  # preview at http://127.0.0.1:8000
mkdocs build --strict                         # as CI builds it: any warning fails
```

## Versioning and releases

The Docs site workflow publishes the tagged manual to `gh-pages`. In **Settings › Pages**,
select **Deploy from a branch**, `gh-pages`, `/ (root)`. After publishing, check the
[version list](https://tonyxtyan.github.io/HeLabCore/versions.json) and open the version's
installation guide. A README at the site root with missing version URLs usually means Pages
is serving the source branch.

The version lives only in `helab/_version.py` (PEP 440, no leading `v`, for example `0.0.9a1`).
Development happens on branches with a pull request into `main`; a squash merge to `main` makes CI build every
platform and create a **draft** GitHub release, published by hand after checking. Alpha, beta and
RC versions are marked as pre-releases. Build with `pyinstaller HeLab.spec` so the commit and date
are embedded. [roadmaps/app-versioning.md](roadmaps/app-versioning.md) has the details.

## Repository layout

| Path | What it holds |
| --- | --- |
| `helab/` | The app: models, views, the converter (`convert/`), caching (`io_ops/`), analysis scripts (`scripts/`) |
| `native/` | Optional compiled converter backends |
| `tests/` | The test suite; `tests/data/` holds small synthetic fixtures |
| `docs/` | The user manual |
| `roadmaps/` | Design notes and plans kept while HeLab was developed |
| `.ai/architecture/` | How each part of the code works, written for people and coding agents |

## Similar tools

[argos](https://pypi.org/project/argos/) (wants the data in one file, such as HDF5) and
[HAL](https://github.com/adareau/HAL) (expects a particular data layout).

## Author

Written by Tony Yan. More projects and contact details are at
[tonyxtyan.github.io](https://tonyxtyan.github.io).

## Licence

MIT, see [LICENSE](LICENSE).

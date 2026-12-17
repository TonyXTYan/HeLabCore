# HeLab

**H**elium **E**xperiment **L**ab **A**nalysis **B**oard: a desktop app for looking at
delay-line-detector (DLD) data from a cold-atom experiment while it comes in.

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

It runs on macOS, Windows and Linux. The [user manual](docs/index.md) covers everything below
in more detail.

HeLab's defaults (detector constants, conversion profiles, the analyses in `helab/scripts/`) are
those of the helium BEC group it was written for. They are a working example: another DLD setup
needs its own profile, and the manual's [settings reference](docs/reference/settings.md) and
[converter guide](docs/how-to/convert-txy.md) say where those live.

## Install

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

    `--seed` puts `pip` inside the venv, so a bare `pip install` can't fall through to another
    Python on your `PATH`.

3. Activate the environment and install HeLab:

    ```bash
    source venv/bin/activate       # macOS / Linux
    venv\Scripts\activate          # Windows (cmd or PowerShell)
    uv pip install -r requirements.lock -e .
    python native/build.py         # optional: the converter's compiled backend (needs a C compiler)
    ```

    `requirements.lock` pins every package to the versions CI tests on macOS, Windows and Linux;
    `requirements.txt` lists only the direct dependencies, unpinned.

4. Run it:

    ```bash
    helab                                                # or: python -m helab
    helab convert --watch FOLDER [--once] [--output temp|cache|beside]   # headless TXY converter
    helab --version                                      # version and build details, no window
    ```

    Next time, activate `venv` and run `helab`, or run `venv/bin/helab` (`venv\Scripts\helab` on
    Windows) without activating.

Notes:

- Without uv: with Python 3.11, 3.12, 3.13 or 3.14 already installed, `python3.13 -m venv venv` (or that
  version's `python3.x`) then
  `pip install -r requirements.lock -e .` works too.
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
pytest -n 8 --reruns 5 --reruns-delay 1 --verbose   # in parallel, as CI runs them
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

The manual is in [`docs/`](docs/index.md), built with [MkDocs](https://www.mkdocs.org/) and the
Material theme. Its tools are separate from the app's:

```bash
uv pip install -r requirements-docs.lock     # mkdocs-material, mkdocstrings, mike, ruff
mkdocs serve                                  # preview at http://127.0.0.1:8000
mkdocs build --strict                         # as CI builds it: any warning fails
```

## Versioning and releases

The version lives only in `helab/_version.py` (PEP 440, no leading `v`, for example `0.0.9a1`).
Development happens on `dev/v<version>` branches; a squash merge to `main` makes CI build every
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

## Related projects

- [PiLabCam](https://github.com/TonyXTYan/PiLabCam): forwards and analyses a Raspberry Pi camera.
- [WavemeterLaserLock](https://github.com/TonyXTYan/WavemeterLaserLock): locks a laser to a
  wavemeter reading through a function generator.
- [SRS-RGA-Visualiser](https://github.com/TonyXTYan/SRS-RGA-Visualiser): plots scans from a
  Stanford Research Systems residual gas analyser.

Similar tools: [argos](https://pypi.org/project/argos/) (wants the data in one file, such as
HDF5) and [HAL](https://github.com/adareau/HAL) (expects a particular data layout).

## Licence

MIT, see [LICENSE](LICENSE).

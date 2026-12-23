# tests/conftest.py
import os
import sys
import tempfile
import threading
import json
import re
import traceback
import uuid
import zlib
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Callable, Generator, Iterator

# Run Qt headless (offscreen) by default so tests don't pop up windows.
# Set HELAB_SHOW_GUI=1 to force a real, visible display (e.g. when a test
# genuinely needs to be watched/debugged interactively).
if not os.environ.get("HELAB_SHOW_GUI") and "QT_QPA_PLATFORM" not in os.environ:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

# helab.utils.constants normally resolves DIR_TEMPS/DIR_CACHES from a
# QSettings value that's shared (and persisted) across every process on the
# machine, including other pytest-xdist workers running concurrently. That
# makes every process's disk cache the *same* on-disk store, so one worker's
# test clearing a cache races another worker's test reading/writing it. Give this process
# its own private cache/temp dirs before helab.utils.constants (imported
# transitively below) ever computes DIR_TEMPS/DIR_CACHES.
#
# This must be an unconditional assignment, not setdefault(): the xdist
# *controller* process also imports this conftest (to collect tests) before
# it spawns worker subprocesses, and those workers inherit its environment.
# setdefault() would let the controller's one HELAB_DIR_*_OVERRIDE value leak
# into every worker unchanged, defeating the whole point of per-worker
# isolation. Each worker re-executes this module at its own startup, so an
# unconditional assignment here always lets it stomp the inherited value with
# a directory unique to itself.
#
# helab.utils.constants reads these overrides once, when it is first imported. A run that
# imported helab before this file (a script calling pytest.main() after its own helab imports)
# would already have the real cache folder and settings, and tests would write there.
if "helab.utils.constants" in sys.modules:
    raise RuntimeError("helab was imported before tests/conftest.py, so tests would use the real cache "
                       "folder: import helab only after pytest has loaded conftest (e.g. patch it from a "
                       "fixture or the test itself).")
_worker_id = os.environ.get("PYTEST_XDIST_WORKER", "main")
os.environ["HELAB_DIR_TEMPS_OVERRIDE"] = tempfile.mkdtemp(prefix=f"helab_test_temps_{_worker_id}_")
os.environ["HELAB_DIR_CACHES_OVERRIDE"] = tempfile.mkdtemp(prefix=f"helab_test_caches_{_worker_id}_")
os.environ["HELAB_APP_DIR_OVERRIDE"] = tempfile.mkdtemp(prefix=f"helab_test_app_{_worker_id}_")
# No console file (``helab.utils.console_tee``, LR-15): test runs print as they did, apps they start too.
os.environ["HELAB_NO_CONSOLE_FILE"] = "1"
os.environ["HELAB_TEST_VOLUME_ID"] = "test-volume"
os.environ["HELAB_TEST_LOCAL_MOUNT"] = Path(tempfile.gettempdir()).anchor


def mount_holding(path: str, mountpoints: list[str] | None = None) -> str:
    """The mount holding ``path`` (its longest mountpoint; ``psutil``'s list unless given), as HeLab's
    ``Mount.path`` names it; on Windows the drive, as ``HELAB_TEST_LOCAL_MOUNT`` above makes it."""
    real = os.path.realpath(os.path.abspath(path))
    if sys.platform == "win32":
        return Path(real).anchor
    if mountpoints is None:
        import psutil
        mountpoints = [part.mountpoint for part in psutil.disk_partitions(all=True)]
    paths = [point for point in mountpoints if real == point or real.startswith(point.rstrip(os.sep) + os.sep)]
    return max(paths, key=len) if paths else ""


def name_fixed_mount(path: str, mountpoints: list[str] | None = None) -> None:
    """Add the mount holding ``path`` to ``HELAB_TEST_FIXED_MOUNT`` (``os.pathsep``-separated): the tests'
    folders there are trusted at once, as the system volume is (``data_roots.fixed_mount``), wherever it
    is asked, whether the runner's /tmp is on / or a mount of its own (CI 41587336570 and 41570883747 on
    ubuntu-26.04 20261018.50.1, where the result-cache, lifecycle and offline tests' folders waited for a
    volume check that never ran). Named here at import for the temp folder, and in ``pytest_configure`` for
    ``--basetemp`` (most tests' folders are ``tmp_path``, below it), before any helper starts; helpers
    inherit it. On Windows ``fixed_mount`` trusts only %SystemDrive%, so a TEMP on another drive is named
    too; a basetemp on a drive other than TEMP's is named but changes nothing, since
    ``HELAB_TEST_LOCAL_MOUNT`` gives the tests' mount list only the temp folder's drive."""
    mount = mount_holding(path, mountpoints)
    named = [item for item in os.environ.get("HELAB_TEST_FIXED_MOUNT", "").split(os.pathsep) if item]
    if mount and mount not in named:
        os.environ["HELAB_TEST_FIXED_MOUNT"] = os.pathsep.join([*named, mount])


name_fixed_mount(tempfile.gettempdir())
# Tests never touch real data (a mounted share, a developer's data folder): helpers, and
# helab.io_ops' functions called here, refuse such source paths before touching them and note
# them in this folder, which fails the test (``no_real_data``). New tabs start in an empty folder
# of their own, never a lab data folder (constants.DEV_POTENTIAL_DATA_PATHS) or the bundled examples.
os.environ["HELAB_TEST_SOURCE_GUARD"] = tempfile.mkdtemp(prefix=f"helab_test_refused_{_worker_id}_")
START_FOLDER = tempfile.mkdtemp(prefix=f"helab_test_start_{_worker_id}_")
# The real os.listdir, kept for no_real_data's teardown: it runs before the test's monkeypatch is undone, so a
# test that patched os.stat or os.scandir to fail would fail it. Path.glob there used both on Python 3.12 and
# os.scandir on 3.14 (3.13's used neither), which failed four tests at teardown on those versions only.
_REAL_LISTDIR = os.listdir
# Tests write TXY files and load them at once; helpers would otherwise treat
# them as still being written. Settling has its own tests.
os.environ["HELAB_SETTLE_SECONDS"] = "0"
# Sizes on disk show in SI on macOS and Linux, in KiB… on Windows (Q26.1): every OS runs the tests
# with macOS's units, so labels compare the same everywhere; tests of Windows' units pass
# ``platform`` or patch ``number_format.PLATFORM`` (test_number_format.py).
os.environ["HELAB_UNITS_PLATFORM_OVERRIDE"] = "darwin"


import pytest  # noqa: E402  (after the environment above is set)

if TYPE_CHECKING:
    from helab.utils.io_service import IOService


def pytest_configure(config: pytest.Config) -> None:
    _CONFIG[:] = [config]
    if config.option.basetemp:  # (On an xdist worker, its own folder below the run's.)
        name_fixed_mount(str(config.option.basetemp))
    config.addinivalue_line("markers", "no_auto_data_root: test the RAM-only or explicit marker path")
    config.addinivalue_line("markers", "store_v3: a test about store-v3 itself, run with the store_v4 switch off "
                                       "(v0.0.8 ships store-v4, the suite's default)")
    group_option(config.getoption("test_group"))  # (a bad --test-group stops the run before collecting)
    # The folders HeLab resolved must be this process's private ones, never the real app's.
    from helab.utils import constants
    expected = (os.environ["HELAB_DIR_CACHES_OVERRIDE"], os.environ["HELAB_DIR_TEMPS_OVERRIDE"],
                os.environ["HELAB_APP_DIR_OVERRIDE"])
    if (constants.cache_dir(), constants.DIR_TEMPS, constants.app_folder()) != expected:
        raise pytest.UsageError(f"Tests would use HeLab's real folders ({constants.cache_dir()}, "
                                f"{constants.DIR_TEMPS}, {constants.app_folder()}), not {expected}")
    if REQUIRED_BACKENDS:
        problems = required_backend_problems(REQUIRED_BACKENDS)
        if problems:
            raise pytest.UsageError("HELAB_REQUIRE_BACKENDS names converter backends that can't run here:\n  "
                                    + "\n  ".join(problems))
        # A skip turned into a failure (below) isn't flaky: pytest-rerunfailures' --rerun-except
        # makes it final instead of running it again (its wrapper sees the failure: ours is inner).
        if hasattr(config.option, "rerun_except"):
            names = "|".join(re.escape(name) for name in REQUIRED_BACKENDS)
            config.option.rerun_except = [*(config.option.rerun_except or []), rf"(?i)^Skipped: .*\b({names})\b"]


# The converter backends this run must have (CI, after native/build.py: e.g.
# HELAB_REQUIRE_BACKENDS=cython,rust,numba). Each must load, or the run stops before collecting,
# and a test that skips naming one of them fails instead: a broken build can't pass as skips.
REQUIRED_BACKENDS = tuple(name.strip() for name in os.environ.get("HELAB_REQUIRE_BACKENDS", "").split(",")
                          if name.strip())


def required_backend_problems(names: tuple[str, ...]) -> list[str]:
    """Why each of these backends can't run here (none: all can)."""
    from helab.convert.reconstruct import _MODULES, get_backend
    problems = []
    for name in names:
        if name not in _MODULES:
            problems.append(f"{name}: no such backend (the backends: {', '.join(_MODULES)})")
        elif (why := get_backend(name).unavailable(None)) is not None:
            problems.append(f"{name}: {why}")
    return problems


def required_backend_named(reason: str, names: tuple[str, ...]) -> str | None:
    """The first of these backends a skip's reason names, as a word (the backend tests' skips say
    which backend is missing)."""
    for name in names:
        if re.search(rf"\b{re.escape(name)}\b", reason, re.IGNORECASE):
            return name
    return None


@pytest.hookimpl(wrapper=True, trylast=True)  # inside pytest-rerunfailures' wrapper
def pytest_runtest_makereport(item: pytest.Item,
                               call: pytest.CallInfo[None]) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if REQUIRED_BACKENDS and report.skipped and not hasattr(report, "wasxfail") and isinstance(report.longrepr, tuple):
        reason = str(report.longrepr[2])
        name = required_backend_named(reason, REQUIRED_BACKENDS)
        if name is not None:
            report.outcome = "failed"
            report.longrepr = f"{item.nodeid} skipped, but HELAB_REQUIRE_BACKENDS requires {name}: {reason}"
    return report


_reruns: list[tuple[str, str]] = []  # (test, why it reran), in this process (the controller under xdist)
_CONFIG: list[pytest.Config] = []  # (This run's, for its terminal: set in pytest_configure.)


def failure_reason(report: pytest.TestReport) -> str:
    """Why a test failed, in a few lines: its ``E`` lines and where it failed."""
    text = report.longreprtext.splitlines()
    lines = [line for line in text if line.startswith("E ")][:6]
    lines += [line for line in text if re.match(r"\S+\.py:\d+: \w", line)][-1:]  # Where it failed.
    return "\n".join(lines) or report.longreprtext[-600:]


def live_reason(report: pytest.TestReport) -> str | None:
    """The line written as a test fails or reruns (None for any other report): a CI job cancelled at its time
    limit never reaches the summary, so its tracebacks and rerun reasons were lost (Ubuntu CI 41468043383,
    attempt 1: 43 RERUN lines, not one reason)."""
    outcome = str(report.outcome)  # ("rerun" is pytest-rerunfailures'.)
    if outcome not in ("rerun", "failed"):
        return None
    # (xdist's report for a worker that died, killed at --timeout or crashed, has the phase "???".)
    phase = report.when if report.when in ("setup", "call", "teardown") else "worker crashed or was killed"
    return f"{outcome.upper()} REASON {report.nodeid} ({phase}):\n{failure_reason(report)}"


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.outcome == "rerun":  # type: ignore[comparison-overlap]  # (pytest-rerunfailures' outcome)
        _reruns.append((report.nodeid, failure_reason(report)))
    line = live_reason(report)
    config = _CONFIG[0] if _CONFIG else None
    if line is not None and config is not None and not hasattr(config, "workerinput"):  # (The controller's terminal.)
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            terminal.ensure_newline()  # (Not after -q's progress characters.)
            terminal.write_line(line)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Why each rerun test failed: ``-rR`` names them only, so a flaky test's cause on CI was lost."""
    if _reruns:
        terminalreporter.section("rerun reasons")
        for test, why in _reruns:
            terminalreporter.write_line(f"{test}\n{why}")


# The slowest tests: test_typing.py runs mypy and pyright, 10 s to 1 min each by machine. Collected
# last, they ran one after another on the xdist worker that got them, minutes after the others had
# finished (CI's Windows test job reached its 30-min limit in that tail). They run first instead,
# each on its own worker where there are enough, beside the rest of the suite.
SLOW_FIRST_MODULES = frozenset({"test_typing.py"})


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--test-group", metavar="N/M", default=None,
                     help="run only group N of M (each test is in exactly one; CI runs three per OS)")


# CI runs the suite in three groups per OS (two for the compatibility jobs), each a job of its own
# (Q16.2), so no job nears its time limit. A test's group is a hash of its node ID: the same on every OS, xdist worker and run,
# with nothing to record or keep up to date, and each module's tests split about evenly, so the
# groups' times stay close as the suite grows. The slow-first tests are dealt out in turn instead,
# so each group gets its share of them (and still runs them first, below).
ALL_TESTS = pytest.StashKey[list[str]]()  # every test collected, before the group's selection


def group_option(text: str | None) -> tuple[int, int] | None:
    """``--test-group N/M`` as ``(N, M)``, or None without it."""
    if text is None:
        return None
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if match is None or not 1 <= int(match.group(1)) <= int(match.group(2)):
        raise pytest.UsageError(f"--test-group takes N/M with 1 <= N <= M (e.g. 1/2), not {text!r}")
    return int(match.group(1)), int(match.group(2))


def group_numbers(nodeids: list[str], groups: int) -> list[int]:
    """Each test's group, 1 to ``groups``."""
    numbers = []
    dealt = 0
    for nodeid in nodeids:
        if nodeid.split("::")[0].rsplit("/", 1)[-1] in SLOW_FIRST_MODULES:
            numbers.append(dealt % groups + 1)
            dealt += 1
        else:
            numbers.append(zlib.crc32(nodeid.encode("utf-8")) % groups + 1)
    return numbers


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    config.stash[ALL_TESTS] = [item.nodeid for item in items]
    group = group_option(config.getoption("test_group"))
    if group is not None:
        number, groups = group
        numbers = group_numbers(config.stash[ALL_TESTS], groups)
        others = [item for item, of in zip(items, numbers) if of != number]
        items[:] = [item for item, of in zip(items, numbers) if of == number]
        if others:
            config.hook.pytest_deselected(items=others)
    slow = [item for item in items if item.path.name in SLOW_FIRST_MODULES]
    if not slow:
        return
    # A worker collects; it reads the command line's --dist, "no" with -n alone (which the
    # controller runs as "load").
    workers = int(getattr(config, "workerinput", {}).get("workercount", 1))
    spread = config.getoption("dist", "no") in ("no", "load")
    positions = slow_first_positions(len(items), len(slow), workers if spread else 1,
                                     config.getoption("maxschedchunk", None))
    rest = iter(item for item in items if item.path.name not in SLOW_FIRST_MODULES)
    at = dict(zip(positions, slow))
    items[:] = [at[i] if i in at else next(rest) for i in range(len(items))]


def slow_first_positions(total: int, count: int, workers: int, max_chunk: int | None) -> list[int]:
    """Where ``count`` slow tests go among ``total`` so that xdist's ``load`` scheduling starts them
    on different workers at once. It sends each worker a batch of consecutive tests first (a quarter
    of its share, at least 2, at most ``--maxschedchunk``; one each, in turn, under 2 per worker:
    ``LoadScheduling.schedule``), so slow test ``j`` goes at the start of worker ``j % workers``'s
    batch. Simply first when that layout doesn't fit (one worker, more slow tests than batch room)."""
    if workers <= 1 or total < 2 * workers:
        return list(range(count))
    batch = max(min(total // workers // 4, max_chunk or total), 2)
    if count > workers * batch:
        return list(range(count))
    return [(j % workers) * batch + j // workers for j in range(count)]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    try:
        result = yield
    except BaseException:  # A fixture's or pytest-qt's teardown failed: clean up, keep its failure.
        delete_left_widgets(item.nodeid, fail=False)
        raise
    delete_left_widgets(item.nodeid)
    return result


def delete_left_widgets(test: str, *, fail: bool = True) -> None:
    """Widgets a test leaves go with it. pytest-qt and fixtures only ``deleteLater()`` them, so a
    later test's event loop, or the interpreter's exit, deleted them; a QWebEngineView outliving
    its test that way crashed Qt (segfaults in ``test_live_plots.py`` on CI). Deferred deletes are
    sent at each test's teardown, and a web view still alive after that fails the test: nothing
    would delete it (``fail=False``: deleted only, when the teardown already failed)."""
    if "PyQt6.QtWebEngineWidgets" not in sys.modules:
        return
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication
    if QApplication.instance() is None:
        return
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    alive = [view for view in QApplication.allWidgets() if isinstance(view, QWebEngineView)]
    if alive:
        for view in alive:  # (So the next test doesn't fail for this one too.)
            view.close()
            view.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        if fail:
            pytest.fail(f"{test} left {len(alive)} web view(s) alive: close or delete its plots",
                        pytrace=False)


def this_tests(fake: Callable[..., Any], real: Callable[..., Any]) -> Callable[..., Any]:
    """``fake`` for this test's own threads, ``real`` for the others (A46.1). A test that patches ``os.stat``,
    ``os.scandir`` or ``subprocess.Popen`` patches them for the whole process: threads earlier tests left in the
    worker (a helper's reader, a log tidy, a helper still starting) call them meanwhile, and a fake that
    counted, refused or answered those was Windows CI's flakes (``3bafef1``, ``eccb23c``). Its own are the test's
    thread and every thread started after this call (an IOService's helpers); threads alive before it get
    ``real``. Call it when patching: ``monkeypatch.setattr(os, "stat", this_tests(stat, os.stat))``."""
    ours = threading.current_thread()
    earlier = {thread for thread in threading.enumerate() if thread is not ours}

    def call(*args: Any, **kwargs: Any) -> Any:
        return (real if threading.current_thread() in earlier else fake)(*args, **kwargs)
    return call


_QT_APP: list[Any] = []


def qt_application() -> Any:
    """The worker's QApplication, made as pytest-qt's ``qapp`` makes it (with a program name) if no test has
    made it yet, and kept for the session. For unittest-style tests, which can't take ``qapp``; a pytest test
    takes ``qapp``. Never ``QApplication([])``: QtWebEngine needs the program name, and with an empty argument
    list it ends the process at the worker's first web view ("Argument list is empty, the program name is not
    passed to QCoreApplication", a qFatal in ``WebContentsAdapter``): a Plotly test aborted its xdist worker
    whenever such a test had been the worker's first Qt test (known-issues 139, 162)."""
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-qt-qapp"])
        _QT_APP.append(app)
    return app


def store_free(*services: "IOService") -> bool:
    """Whether no helper of these IOServices, nor of the app-wide one, has the disk cache open (every
    exit confirmed): only then may a test delete the store, which Windows refuses while a helper has
    it open (WinError 32). A plot's Presets row reads presets through the app-wide FolderCache,
    whatever cache the test gave the plot, and its timers keep starting helpers in later tests, on
    the store of the test running then."""
    from helab.utils import io_service
    app = io_service._service
    return not any(service.cache_busy() for service in (*services, app) if service is not None)


_ICONS_READY: list[bool] = []


@pytest.fixture(autouse=True)
def toolbar_icons(request: pytest.FixtureRequest) -> None:
    """A Qt test's windows have the app's icons, as ``main.py`` sets them up before its window (A43.1): without
    them the toolbars' buttons show their text, so a window's widths depended on whether an earlier test in the
    worker had set them up (``test_main_split`` on Windows CI). Once per worker (class attributes that stay),
    and only for tests using pytest-qt: it takes ``qapp`` first, since an icon made before the QApplication
    aborts the process (``1f86ca2``), and a test without Qt gets no QApplication from here."""
    if _ICONS_READY or not {"qtbot", "qapp"} & set(request.fixturenames):
        return
    request.getfixturevalue("qapp")
    from helab.resources.icons import IconsInitUtil
    IconsInitUtil.initialise_icons()
    _ICONS_READY.append(True)


@pytest.fixture(autouse=True)
def private_settings(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test's app settings are an ini file of its own (``settings_store.app_settings``), never
    the machine's native store. In a folder apart from ``tmp_path``, which tests list."""
    folder = tmp_path_factory.mktemp("settings")
    monkeypatch.setenv("HELAB_TEST_SETTINGS_FILE", str(folder / "helab-settings.ini"))


@pytest.fixture(autouse=True)
def store_layout(request: pytest.FixtureRequest, private_settings: None) -> Iterator[None]:
    """A ``store_v3`` test runs with the ``store_v4`` row off in its own settings (read again by the next
    ``store_root``); every other test runs on the shipped default, store-v4. The layout is read again after."""
    if request.node.get_closest_marker("store_v3") is None:
        yield
        return
    from helab.utils import cache_store
    from helab.utils.settings_store import app_settings
    settings = app_settings()
    settings.setValue("store_v4", False)
    settings.sync()
    cache_store._reset_live_layout()
    yield
    cache_store._reset_live_layout()


@pytest.fixture(autouse=True)
def no_real_data(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """New tabs start in an empty temp folder; a test whose helpers were refused a source path
    that could be real data (``io_ops.infra._guard``) fails, naming it. A refusal noted after its
    test ended (a helper still running) fails the next test of this worker."""
    monkeypatch.setattr("helab.views.FolderTabWidget.DEFAULT_DATA_PATH", START_FOLDER)
    monkeypatch.setattr("helab.views.FolderTabWidget.DEV_POTENTIAL_DATA_PATHS", [])
    yield
    notes = Path(os.environ["HELAB_TEST_SOURCE_GUARD"])
    refused: list[str] = []
    for name in sorted(_REAL_LISTDIR(notes)):
        if name.endswith(".txt"):
            note = notes / name
            refused += note.read_text(encoding="utf-8").splitlines()
            note.unlink()
    if refused:
        pytest.fail(f"Tests never touch real data, but this test's I/O asked for: {sorted(set(refused))}",
                    pytrace=False)


@pytest.fixture(autouse=True)
def private_store(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Each test's disk cache is a store of its own (``constants.cache_dir()``, which helpers are
    sent). A worker's tests shared one, so what a test left there (a pending save, a budget, roots)
    changed a later test's results. In a folder apart from ``tmp_path``, which tests list."""
    from helab.utils import constants
    folder = str(tmp_path_factory.mktemp("caches"))
    before = (constants.cache_dir(), constants.cache_dir_refused(), constants.cache_dir_enabled())
    monkeypatch.setenv("HELAB_DIR_CACHES_OVERRIDE", folder)
    monkeypatch.setattr(constants, "_dir_caches_override", folder)
    constants.set_cache_dir(folder)
    yield folder
    constants.set_cache_dir(*before)


@pytest.fixture(autouse=True)
def temporary_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                        request: pytest.FixtureRequest, private_store: str) -> Iterator[None]:
    """Give existing cache tests a marker and stable fake volume ID in test dirs.

    Individual root tests opt out and construct their own marker state. The
    wrapper seeds each test store through its roots table before the production
    helper resolver opens it; no production fallback is introduced. The store
    is the test's own (``private_store``), so a later test's ``roots_verify``
    checks only its own roots.
    """
    from helab.io_ops import infra, stores
    from helab.utils import cache_paths, data_roots
    from helab.utils.cache_store import CacheStore, store_root

    monkeypatch.setattr(data_roots, "_volume_id", lambda _: "test-volume")
    monkeypatch.setattr(infra, "_volume_id_cache", {})
    # (On Windows, HELAB_TEST_LOCAL_MOUNT above stands in for the drive list.)
    if request.node.get_closest_marker("no_auto_data_root"):
        yield
        return
    identifiers: dict[str, str] = {}

    def ensure_marker(folder: str) -> str:
        target = Path(folder)
        if not target.is_relative_to(tmp_path):
            return ""
        file = target / data_roots.MARKER_NAME
        if file.exists():
            return data_roots.read_marker(folder).uuid
        identifier = identifiers.setdefault(folder, str(uuid.uuid4()))
        file.write_text(json.dumps({"helab": "root", "version": 1, "uuid": identifier,
                                    "label": target.name, "created_at": "2026-10-18T00:00:00Z"}),
                        encoding="utf-8")
        return identifier

    main_store = store_root(private_store)

    def seed(store_dir: str, source: str) -> None:
        mounts = cache_paths.current_mounts()
        matches = [mount for mount in mounts if cache_paths._inside(
            cache_paths._normal(source), cache_paths._normal(mount.path))]
        mount = max(matches, key=lambda item: len(item.path)) if matches else None
        folder = (mount.path if mount is not None and
                  (mount.remote or cache_paths._smb_source(mount.source, mount.fstype) is not None) and
                  Path(mount.path).is_relative_to(tmp_path) else str(tmp_path))
        identifier = ensure_marker(folder)
        if not identifier:
            return
        paths = cache_paths.CachePaths(mounts)
        volumes = data_roots.current_local_volumes(mounts, paths=[folder])
        resolver = data_roots.DataRoots(paths, [], local_location=volumes.location)
        try:
            location = resolver.location(folder)
        except data_roots.NoDataRoot:
            return
        with CacheStore(store_dir, root_mode=True) as store:
            if store.read_only:
                return
            if store.root_at(location) is None:
                store.record_root(location, identifier,
                                  "smb" if location.startswith("smb://") else "vol",
                                  Path(folder).name, decision="confirmed")
            for volume_mount, volume_id in volumes.volumes:
                store.record_volume(volume_mount.path, volume_mount.source, volume_id)

    ensure_marker(str(tmp_path))
    seed(main_store, str(tmp_path))
    original = stores._cache_store

    def open_seeded(root: str, source_paths: list[str] | None = None, *,
                    local_lane: bool = False, allow_unrooted: bool = False,
                    verified_volumes: list[list[str]] | None = None, offline: bool = False,
                    reading: bool = False) -> CacheStore:
        for source in source_paths or () if not reading else ():  # (A headless run's store is only read.)
            seed(root, source)
        return original(root, source_paths, local_lane=local_lane, allow_unrooted=allow_unrooted,
                        verified_volumes=verified_volumes, offline=offline, reading=reading)

    monkeypatch.setattr(stores, "_cache_store", open_seeded)
    yield


@pytest.fixture(autouse=True)
def default_constants() -> None:
    """Plots that use constants start from the table's defaults: the app-wide FolderCache keeps
    lab and folder values for the worker's whole run, and a test building a real
    ``HelabMainWindow`` fills the lab's from its settings' saved Lab parameters. Only an existing
    app-wide cache is reset (none is created here)."""
    from helab.utils import io_service
    service = io_service._service
    cache = service.folder_cache if service is not None else None
    if cache is not None:
        cache.lab_constants = {}
        cache.folder_constant_records.clear()
        cache.constants_unsaved.clear()


def fresh_disk_pause() -> None:
    """Forget the app-wide FolderCache's disk usage and its 80% pause (``update_auto_load_pause``),
    quietly: nothing of the next test is connected yet. Only an existing cache (none is created)."""
    from helab.utils import io_service
    service = io_service._service
    cache = service.folder_cache if service is not None else None
    if cache is not None:
        cache.disk_usage, cache._usage_seq = None, None
        cache.auto_load_paused, cache._full_warned, cache._full_ignored_until = False, False, None


@pytest.fixture(autouse=True)
def no_carried_disk_pause() -> None:
    """Each test starts with the app-wide FolderCache unpaused and its disk usage unknown. The result
    cache tests that lower the disk budget (monkeypatched, put back at their teardown) left that cache
    paused, its usage measured against the small budget; a later test's main window re-decided the pause
    on the real budget and showed "Disk cache below 80% — automatic loading resumed" in front of its
    status bar (``test_text_length`` on Windows CI 42001112700), and automatic loads were paused in the
    tests between. Each test's store is its own (``private_store``), so that usage was another store's."""
    fresh_disk_pause()


@pytest.fixture(autouse=True)
def no_quitting_cache() -> Iterator[None]:
    """A main window closed while saves were pending waits in its quit window, with the app-wide
    FolderCache ``quitting``; deleted with its test, it never quits, and the worker's next test got
    that cache, which refuses presets, flags and constants (a presets test then hung on the warning
    it showed). It is shut down at teardown, so the next test gets a new one."""
    yield
    from helab.utils import io_service
    service = io_service._service
    cache = service.folder_cache if service is not None else None
    if service is not None and cache is not None and cache.quitting:
        service.shutdown()  # (Once closed, nothing.)


@pytest.fixture(autouse=True)
def where_qt_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exception Qt reports from C, before any Python frame (a callable that is None when Qt
    calls it), has no traceback, so pytest-qt's "Exceptions caught in Qt event loop" names no line
    (``test_live_plots.py``'s scatter test on Ubuntu CI: "TypeError: 'NoneType' object is not
    callable" at teardown). It gets a note: the test's or HeLab's code that was running Qt's event loop.
    (Wraps pytest-qt's hook, which it installs before the test's fixtures.)"""
    hook = sys.excepthook

    def noted(kind: type[BaseException], value: BaseException, tback: TracebackType | None) -> None:
        if tback is None:
            ours = [frame for frame in traceback.extract_stack()[:-1] if "site-packages" not in frame.filename]
            stack = "".join(traceback.format_list(ours[-4:]))  # (Short: the rerun reason keeps 600 characters.)
            value.add_note(f"(No traceback: raised by Qt outside Python code, while this ran its event loop:)\n{stack}")
        hook(kind, value, tback)

    monkeypatch.setattr(sys, "excepthook", noted)


@pytest.fixture(autouse=True)
def no_selection_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests select folders back to back and expect their loads at once; the wait for the
    selection to settle (Finish, Cancel) has its own tests, which set ``SETTLE_MAX`` again."""
    from helab.views.FolderExplorer import FolderExplorer
    monkeypatch.setattr(FolderExplorer, "SETTLE_MAX", 0.0)


@pytest.fixture(autouse=True)
def no_modal_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """An arrangement preset's warning (``helab.views.plots.presets.warning_box``) is a modal no test closes:
    a worker hung on one until killed (CI 41484277419). Here it fails the test with its text instead. A test
    that expects a warning sets the presets' ``warn`` (as ``test_presets_plots.py`` does), or patches
    ``warning_box`` itself."""
    from helab.views.plots import presets

    def fail(parent: Any, title: str, text: str) -> None:
        raise AssertionError(f"a modal warning would wait here: {title}: {text}")

    monkeypatch.setattr(presets, "warning_box", fail)


# A dialog's, box's or menu's own nested loop (GT-1): names by class, the static helpers as static.
MODAL_CALLS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("QDialog", ("exec",), ()),
    ("QMessageBox", ("exec",), ("about", "aboutQt", "critical", "information", "question", "warning")),
    ("QMenu", ("exec",), ()),
    ("QInputDialog", ("exec",), ("getDouble", "getInt", "getItem", "getMultiLineText", "getText")),
    ("QFileDialog", ("exec",), ("getExistingDirectory", "getExistingDirectoryUrl", "getOpenFileName",
                                "getOpenFileNames", "getOpenFileUrl", "getOpenFileUrls", "getSaveFileName",
                                "getSaveFileUrl")),
    ("QColorDialog", ("exec",), ("getColor",)),
    ("QFontDialog", ("exec",), ("getFont",)),
)


@pytest.fixture(autouse=True)
def no_modal_in_delivery(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """No dialog, box or menu ``exec()`` while IOService or the analysis runner delivers results
    (``helab.utils.gui_delivery``, GT-1): its nested loop would stop every helper's events until answered.
    Such a call raises (so the test doesn't wait on it), and the test fails at teardown even if HeLab's code
    caught that (a test of the guard itself clears the list it yields). Code reached from a delivery opens its
    box through ``gui_delivery.outside``. A test that
    patches one of these names itself replaces this check for that name."""
    from PyQt6 import QtWidgets
    from helab.utils import gui_delivery
    made: list[str] = []

    def guarded(name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def run(*args: Any, **kwargs: Any) -> Any:
            source = gui_delivery.current()
            if source is not None:
                ours = [frame for frame in traceback.extract_stack()[:-1] if "site-packages" not in frame.filename]
                made.append(f"{name} while delivering {source!r} results, from:\n"
                            + "".join(traceback.format_list(ours[-6:])))
                raise AssertionError(f"{name} opened while delivering {source!r} results (GT-1)")
            return call(*args, **kwargs)
        return run

    for class_name, methods, statics in MODAL_CALLS:
        cls = getattr(QtWidgets, class_name)
        for name in methods:
            monkeypatch.setattr(cls, name, guarded(f"{class_name}.{name}", getattr(cls, name)))
        for name in statics:
            monkeypatch.setattr(cls, name, staticmethod(guarded(f"{class_name}.{name}", getattr(cls, name))))
    yield made
    assert not made, "A modal loop opened inside a result's delivery:\n" + "\n".join(made)


@pytest.fixture(autouse=True)
def no_file_manager(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    """No test opens a real file manager (``helab.utils.file_manager.launch``, GT-9): each launch is recorded
    here instead (the fixture's list) and said to have started."""
    from helab.utils import file_manager
    launched: list[tuple[str, list[str]]] = []

    def launch(program: str, arguments: list[str]) -> bool:
        launched.append((program, list(arguments)))
        return True
    monkeypatch.setattr(file_manager, "launch", launch)
    return launched


@pytest.fixture
def v0_0_8_read_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep's store-v3 read-through as in v0.0.8 (V~3). It ends when v0.0.9 starts, so from 0.0.9a1 this
    checkout's own version turns it off; the tests of the read-through use this fixture to run as v0.0.8
    would. A version named in the call is still honoured, and a test of v0.0.9's behaviour sets it off itself."""
    from helab.utils import cache_store
    real = cache_store.legacy_read_through
    monkeypatch.setattr(cache_store, "legacy_read_through", lambda version=None: real(version or "0.0.8"))

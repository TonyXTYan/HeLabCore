"""What people see of an update: the steps the updater writes (``updater.Progress``), the window and the terminal that
follow them, and HeLab's part (``helab`` typed in a terminal during an update). Also the lock files and the question
of a HeLab run as root. The updates themselves are ``test_updates_updater``'s (its ``Lab``) and its pip twin's."""
from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from PyQt6 import QtWebEngineWidgets  # noqa: F401  (before any QApplication: helab.main)

from helab.updates import updater
from helab.utils import cache_locks
from helab.utils.cache_locks import FileLock, other_instances
from test_update_exclusion import START, TOKEN, entry
from test_updates_updater import Lab, detach_at_tag, lab, why
from test_updates_updater_pip import PipLab

__all__ = ["entry", "lab"]  # (Fixtures, used by name.)

ROOT = Path(__file__).resolve().parent.parent
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX: file modes, exec and terminals")


@pytest.fixture
def pip_lab(tmp_path: Path) -> PipLab:
    if shutil.which("git") is None:
        pytest.skip("git isn't installed")
    return PipLab(tmp_path)


def recorded(app_dir: Path) -> dict[str, Any]:
    """The one run's progress, each step it began ended."""
    [path] = (app_dir / "updates").glob("progress-*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    assert all(step["began"] <= step["ended"] for step in data["steps"] if step["began"] is not None), data
    return data


def ids(data: dict[str, Any]) -> list[str]:
    """Its steps in order, ``!`` before one that failed."""
    return [("!" if step["failed"] else "") + step["id"] for step in data["steps"]]


def test_a_checkouts_update_records_its_steps(lab: Lab) -> None:
    detach_at_tag(lab)
    target = lab.publish("0.0.2", tag=True, lock="b")
    last = lab.run(tag="v0.0.2", target=target)
    assert last["outcome"] == "updated", why(last)
    data = recorded(lab.app_dir)
    assert ids(data) == ["closing", "getting", "switching", "building", "starting"]
    assert data["title"] == "Updating HeLab to 0.0.2" and data["steps"][1]["text"] == "Getting 0.0.2"
    assert data["outcome"] == "updated" and not data["stays"]
    assert updater.ending(data).startswith("HeLab was updated in ")


def test_steps_an_update_doesnt_need_go(lab: Lab) -> None:
    """No new requirements: the venv is kept, so nothing says it is being built."""
    detach_at_tag(lab)
    last = lab.run(tag="v0.0.2", target=lab.publish("0.0.2", tag=True))
    assert last["outcome"] == "updated", why(last)
    assert ids(recorded(lab.app_dir)) == ["closing", "getting", "switching", "starting"]


def test_a_pip_updates_steps_then_a_restores(pip_lab: PipLab) -> None:
    last = pip_lab.run(tag="v0.0.2", target=pip_lab.publish("0.0.2", tag=True))
    assert last["outcome"] == "updated", why(last)
    [path] = (pip_lab.app_dir / "updates").glob("progress-*.json")
    assert ids(recorded(pip_lab.app_dir)) == ["closing", "getting", "building", "switching", "starting"]
    path.unlink()
    last = pip_lab.run(action="restore")
    assert last["outcome"] == "restored", why(last)
    data = recorded(pip_lab.app_dir)
    assert ids(data) == ["closing", "getting", "switching", "starting"]
    assert data["title"] == "Going back to the previous version" and data["outcome"] == "restored"


def test_a_failed_update_says_it_is_putting_the_previous_version_back(pip_lab: PipLab) -> None:
    (pip_lab.base / "uv-fail").write_text("")
    last = pip_lab.run(tag="v0.0.2", target=pip_lab.publish("0.0.2", tag=True))
    assert last["outcome"] == "failed", why(last)
    data = recorded(pip_lab.app_dir)
    assert ids(data) == ["closing", "getting", "!building", "undoing"] and not data["stays"]
    assert updater.ending(data).startswith("The update didn't finish: Building the new venv failed")
    assert updater.ending(data).endswith("The previous version starts again.")


def test_a_new_version_that_doesnt_start_is_marked_and_undone(pip_lab: PipLab) -> None:
    (pip_lab.base / "behaviour").write_text("crash-new")
    last = pip_lab.run(tag="v0.0.2", target=pip_lab.publish("0.0.2", tag=True))
    assert last["outcome"] == "rolled back", why(last)
    data = recorded(pip_lab.app_dir)
    assert ids(data) == ["closing", "getting", "building", "switching", "!starting", "undoing"] and not data["stays"]


def test_a_new_version_left_in_place_doesnt_say_it_was_put_back(lab: Lab) -> None:
    """Its helper still runs after it exited, past the wait for it: nothing is undone, and no HeLab starts to say so."""
    target = lab.publish("0.0.2", files={"helab/io_helper.py": "import time\ntime.sleep(8)\n"})
    (lab.base / "behaviour").write_text("crash-new-with-helper")
    last = lab.run(mode="branch", branch="main", target=target, timeouts={"helab": 20, "others": 2, "started": 20})
    assert last["outcome"] == "failed" and "left in place" in last["reason"], why(last)
    data = recorded(lab.app_dir)
    assert data["title"] == f"Updating HeLab to {target[:7]}"
    assert ids(data) == ["closing", "getting", "switching", "!starting"] and data["stays"]
    assert "starts again" not in updater.ending(data)


def test_a_rollback_that_fails_too_stays_on_screen_with_what_to_do(tmp_path: Path) -> None:
    """The HeLab started after it may be the broken one, so it isn't left to that to say."""
    app = tmp_path / "app"
    log = updater.Log(app / "updates" / "update.log")
    log.progress = progress = updater.Progress(job(app))
    progress.step(updater.STARTING)
    progress.step(updater.UNDOING)
    reason = "The new version didn't start" + updater.not_undone(job(app))
    updater.record(job(app), "failed", reason, "", "", log, stays=True, undone=False)
    data = recorded(app)
    assert ids(data) == ["!starting", "!undoing"] and data["stays"]
    assert updater.ending(data) == f"The update didn't finish: {reason}" and "by hand" in reason


def test_a_helab_that_never_quits_leaves_the_reason_on_screen(lab: Lab) -> None:
    """No HeLab starts to say it, so the window has to (``stays``)."""
    detach_at_tag(lab)
    helab = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        last = lab.last(lab.start(helab=helab, tag="v0.0.2", target=lab.publish("0.0.2", tag=True),
                                  timeouts={"helab": 1, "others": 1}).communicate(timeout=120)[1])
    finally:
        helab.kill()
        helab.wait()
    assert last["outcome"] == "refused", why(last)
    data = recorded(lab.app_dir)
    assert ids(data)[0] == "!closing" and data["stays"]
    assert updater.ending(data) == "HeLab wasn't updated: HeLab didn't quit: nothing was changed."


def test_a_progress_that_cant_be_written_never_stops_an_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(path: Path, data: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(updater, "write_json", full)
    progress = updater.Progress(job(tmp_path))
    progress.step(updater.CLOSING)
    progress.finish("updated", "", False)
    assert not list(tmp_path.rglob("progress-*"))


def test_a_step_written_while_it_is_being_read_isnt_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows a file someone has open can't be replaced: losing the last write would read as a killed update."""
    real = os.replace
    refused: list[Any] = []

    def held(source: Any, target: Any) -> None:
        if len(refused) < 3:
            refused.append(target)
            raise PermissionError(13, "Access is denied")
        real(source, target)
    monkeypatch.setattr(os, "replace", held)
    progress = updater.Progress(job(tmp_path))
    progress.finish("updated", "", False)
    assert len(refused) == 3 and updater.read_progress(progress.path) == (progress.data, True)


def job(app_dir: Path, **changes: Any) -> updater.Job:
    values: dict[str, Any] = dict(
        token=TOKEN, action="update", checkout=app_dir, venv=app_dir / "venv", app_dir=app_dir, pid=1, mode="releases",
        repository="", branch="", tag="v0.0.2", target="a" * 40, stash=False, git=[], uv=[], python="", relaunch=[],
        install="pip")
    return updater.Job(**{**values, **changes})


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[updater.Progress, FileLock]]:
    """An update at its second step: its lock held, its copy of the updater and its progress in place."""
    monkeypatch.delenv(cache_locks.UPDATE_TOKEN_ENV, raising=False)
    app = tmp_path / "app"
    lock = FileLock(str(app / cache_locks.UPDATE_LOCK))
    assert lock.try_lock(TOKEN)
    (app / "updates").mkdir()
    shutil.copyfile(updater.__file__, app / "updates" / f"updater-{TOKEN}.py")
    progress = updater.Progress(job(app))
    progress.step(updater.CLOSING)
    progress.step(updater.GETTING)
    try:
        yield progress, lock
    finally:
        lock.unlock()


def test_an_update_that_was_killed_is_over(running: tuple[updater.Progress, FileLock]) -> None:
    progress, lock = running
    assert updater.read_progress(progress.path)[1] is False
    lock.unlock()  # (As the OS does when the updater dies.)
    data, over = updater.read_progress(progress.path)
    assert over and updater.ending(data).startswith("The update stopped before it finished.")


def test_following_without_a_terminal_prints_a_line_for_each_step(running: tuple[updater.Progress, FileLock]) -> None:
    progress, _ = running
    script = progress.path.with_name(f"updater-{TOKEN}.py")
    command = [sys.executable, "-I", str(script), str(progress.path), "--follow"]
    following = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    assert following.stdout is not None
    assert following.stdout.readline().startswith("Updating HeLab to 0.0.2.")
    assert following.stdout.readline().startswith("[1/5] Waiting for HeLab to close: ")
    progress.step(updater.BUILDING)
    assert following.stdout.readline().startswith("[2/5] Getting 0.0.2: ")
    progress.step(updater.UNDOING)
    progress.finish("failed", "no space", False)
    rest = following.communicate(timeout=30)[0].splitlines()
    assert [line.rsplit(":", 1)[0] for line in rest[:2]] == ["[3/4] Building its Python environment",
                                                            "[4/4] Putting the previous version back"]
    assert rest[2:] == ["The update didn't finish: no space The previous version starts again."]
    assert following.returncode == 1


@posix
def test_an_update_killed_mid_step_ends_on_a_line_of_its_own(running: tuple[updater.Progress, FileLock]) -> None:
    if sys.platform == "win32":
        return
    import pty
    progress, lock = running
    main_end, terminal = pty.openpty()
    try:
        lock.unlock()
        done = subprocess.run([sys.executable, "-I", updater.__file__, str(progress.path), "--follow"], stdout=terminal,
                              timeout=60)
        shown = os.read(main_end, 65536).decode()
    finally:
        os.close(terminal)
        os.close(main_end)
    assert done.returncode == 1 and "\nThe update stopped before it finished." in shown, shown


@posix
def test_helab_typed_in_a_terminal_follows_the_update_from_outside_the_venv(
        running: tuple[updater.Progress, FileLock]) -> None:
    """It becomes the updater's ``--follow`` (the same process, another program): one that stayed a process of the venv
    would hold up the very update it watches."""
    if sys.platform == "win32":  # (A check type checkers follow.)
        return
    import pty
    progress, _ = running
    app = progress.path.parent.parent
    env = dict(os.environ, HELAB_APP_DIR_OVERRIDE=str(app), QT_QPA_PLATFORM="offscreen")
    main_end, terminal = pty.openpty()
    shown = b""
    typed = subprocess.Popen([sys.executable, "-c", START, str(ROOT)], cwd=app.parent, env=env, stdin=terminal,
                             stdout=terminal, stderr=terminal)
    os.close(terminal)

    def read_until(text: str) -> None:
        nonlocal shown
        deadline = time.monotonic() + 60
        while text.encode() not in shown:
            assert time.monotonic() < deadline, shown
            try:
                shown += os.read(main_end, 4096)
            except OSError:  # (Linux: the other end closed.)
                break
        assert text.encode() in shown, shown

    try:
        read_until("[2/5] Getting 0.0.2… ")
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(typed.pid)], capture_output=True,
                                 text=True).stdout.strip()
        assert command.endswith("--follow")
        assert not updater._runs_helab_from(command, [sys.prefix, os.path.realpath(sys.prefix)]), command
        progress.step(updater.BUILDING)
        progress.finish("updated", "", False)
        read_until("and has started.")
        assert typed.wait(30) == 0
    finally:
        typed.kill()
        typed.wait()
        os.close(main_end)
    assert os.listdir(app / "updates") and not (app / "logs").exists()  # (Nothing of HeLab's own started.)


def test_no_window_opens_in_tests(running: tuple[updater.Progress, FileLock], monkeypatch: pytest.MonkeyPatch) -> None:
    progress, _ = running
    app = progress.path.parent.parent
    opened: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_: opened.append(command))
    log = updater.Log(app / "updates" / "update.log")
    updater.open_window(job(app), log)
    assert opened == []
    monkeypatch.setenv("HELAB_UPDATER_TEST_WINDOW", "1")
    updater.open_window(job(app), log)
    assert len(opened) == 1 and opened[0][-2:] == [str(progress.path), "--window"]


@pytest.mark.skipif(sys.platform == "linux" or not (os.environ.get("CI") or os.environ.get("HELAB_SHOW_GUI")),
                    reason="opens a real window: CI's macOS and Windows, or HELAB_SHOW_GUI=1")
def test_the_window_closes_by_itself_when_the_update_ends(running: tuple[updater.Progress, FileLock]) -> None:
    progress, _ = running
    window = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-I", updater.__file__,
                               str(progress.path), "--window"], stderr=subprocess.PIPE, text=True)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            window.wait(5)  # (It stays while the update runs.)
        progress.finish("updated", "", False)
        assert window.wait(30) == 0, window.stderr and window.stderr.read()
    finally:
        window.kill()
        window.communicate()


@posix
def test_a_lock_file_left_by_root_holds_nothing_up(tmp_path: Path) -> None:
    """``sudo helab`` leaves ``instances/<pid>.lock`` as root's: not writable here (read-only stands in for it). It
    counted as a running ``helab convert`` for ever, and stopped the old logs' tidying (a Mac, 2026-12-22)."""
    if sys.platform == "win32":
        return
    left = tmp_path / "instances" / "4242.lock"
    held = FileLock(str(left))
    assert held.try_lock()
    left.chmod(0o444)
    try:
        assert updater.helab_locks(tmp_path, None) == ["another HeLab (a helab convert, process 4242) is running"]
        assert other_instances(str(tmp_path)) == [4242] and left.exists()
    finally:
        held.unlock()
    assert updater.helab_locks(tmp_path, None) == []
    assert not cache_locks.locked_elsewhere(str(left))
    assert other_instances(str(tmp_path)) == [] and not left.exists()  # (Ended: removed on the way, as any.)
    left.write_text("")
    left.chmod(0)
    if os.geteuid() != 0:
        [said] = updater.helab_locks(tmp_path, None)
        assert "another account" in said and str(left) in said and "convert" not in said
        assert other_instances(str(tmp_path)) == [4242] and left.exists()


@posix
def test_root_counts_only_in_another_accounts_folder(entry: ModuleType, tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HELAB_APP_DIR_OVERRIDE", str(tmp_path / "not" / "made" / "yet"))
    monkeypatch.setattr(os, "geteuid", lambda: 501)
    assert not entry._root_in_anothers_folder()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    real = os.stat
    owners = {str(tmp_path): 501, str(tmp_path / "HeLab"): 0}

    def owned(path: Any, *args: Any, **kwargs: Any) -> Any:
        found = real(path, *args, **kwargs)
        return SimpleNamespace(st_uid=owners[str(path)]) if str(path) in owners and not kwargs else found
    monkeypatch.setattr(os, "stat", owned)
    assert entry._root_in_anothers_folder()
    # An app folder root made in an earlier start: still in another account's folder.
    (tmp_path / "HeLab").mkdir()
    monkeypatch.setenv("HELAB_APP_DIR_OVERRIDE", str(tmp_path / "HeLab"))
    assert entry._root_in_anothers_folder()
    owners[str(tmp_path)] = 0
    assert not entry._root_in_anothers_folder()  # (Root's own folders: a container.)


@posix
@pytest.mark.parametrize("answer", ["", "y", None], ids=["Enter", "y", "no terminal"])
def test_started_as_root_asks_first_and_a_no_leaves_nothing(tmp_path: Path, answer: str | None) -> None:
    """``sudo helab``: asked before the imports, which make the app folder already (as root's)."""
    if sys.platform == "win32":
        return
    if os.stat(tmp_path).st_uid == 0:
        pytest.skip("run as root: no other account's folder")
    import pty
    app = tmp_path / "caches" / "HeLab"
    code = ("import os, sys; sys.path.insert(0, sys.argv[1]); sys.argv = ['helab']; os.geteuid = lambda: 0"
            "\nimport helab.main; print('goes on', helab.main._AS_ROOT)")
    env = dict(os.environ, HELAB_APP_DIR_OVERRIDE=str(app), HELAB_DIR_CACHES_OVERRIDE=str(app / "caches"),
               HELAB_DIR_TEMPS_OVERRIDE=str(app / "temps"), QT_QPA_PLATFORM="offscreen")
    command = [sys.executable, "-c", code, str(ROOT)]
    if answer is None:
        done = subprocess.run(command, cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=180)
        assert done.returncode == 1 and "started as root" in done.stderr and "goes on" not in done.stdout
    else:
        main_end, terminal = pty.openpty()
        try:
            asked = subprocess.Popen(command, cwd=tmp_path, env=env, stdin=terminal, stderr=terminal,
                                     stdout=subprocess.PIPE, text=True)
            os.write(main_end, f"{answer}\n".encode())
            out = asked.communicate(timeout=180)[0]
        finally:
            os.close(terminal)
            os.close(main_end)
        assert (asked.returncode, "goes on True" in out) == ((0, True) if answer == "y" else (1, False)), out
    assert app.parent.exists() is (answer == "y")

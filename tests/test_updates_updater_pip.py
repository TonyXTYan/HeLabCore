"""The updater's pip mode (``install: pip``): HeLab installed with pip from a release tag into a venv (as a lab pack
installs it), updated by building a new venv beside it with the next tag and swapping it in.

The world is ``test_updates_updater``'s ``Lab`` (a bare repo as the remote, an empty global git config, nothing leaving
the machine), with the remote's GitHub URL rewritten to it in that global config, so the updater's own fetch and the
fake ``uv``'s "pip install" both reach it. The fake ``uv`` installs the revision asked for (a tag or a commit) into the
venv's site-packages with a ``helab-<version>.dist-info`` whose ``direct_url.json`` names the URL, that revision and its
commit, as pip and uv do; other requirement lines become empty distributions, so carrying them over can be checked.
"""
from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

from test_updates_updater import REPO_URL, PYPROJECT, SETUP, Lab, why

FAKE_UV_PIP = r'''
import json, os, re, shutil, subprocess, sys, tempfile, venv
from pathlib import Path
log = Path(os.environ["FAKE_UV_LOG"])
argv = sys.argv[1:]
entry = {"argv": argv}
if "-r" in argv:
    entry["requirements"] = Path(argv[argv.index("-r") + 1]).read_text().splitlines()
if "-c" in argv:
    entry["constraints"] = Path(argv[argv.index("-c") + 1]).read_text()
with log.open("a") as f:
    f.write(json.dumps(entry) + "\n")
if Path(os.environ["FAKE_UV_FAIL"]).exists():
    print("fake uv: failing as asked", file=sys.stderr)
    raise SystemExit(1)
if argv[0] == "venv":
    venv.EnvBuilder(with_pip=False, symlinks=sys.platform != "win32").create(argv[-1])
    raise SystemExit(0)
python = Path(argv[argv.index("--python") + 1])
root = python.parent.parent
site = next(root.rglob("site-packages"))
(site / "stubs.pth").write_text(os.environ["FAKE_UV_STUBS"] + "\n")
def dist(name, version, files=None, requires=()):
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                                   + "".join(f"Requires-Dist: {r}\n" for r in requires))
    (info / "RECORD").write_text("")
    for key, text in (files or {}).items():
        (info / key).write_text(text)
for line in entry["requirements"]:
    line = line.strip()
    match = re.fullmatch(r"helab(?:\[[a-z,-]+\])? @ git\+(https://\S+)@(\S+)", line)
    if match:
        url, revision = match[1], match[2]
        wrong = Path(os.environ["FAKE_UV_REF"])
        fetch = wrong.read_text().strip() if wrong.exists() else revision
        moved = Path(os.environ["FAKE_UV_MOVE"])
        if moved.exists():  # The remote's tag moves now: after the updater's check, before the install reads it.
            subprocess.run(["git", "--git-dir", os.environ["FAKE_UV_REMOTE"], "update-ref", *moved.read_text().split()],
                           check=True)
        source = Path(tempfile.mkdtemp())
        for command in (["clone", "-q", url, str(source / "src")],
                        ["-C", str(source / "src"), "checkout", "-q", "--detach", fetch]):
            done = subprocess.run(["git", *command], capture_output=True, text=True)
            if done.returncode:
                print(done.stderr, file=sys.stderr)
                raise SystemExit(1)
        commit = subprocess.run(["git", "-C", str(source / "src"), "rev-parse", "HEAD"], capture_output=True,
                                text=True).stdout.strip()
        with Path(os.environ["FAKE_UV_BUILT"]).open("a") as f:
            f.write(commit + "\n")  # (Where a real install runs this commit's setup.py.)
        shutil.copytree(source / "src" / "helab", site / "helab")
        version = (site / "helab" / "_version.py").read_text().split('"')[1]
        direct = {"url": url, "vcs_info": {"vcs": "git", "commit_id": commit, "requested_revision": revision}}
        dist("helab", version, {"direct_url.json": json.dumps(direct)}, requires=["numpy>=1"])
        shutil.rmtree(source, ignore_errors=True)
    elif re.fullmatch(r"[A-Za-z0-9._-]+==\S+", line):
        name, version = line.split("==")
        dist(name, version)
    elif re.fullmatch(r"[A-Za-z0-9._-]+", line):
        dist(line, "9.9")  # (A name the lock pins: the lock decides its version.)
'''

FAKE_HELAB_PIP = r'''
import importlib.metadata, json, os, sys
from pathlib import Path
base = Path(sys.argv[1])
token = os.environ.get("HELAB_UPDATE_TOKEN", "")
with (base / "launches.jsonl").open("a") as f:
    f.write(json.dumps({"token": token, "version": importlib.metadata.version("helab"),
                        "python": sys.executable}) + "\n")
behaviour = (base / "behaviour").read_text().strip() if (base / "behaviour").exists() else "ok"
if token and behaviour == "crash-new":
    raise SystemExit(3)
if token:
    (Path(os.environ["FAKE_APP_DIR"]) / "updates" / f"started-{token}").write_text("")
'''


def python_in(folder: Path) -> Path:
    return folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


class PipLab(Lab):
    """``Lab`` with HeLab pip-installed from ``v0.0.1`` into ``pack/.venv``, beside a package HeLab doesn't need
    (``labextra``), one it does (``numpy``, a requirement of the fake helab) and one the lock pins (``a``)."""

    def __init__(self, base: Path) -> None:
        super().__init__(base)
        (base / "gitconfig").write_text(f'[url "{self.remote.as_posix()}"]\n\tinsteadOf = {REPO_URL}\n')
        self.env.update(FAKE_UV_REF=str(base / "uv-ref"), FAKE_UV_MOVE=str(base / "uv-move"),
                        FAKE_UV_BUILT=str(base / "uv-built"), FAKE_UV_REMOTE=str(self.remote))
        for script, text in (("fake_uv_pip.py", FAKE_UV_PIP), ("fake_helab_pip.py", FAKE_HELAB_PIP)):
            (base / script).write_text(text)
        self.pack = base / "pack"
        self.pack.mkdir()
        self.pip_venv = self.pack / ".venv"
        requirements = base / "pack-requirements.txt"
        requirements.write_text(f"helab @ git+{REPO_URL}@v0.0.1\nlabextra==1.2\nnumpy==2.0\na==0.9\n")
        for command in (["venv", str(self.pip_venv)],
                        ["pip", "install", "--python", str(python_in(self.pip_venv)), "-r", str(requirements)]):
            done = subprocess.run([sys.executable, str(base / "fake_uv_pip.py"), *command], env=self.env,
                                  capture_output=True, text=True)
            assert done.returncode == 0, done.stderr
        (base / "uv.log").unlink()
        (base / "uv-built").unlink()

    def request(self, **overrides: Any) -> Path:
        defaults: dict[str, Any] = {
            "install": "pip", "checkout": str(self.pack), "venv": str(self.pip_venv), "tag": "v0.0.2",
            "uv": [sys.executable, str(self.base / "fake_uv_pip.py")],
            "relaunch": [str(python_in(self.pip_venv)), str(self.base / "fake_helab_pip.py"), str(self.base)]}
        return super().request(**{**defaults, **overrides})

    def uv_entries(self) -> list[dict[str, Any]]:
        """Each call of the fake uv: its arguments, and the requirements and constraints it was given."""
        path = self.base / "uv.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def installed(self, folder: Path | None = None) -> dict[str, Any]:
        """What the venv holds: helab's version, its direct_url.json, and every distribution's name."""
        site = next((folder or self.pip_venv).rglob("site-packages"))
        infos = sorted(site.glob("*.dist-info"))
        names = dict(info.name.removesuffix(".dist-info").split("-", 1) for info in infos)
        helab = next(info for info in infos if info.name.startswith("helab-"))
        return {"version": names["helab"], "names": names,
                "direct": json.loads((helab / "direct_url.json").read_text())}


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[PipLab]:
    if shutil.which("git") is None:
        pytest.skip("git isn't installed")
    yield PipLab(tmp_path)


def test_a_pip_install_updates_to_the_tag_in_a_new_venv_and_restores(lab: PipLab) -> None:
    old = lab.git(lab.seed, "rev-parse", "v0.0.1")
    target = lab.publish("0.0.2", tag=True, lock="a\nlabextra")
    plan = lab.dry_run(target=target)
    assert plan["ok"], plan["refusals"]
    assert plan["previous"] == old and plan["target"] == target and plan["rebuild"]
    assert plan["previous_version"] == "0.0.1" and plan["target_version"] == "0.0.2"
    assert "keeping the 2 other packages" in " ".join(plan["steps"])  # (labextra and a; numpy is helab's.)
    assert lab.installed()["version"] == "0.0.1" and lab.uv_entries() == []  # (The dry run changes nothing.)
    assert not list((lab.app_dir / "updates").glob("source-*"))  # (Its fetch is gone with it.)

    last = lab.run(target=target)
    assert last["outcome"] == "updated", why(last)
    assert last["install"] == "pip" and last["from_version"] == "0.0.1" and last["to_version"] == "0.0.2"
    now = lab.installed()
    assert now["version"] == "0.0.2" and now["direct"]["vcs_info"]["commit_id"] == target
    assert now["direct"]["vcs_info"]["requested_revision"] == target
    assert lab.installed(Path(str(lab.pip_venv) + ".previous"))["version"] == "0.0.1"
    build = [call for call in lab.uv_entries() if call["argv"][:2] == ["pip", "install"]]
    assert len(build) == 1
    # The checked commit, the other packages (the lock's own pin by name only), and the release's lock as constraints.
    assert build[0]["requirements"] == [f"helab @ git+{REPO_URL}@{target}", "a", "labextra"]
    assert build[0]["constraints"] == "a\nlabextra\n"
    assert lab.uv_entries()[0]["argv"][:3] == ["venv", "--relocatable", "--seed"]
    assert set(now["names"]) >= {"helab", "labextra", "a"} and "numpy" not in now["names"]
    launches = lab.launches()
    assert len(launches) == 1 and launches[0]["token"] and launches[0]["version"] == "0.0.2"
    previous = json.loads((lab.app_dir / "updates" / "previous.json").read_text())
    assert previous["install"] == "pip" and previous["from"] == old and previous["to"] == target
    assert previous["from_version"] == "0.0.1" and previous["venv"] == str(lab.pip_venv)
    assert previous["tag"] == "v0.0.2"  # (The release, which the venv's own record no longer names.)
    leftovers = [path.name for path in (lab.app_dir / "updates").iterdir()
                 if path.name.startswith(("source-", "requirements-", "constraints-"))]
    assert leftovers == []

    restored = lab.run(action="restore")
    assert restored["outcome"] == "restored", why(restored)
    assert lab.installed()["version"] == "0.0.1"
    assert lab.installed(Path(str(lab.pip_venv) + ".previous"))["version"] == "0.0.2"
    assert lab.launches(2)[1]["version"] == "0.0.1"


def test_a_new_version_that_fails_to_start_is_rolled_back_to_the_old_venv(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    (lab.base / "behaviour").write_text("crash-new")
    last = lab.run(target=target)
    assert last["outcome"] == "rolled back", why(last)
    assert lab.installed()["version"] == "0.0.1"
    assert not Path(str(lab.pip_venv) + ".previous").exists()
    assert not (lab.app_dir / "updates" / "previous.json").exists()
    assert [launch["version"] for launch in lab.launches(2)] == ["0.0.2", "0.0.1"]


def test_a_failed_build_changes_nothing(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    (lab.base / "uv-fail").write_text("")
    last = lab.run(target=target)
    assert last["outcome"] == "failed" and "Building the new venv failed" in last["reason"], why(last)
    assert lab.installed()["version"] == "0.0.1"
    assert not Path(str(lab.pip_venv) + ".new").exists() and not Path(str(lab.pip_venv) + ".previous").exists()


def test_a_build_that_installs_another_commit_is_refused_its_swap(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    (lab.base / "uv-ref").write_text("v0.0.1")  # (An installer that installs something else than it was asked for.)
    last = lab.run(target=target)
    assert last["outcome"] == "failed" and f"not v0.0.2 ({target[:7]})" in last["reason"], why(last)
    assert lab.installed()["version"] == "0.0.1" and not Path(str(lab.pip_venv) + ".new").exists()


def test_a_tag_that_moves_before_the_install_changes_nothing_of_it(lab: PipLab) -> None:
    """The install names the checked commit, so no other commit is built, whatever the tag's name means by then."""
    target = lab.publish("0.0.2", tag=True)
    lab.git(lab.seed, "checkout", "-q", "-b", "side")
    other = lab.commit("0.0.2", files={"other.txt": "another commit of the same version"})
    lab.git(lab.seed, "push", "-q", "origin", "side")
    (lab.base / "uv-move").write_text(f"refs/tags/v0.0.2 {other}")
    last = lab.run(target=target)
    assert lab.git(lab.remote, "rev-parse", "refs/tags/v0.0.2") == other  # (It moved during the run.)
    assert (lab.base / "uv-built").read_text().split() == [target], why(last)
    assert last["outcome"] == "updated", why(last)
    assert lab.installed()["direct"]["vcs_info"]["commit_id"] == target
    # And the next check of that tag, wanting the commit it had, is refused before anything is installed.
    lab.run(action="restore")
    plan = lab.dry_run(target=target)
    assert not plan["ok"] and "isn't on TonyXTYan/HeLabCore's main" in " ".join(plan["refusals"]), plan


def test_an_install_by_commit_updates_again_and_by_an_older_updaters_tag_too(lab: PipLab) -> None:
    """What a venv's record names, a tag (a lab pack's pin, an update by an older HeLab) or a commit (an update by
    this one), makes no difference to the next update."""
    first = lab.publish("0.0.2", tag=True)
    assert lab.installed()["direct"]["vcs_info"]["requested_revision"] == "v0.0.1"
    assert lab.run(target=first)["outcome"] == "updated"
    second = lab.publish("0.0.3", tag=True)
    last = lab.run(tag="v0.0.3", target=second)
    assert last["outcome"] == "updated" and last["from_version"] == "0.0.2", why(last)
    assert lab.installed()["direct"]["vcs_info"] == {"vcs": "git", "commit_id": second, "requested_revision": second}


@pytest.mark.parametrize(("change", "words"), [
    ({"mode": "branch"}, "A pip install updates from release to release only."),
    ({"target": "f" * 40}, "not the fffffff the check found"),
    ({"tag": "v0.0.1", "target": ""}, "already on that version"),
    ({"tag": "main"}, "isn't a release tag"),
    ({"uv": ["/nonexistent/uv"]}, "uv isn't installed"),
])
def test_pip_refusals(lab: PipLab, change: dict[str, Any], words: str) -> None:
    target = lab.publish("0.0.2", tag=True)
    plan = lab.dry_run(**{"target": target, **change})
    assert not plan["ok"] and words in " ".join(plan["refusals"]), plan["refusals"]


def test_a_tag_not_on_main_is_refused(lab: PipLab) -> None:
    lab.git(lab.seed, "checkout", "-q", "-b", "side")
    side = lab.commit("0.0.3")
    lab.git(lab.seed, "tag", "v0.0.3")
    lab.git(lab.seed, "push", "-q", "origin", "side", "v0.0.3")
    plan = lab.dry_run(tag="v0.0.3", target=side)
    assert not plan["ok"] and "isn't on TonyXTYan/HeLabCore's main" in " ".join(plan["refusals"])


def test_a_venv_not_installed_from_a_tag_is_refused(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    site = next(lab.pip_venv.rglob("site-packages"))
    next(site.glob("helab-*.dist-info")).joinpath("direct_url.json").write_text(
        json.dumps({"url": "file:///somewhere/HeLabCore", "dir_info": {"editable": True}}))
    plan = lab.dry_run(target=target)
    assert not plan["ok"] and "wasn't installed with pip from a GitHub repo's tag" in " ".join(plan["refusals"])


def test_restore_refuses_when_the_venv_changed_since(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    assert lab.run(target=target)["outcome"] == "updated"
    previous = lab.app_dir / "updates" / "previous.json"
    previous.write_text(json.dumps({**json.loads(previous.read_text()), "to": "e" * 40}))
    plan = lab.dry_run(action="restore")
    assert not plan["ok"] and "venv changed since the update" in " ".join(plan["refusals"])


def test_another_repos_release_is_refused(lab: PipLab) -> None:
    target = lab.publish("0.0.2", tag=True)
    plan = lab.dry_run(target=target, repository="someone/HeLabCore")
    assert not plan["ok"] and "installed from TonyXTYan/HeLabCore" in " ".join(plan["refusals"])


def test_a_package_from_a_local_file_is_carried_over_from_that_file(lab: PipLab) -> None:
    wheel = lab.base / "wheels" / "labtool-1.0-py3-none-any.whl"
    wheel.parent.mkdir()
    wheel.write_bytes(b"")
    site = next(lab.pip_venv.rglob("site-packages"))
    info = site / "labtool-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: labtool\nVersion: 1.0\n")
    (info / "direct_url.json").write_text(json.dumps({"url": wheel.as_uri(), "archive_info": {}}))
    target = lab.publish("0.0.2", tag=True)
    assert lab.run(target=target)["outcome"] == "updated"
    build = [call for call in lab.uv_entries() if call["argv"][:2] == ["pip", "install"]]
    # The wheel itself, never ``labtool==1.0`` from an index.
    assert f"labtool @ {wheel.as_uri()}" in build[0]["requirements"]


def test_a_package_whose_local_file_is_gone_is_refused(lab: PipLab) -> None:
    gone = lab.base / "wheels" / "labtool-1.0-py3-none-any.whl"
    site = next(lab.pip_venv.rglob("site-packages"))
    info = site / "labtool-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: labtool\nVersion: 1.0\n")
    (info / "direct_url.json").write_text(json.dumps({"url": gone.as_uri(), "archive_info": {}}))
    target = lab.publish("0.0.2", tag=True)
    plan = lab.dry_run(target=target)
    assert not plan["ok"] and "from local files that are gone" in " ".join(plan["refusals"]), plan["refusals"]
    assert "labtool (" in " ".join(plan["refusals"])


@pytest.mark.parametrize("named", [{"setup.py": SETUP}, {"pyproject.toml": PYPROJECT}], ids=["setup.py", "pyproject.toml"])
def test_an_update_keeps_an_installed_extra_with_its_own_lock(lab: PipLab, named: dict[str, str]) -> None:
    """``helab[agent]``: a package the extra needs only from the new version on comes with it."""
    info = next(lab.pip_venv.rglob("helab-0.0.1.dist-info"))
    with (info / "METADATA").open("a") as file:
        file.write('Provides-Extra: agent\nRequires-Dist: labextra; extra == "agent"\n')
    target = lab.publish("0.0.2", tag=True, lock="a", files={**named, "requirements-agent.lock": "labextra==1.3\nnewer==1.0\n"})
    last = lab.run(target=target)
    assert last["outcome"] == "updated", why(last)
    [build] = [call for call in lab.uv_entries() if call["argv"][:2] == ["pip", "install"]]
    assert build["requirements"] == [f"helab[agent] @ git+{REPO_URL}@{target}", "a", "labextra"]
    assert build["constraints"].split() == ["a", "labextra==1.3", "newer==1.0"]
    assert "Keeping HeLab's extras: agent" in last["_log"]

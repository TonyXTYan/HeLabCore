"""How this HeLab was installed (``helab.updates.install``) and what follows from it: the record pip and uv leave
(``direct_url.json``) read for a known repo's tag, only for this very package in a virtual environment; the
settings' offer of Update and restart; the updater's request for a pip install; and Restore's previous version."""
from __future__ import annotations

from collections.abc import Mapping
from importlib import metadata
import json
from pathlib import Path
import sys

import pytest

from helab.build_info import BuildInfo
from helab.updates import install, launch, settings as update_settings, updater
from helab.updates.versions import BRANCH, RELEASES, Commit, Offer, Release

SHA = "8dda4587185c8d3ea85e471d7bb78057178731e8"
DIRECT = {"url": "https://github.com/TonyXTYan/HeLabCore",
          "vcs_info": {"vcs": "git", "commit_id": SHA, "requested_revision": "v0.0.9a1"}}
OFFER = Offer(RELEASES, "0.0.10", "0.0.10", release=Release("v0.0.10", "0.0.10", False), commit=Commit("d" * 40))
PIPPED = BuildInfo(version="0.0.9a1", commit=SHA, branch="master", built_at="2026-12-18T00:00:00Z", dirty=True)


@pytest.mark.parametrize(("data", "expected"), [
    (DIRECT, ("TonyXTYan/HeLabCore", "v0.0.9a1", SHA)),
    ({**DIRECT, "url": "https://github.com/tonyxtyan/helabcore.git"}, ("TonyXTYan/HeLabCore", "v0.0.9a1", SHA)),
    ({**DIRECT, "url": "https://github.com/HeBECANU/HeLab"}, None),  # (No longer a source.)
    ({**DIRECT, "url": "https://github.com/someone/HeLabCore"}, None),  # (Not a known repo.)
    ({**DIRECT, "url": "https://gitlab.com/TonyXTYan/HeLabCore"}, None),
    ({**DIRECT, "url": "git@github.com:TonyXTYan/HeLabCore"}, None),
    ({**DIRECT, "vcs_info": {"vcs": "hg", "commit_id": SHA}}, None),
    ({**DIRECT, "vcs_info": {"vcs": "git", "commit_id": "v0.0.9a1"}}, None),
    ({"url": "file:///home/me/HeLabCore", "dir_info": {"editable": True}}, None),  # (A checkout's.)
    ({"url": "https://example.invalid/helab-0.0.9a1.tar.gz", "archive_info": {}}, None),
])
def test_only_a_git_install_from_a_known_repo_is_read(data: dict[str, object],
                                                      expected: tuple[str, str, str] | None) -> None:
    assert install.read_direct_url(json.dumps(data)) == expected
    assert install.read_direct_url("not json") is None and install.read_direct_url("[]") is None


def fake_distribution(site: Path, direct: Mapping[str, object] | None) -> metadata.Distribution:
    (site / "helab").mkdir(parents=True)
    (site / "helab" / "__init__.py").write_text("")
    info = site / "helab-0.0.9a1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: helab\nVersion: 0.0.9a1\n")
    if direct is not None:
        (info / "direct_url.json").write_text(json.dumps(direct))
    return metadata.PathDistribution(info)


def test_a_pip_install_is_this_package_in_a_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = tmp_path / "venv" / "site-packages"
    found = fake_distribution(site, DIRECT)
    monkeypatch.setattr(metadata, "distribution", lambda name: found)
    assert install.pip_install_at(site / "helab", str(tmp_path / "venv"), sys.base_prefix) == install.PipInstall(
        "TonyXTYan/HeLabCore", "v0.0.9a1", SHA, "0.0.9a1", str(tmp_path / "venv"))
    # Not in a venv, another package's files (a checkout found first), or frozen: no pip install.
    assert install.pip_install_at(site / "helab", sys.base_prefix, sys.base_prefix) is None
    assert install.pip_install_at(tmp_path / "checkout" / "helab", str(tmp_path / "venv"), sys.base_prefix) is None
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert install.pip_install_at(site / "helab", str(tmp_path / "venv"), sys.base_prefix) is None


def test_no_direct_url_or_no_distribution_is_no_pip_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = tmp_path / "venv" / "site-packages"
    found = fake_distribution(site, None)
    monkeypatch.setattr(metadata, "distribution", lambda name: found)
    assert install.pip_install_at(site / "helab", str(tmp_path / "venv"), sys.base_prefix) is None

    def missing(name: str) -> metadata.Distribution:
        raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, "distribution", missing)
    assert install.pip_install_at(site / "helab", str(tmp_path / "venv"), sys.base_prefix) is None


def test_a_pip_install_can_update_follows_its_repo_and_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    pipped = install.PipInstall("TonyXTYan/HeLabCore", "v0.0.9a1", SHA, "0.0.9a1", sys.prefix)
    monkeypatch.setattr(install, "pip_install", lambda: pipped)
    assert update_settings.install_kind(PIPPED) == install.PIP and update_settings.can_update(PIPPED)
    assert update_settings.default_repository(PIPPED) == "TonyXTYan/HeLabCore"
    assert update_settings.default_mode(PIPPED) == RELEASES
    monkeypatch.setattr(install, "pip_install", lambda: None)
    assert update_settings.install_kind(PIPPED) == "" and not update_settings.can_update(PIPPED)


def test_a_pip_request_names_the_venvs_folder_and_releases_only(tmp_path: Path) -> None:
    asked = launch.Asked(OFFER, RELEASES, "TonyXTYan/HeLabCore", "master", install=install.PIP)
    path = launch.write_request(str(tmp_path), asked, "0123456789abcdef")
    data = json.loads(path.read_text())
    assert data["install"] == install.PIP and data["checkout"] == str(Path(sys.prefix).parent)
    assert data["venv"] == sys.prefix and data["tag"] == "v0.0.10"
    job = updater.read_job(path)
    assert job.install == install.PIP and job.checkout == Path(sys.prefix).parent
    with pytest.raises(ValueError):
        launch.write_request(str(tmp_path), launch.Asked(None, BRANCH, "TonyXTYan/HeLabCore", "main",
                                                         install=install.PIP), "0123456789abcdef")


def test_restore_is_kept_for_a_pip_install_by_its_venv(tmp_path: Path) -> None:
    previous = tmp_path / "updates" / "previous.json"
    updater.write_json(previous, {"install": install.PIP, "venv": sys.prefix, "from": "a" * 40, "to": "b" * 40,
                                  "mode": RELEASES, "checkout": "/elsewhere"})
    assert launch.previous_kept(str(tmp_path))["to"] == "b" * 40
    updater.write_json(previous, {"install": install.PIP, "venv": "/elsewhere/.venv", "checkout": str(
        launch.checkout())})
    assert launch.previous_kept(str(tmp_path)) == {}


def test_an_outcome_names_a_pip_installs_versions() -> None:
    record = {"from": "a" * 40, "to": "b" * 40, "install": install.PIP, "from_version": "0.0.9a1",
              "to_version": "0.0.10"}
    assert launch.outcome_words({**record, "outcome": "updated"}) == (True, "HeLab was updated to 0.0.10 (BBBBBB).")
    fine, words = launch.outcome_words({**record, "outcome": "failed", "reason": "uv failed"})
    assert not fine and "HeLab is still 0.0.9a1 (AAAAAA)" in words

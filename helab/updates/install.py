"""How this HeLab was installed, which decides how it updates (``roadmaps/app-updates.md``, "pip installs"):

- a **checkout**: a git checkout run from source (``settings.is_source``), updated by git;
- a **pip install**: ``helab`` installed into a virtual environment by pip or uv from a known repo's git tag, as
  the lab pack's ``requirements.txt`` does (``helab @ git+https://github.com/TonyXTYan/HeLabCore@v0.0.9a1``),
  updated by building a new venv beside the old one;
- anything else (a compiled build, a wheel or a PyPI install): it only checks.

A pip install is told by the record pip and uv leave in the package's ``.dist-info`` (``direct_url.json``,
PEP 610): a git URL of one of ``github.REPOSITORIES``, what was asked for (a tag; after an update by HeLab, the
commit of the release's tag, which the updater checked) and the commit installed. Only the
distribution whose files are this very package counts, never another ``helab`` on the path. Standard library and
``github``'s constants only: no Qt.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import metadata
import json
import os
from pathlib import Path
import re
import sys

from helab.build_info import PACKAGE_DIR
from helab.updates.github import REPOSITORIES

CHECKOUT = "checkout"
PIP = "pip"
DISTRIBUTION = "helab"
# What pip and uv write for a git install from GitHub (https only: the updater installs from that URL again).
GITHUB_URL = re.compile(r"https://github\.com/(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+?)(?:\.git)?/?")
SHA = re.compile(r"[0-9a-f]{40,64}")


@dataclass(frozen=True)
class PipInstall:
    """``helab`` installed from a known repo's git URL, as its ``direct_url.json`` says."""
    repository: str  # One of ``REPOSITORIES``, as written there.
    revision: str  # What was asked for: a tag ("v0.0.9a1"), else a branch or commit; "" if none.
    commit: str  # The commit installed.
    version: str  # The distribution's version.
    prefix: str  # The environment it is installed in (``sys.prefix``).


def known(name: str) -> str:
    for repository in REPOSITORIES:
        if name.lower() == repository.lower():
            return repository
    return ""


def read_direct_url(text: str) -> tuple[str, str, str] | None:
    """(repository, requested revision, commit) of a git install from a known GitHub repo, else None (an editable
    install, a local folder, an archive, another host or an unknown repo)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    vcs = data.get("vcs_info")
    url = data.get("url")
    if not isinstance(vcs, dict) or vcs.get("vcs") != "git" or not isinstance(url, str):
        return None
    if isinstance(data.get("dir_info"), dict):  # (Editable: a checkout's.)
        return None
    match = GITHUB_URL.fullmatch(url)
    commit, revision = vcs.get("commit_id"), vcs.get("requested_revision", "")
    if match is None or not isinstance(commit, str) or not SHA.fullmatch(commit) or not isinstance(revision, str):
        return None
    repository = known(f"{match['owner']}/{match['name']}")
    return (repository, revision, commit) if repository else None


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except OSError:
        return False


def pip_install_at(package_dir: Path, prefix: str, base_prefix: str) -> PipInstall | None:
    """The pip install whose package is ``package_dir``, in the virtual environment ``prefix``, or None."""
    if getattr(sys, "frozen", False) or os.path.normcase(prefix) == os.path.normcase(base_prefix):
        return None  # (Frozen, or not in a virtual environment: nothing a new venv could replace.)
    try:
        distribution = metadata.distribution(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return None
    # The distribution found must be this package's (``helab/__init__.py`` among its files), not a checkout's.
    if not _same(Path(str(distribution.locate_file("helab"))), package_dir):
        return None
    found = read_direct_url(distribution.read_text("direct_url.json") or "")
    if found is None:
        return None
    repository, revision, commit = found
    return PipInstall(repository, revision, commit, distribution.version, prefix)


@cache
def pip_install() -> PipInstall | None:
    """This HeLab's pip install, or None (asked once per run: the venv doesn't change under a running HeLab)."""
    return pip_install_at(PACKAGE_DIR, sys.prefix, getattr(sys, "base_prefix", sys.prefix))

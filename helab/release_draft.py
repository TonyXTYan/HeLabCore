"""Validate release archives and resume owned assets on an unpublished GitHub draft."""

import argparse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys
from typing import Protocol, cast
from urllib.parse import quote
import zipfile

from packaging.version import InvalidVersion, Version

ASSET_NAMES = ("HeLab-macos.zip", "HeLab-windows.zip", "HeLab-ubuntu.zip")


def release_name(tag: str) -> str:
    """The name CI gives a release (how ``get_release`` knows its draft, listed as "untagged-…")."""
    return f"Automated Release {tag}"


MARKER = re.compile(r"<!-- helab-release-manifest:(.*?) -->", re.DOTALL)


def _tag_version(tag: str) -> Version | None:
    """A release tag's version: ``v`` and a PEP 440 version (``v0.0.8a1``), else None (``v.0.0.1i``,
    ``CI-CD-everything-passed``)."""
    if not tag.startswith("v"):
        return None
    try:
        return Version(tag[1:])
    except InvalidVersion:
        return None


def previous_tag(tag: str, history: Iterable[str]) -> str | None:
    """The newest ``v`` tag of a lower version than ``tag`` among ``history`` (the tags in its commit's history,
    ``git tag --merged``; ``previous_release`` passes only published full releases' tags). A version never tagged
    has no say: v0.0.8a1's is v0.0.6a1, v0.0.7a1's release job having failed before tagging it. Alone (the
    releases unavailable), it is the notes' fallback."""
    current = _tag_version(tag)
    if current is None:
        raise ValueError(f"Not a release tag: {tag}")
    earlier = [(version, name) for name in history if name != tag
               for version in [_tag_version(name)] if version is not None and version < current]
    return max(earlier)[1] if earlier else None


def previous_release(tag: str, history: Iterable[str], released: Iterable[str]) -> str | None:
    """The release ``tag``'s notes compare with (Tony, 2026-11-04): the previous published full GitHub release, an
    alpha published as one included (v0.0.9's is v0.0.8a1). Of ``released`` (``GitHubReleases.full_release_tags``:
    published, not marked pre-release), those in the commit's ``history``, the highest version lower than
    ``tag``'s."""
    full = set(released)
    return previous_tag(tag, [name for name in history if name in full])


def tags_in_history(root: Path, commit: str) -> list[str]:
    """The tags whose commits are in ``commit``'s history (itself included)."""
    return subprocess.check_output(["git", "-C", str(root), "tag", "--merged", commit], text=True).split()


FULL_CHANGELOG = "**Full Changelog**"


def release_body(*, tag: str, commit: str, previous: str | None, server_url: str, repository: str,
                 run_url: str, notes: str, when: datetime) -> str:
    """A new draft's notes: its tag and commit, linked; the workflow run; GitHub's generated notes; the
    builds; and a "Full Changelog" link from the previous release's tag (to the tag's commits when there is
    none). ``manifest_body`` adds the asset manifest below."""
    site = f"{server_url.rstrip('/')}/{repository}"
    changes = (f"{site}/compare/{quote(previous, safe='')}...{quote(tag, safe='')}" if previous
               else f"{site}/commits/{quote(tag, safe='')}")
    # GitHub's notes end with their own "Full Changelog" line; ours replaces it, so there is one.
    generated = "\n".join(line for line in MARKER.sub("", notes).strip().splitlines()
                           if not line.startswith(FULL_CHANGELOG)).strip()
    return "\n".join([
        f"## Release [{tag}]({site}/tree/{quote(tag, safe='')})",
        "",
        f"**Date:** {when.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC",
        "",
        f"**Commit:** [{commit}]({site}/commit/{commit})",
        "",
        f"**Workflow Run:** [View Details]({run_url})",
        "",
        *([generated, ""] if generated else []),
        "### Build Artifacts",
        "",
        "- **macOS ARM64** build (Python 3.13)",
        "- **Windows Intel64** build (Python 3.13)",
        "- **Ubuntu Intel64** build (Python 3.13)",
        "",
        "**Note:** This is an automated release. Please verify builds before production use.",
        "",
        f"{FULL_CHANGELOG}: {changes}",
    ]) + "\n"


@dataclass(frozen=True)
class Asset:
    id: int
    name: str
    size: int
    state: str
    digest: str | None


@dataclass(frozen=True)
class Draft:
    id: int
    draft: bool
    body: str
    assets: tuple[Asset, ...]


@dataclass(frozen=True)
class Fingerprint:
    size: int
    digest: str


@dataclass(frozen=True)
class Manifest:
    commit: str
    assets: dict[str, Fingerprint]


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return cast(dict[str, object], value)


def _integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Expected an integer")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a string")
    return value


def read_manifest(body: str) -> Manifest | None:
    match = MARKER.search(body)
    if match is None:
        return None
    data = _object(json.loads(match.group(1)))
    commit = _string(data.get("commit"))
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("Invalid release commit in manifest")
    entries = _object(data.get("assets"))
    assets: dict[str, Fingerprint] = {}
    for name, value in entries.items():
        entry = _object(value)
        size, digest = _integer(entry.get("size")), _string(entry.get("digest"))
        if name not in ASSET_NAMES or size <= 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("Invalid release asset manifest")
        assets[name] = Fingerprint(size, digest)
    return Manifest(commit, assets)


def manifest_body(body: str, manifest: Manifest) -> str:
    data = {"commit": manifest.commit, "assets": {
        name: {"size": item.size, "digest": item.digest} for name, item in manifest.assets.items()
    }}
    return MARKER.sub("", body).rstrip() + "\n\n<!-- helab-release-manifest:" + json.dumps(data, sort_keys=True) + " -->\n"


def asset_matches(asset: Asset, expected: Fingerprint) -> bool:
    return (asset.state == "uploaded" and asset.size == expected.size and asset.size > 0
            and asset.digest == expected.digest)


def release_complete(release: Draft | None, commit: str) -> bool:
    if release is None:
        return False
    # Published releases are immutable to this workflow, including published alphas.
    if not release.draft:
        return True
    manifest = read_manifest(release.body)
    if manifest is None or manifest.commit != commit:
        return False
    for name in ASSET_NAMES:
        assets = [asset for asset in release.assets if asset.name == name]
        if name not in manifest.assets or len(assets) != 1 or not asset_matches(assets[0], manifest.assets[name]):
            return False
    return True


def validate_archives(artifacts: dict[str, Path], tag: str, commit: str) -> dict[str, Fingerprint]:
    if set(artifacts) != set(ASSET_NAMES):
        raise ValueError("All three platform archives are required")
    return {name: validate_archive(name, path, tag, commit) for name, path in artifacts.items()}


def validate_archive(name: str, path: Path, tag: str, commit: str) -> Fingerprint:
    """One platform archive's build stamps, each built cleanly from ``tag``'s version at ``commit``; its
    size and digest. (A PR's builds check theirs alone, ``--check``: A39.1.)"""
    with zipfile.ZipFile(path) as archive:
        entries = [item for item in archive.infolist() if item.filename.endswith("/helab/_build_info.json")]
        # The macOS zip keeps the app's symlinks: since the cython kernel ships, PyInstaller makes
        # Contents/Frameworks/helab a folder whose data files link to Contents/Resources. A link's
        # entry holds its target's path, which must be another stamp here; the files are checked.
        links = [item for item in entries if stat.S_ISLNK(item.external_attr >> 16)]
        stamps = [item for item in entries if item not in links]
        if not stamps:
            raise ValueError(f"{name} has no packaged build stamp")
        names = set(archive.namelist())
        for link in links:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(link.filename),
                                                       archive.read(link).decode()))
            if target not in names or not target.endswith("/helab/_build_info.json"):
                raise ValueError(f"{name}'s build stamp {link.filename} links outside the stamps")
        for stamp in stamps:
            data = _object(json.loads(archive.read(stamp)))
            if data.get("version") != tag.removeprefix("v") or data.get("commit") != commit or data.get("dirty") is not False:
                raise ValueError(f"{name} was not built cleanly from the release version/commit")
    with path.open("rb") as stream:
        digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    return Fingerprint(path.stat().st_size, digest)


class ReleaseAPI(Protocol):
    def get_release(self, tag: str) -> Draft | None: ...
    def get_release_by_id(self, release_id: int, tag: str) -> Draft | None: ...
    def verify_tag(self, tag: str, commit: str) -> None: ...
    def create(self, tag: str, commit: str, prerelease: bool, body: str) -> Draft: ...
    def save_body(self, release_id: int, body: str, prerelease: bool) -> None: ...
    def delete_asset(self, asset_id: int) -> None: ...
    def upload(self, release_id: int, name: str, path: Path) -> None: ...
    def release_tag(self, release_id: int) -> str: ...  # Raises once the release is published.
    def set_tag(self, release_id: int, tag: str, commit: str) -> None: ...


def _guard(api: ReleaseAPI, tag: str, commit: str, release_id: int) -> Draft:
    """The draft ``release_id``, still a draft of ``tag`` at ``commit``, and still the only release of ``tag``.

    Read by its id, not from the release list: GitHub's list can leave out a draft made a moment ago, so a
    list read right after ``create`` found nothing and stopped the release with an empty draft (v0.0.8a1 on
    HeLabCore, 2026-12-17; inferred from its log, not reproduced). The list still catches a second release
    of the tag, once it shows."""
    api.verify_tag(tag, commit)
    release = api.get_release_by_id(release_id, tag)
    if release is None or release.id != release_id or not release.draft:
        raise ValueError("Draft was replaced, removed or published; refusing to modify it")
    listed = api.get_release(tag)
    if listed is not None and listed.id != release_id:
        raise ValueError("Draft was replaced, removed or published; refusing to modify it")
    manifest = read_manifest(release.body)
    if manifest is not None and manifest.commit != commit:
        raise ValueError("Draft manifest and tag commit disagree")
    return release


def publish_draft(api: ReleaseAPI, tag: str, commit: str, prerelease: bool,
                  artifacts: dict[str, Path], body: str | Callable[[], str]) -> None:
    """Create the draft (with ``body``, called only then: a draft resumed keeps its own notes) or resume it,
    and upload what its manifest doesn't already hold, verified."""
    fingerprints = validate_archives(artifacts, tag, commit)
    api.verify_tag(tag, commit)
    release = api.get_release(tag)
    if release is not None and not release.draft:
        return
    if release is None:
        text = body() if callable(body) else body
        release = api.create(tag, commit, prerelease, manifest_body(text, Manifest(commit, fingerprints)))
    for name in ASSET_NAMES:
        release = _guard(api, tag, commit, release.id)
        manifest = read_manifest(release.body)
        existing = [asset for asset in release.assets if asset.name == name]
        if manifest is not None and name in manifest.assets and len(existing) == 1 and asset_matches(existing[0], manifest.assets[name]):
            continue  # Preserve verified assets from an earlier attempt, even after a rebuild.
        entries = {} if manifest is None else dict(manifest.assets)
        entries[name] = fingerprints[name]
        api.save_body(release.id, manifest_body(release.body, Manifest(commit, entries)), prerelease)
        for asset in existing:
            _guard(api, tag, commit, release.id)
            api.delete_asset(asset.id)
        _guard(api, tag, commit, release.id)
        api.upload(release.id, name, artifacts[name])
        verified = _guard(api, tag, commit, release.id)
        if not any(asset.name == name and asset_matches(asset, fingerprints[name]) for asset in verified.assets):
            raise ValueError(f"Uploaded {name} did not match its expected size/digest")
    if not release_complete(_guard(api, tag, commit, release.id), commit):
        raise ValueError("Draft upload remains incomplete")
    settle_tag(api, tag, commit, release.id)


def settle_tag(api: ReleaseAPI, tag: str, commit: str, release_id: int) -> None:
    """Leave the finished draft on ``tag``, so publishing it releases ``tag``.

    GitHub can keep a draft as "untagged-<hash>" rather than on its tag. Published like that, GitHub makes a new
    tag of that name at the target commit and the release is on it: v0.0.9a1 (HeLabCore, published 2026-12-18)
    became a release of tag ``untagged-64c267f920f907c1d5be``, so the update check (``parse_releases`` reads
    tags as versions) skipped it and no manual was deployed. Read by its id, the draft is put back on ``tag``
    once; if it still isn't, the job stops before anyone publishes it. Each read refuses a release published
    meanwhile, so a published release's tag is never changed."""
    current = api.release_tag(release_id)
    if current == tag:
        return
    print(f"::warning::The draft is on tag {current!r}, not {tag}; putting it back on {tag}.", file=sys.stderr)
    api.set_tag(release_id, tag, commit)
    current = api.release_tag(release_id)
    if current != tag:
        raise ValueError(f"The draft stayed on tag {current!r}, not {tag}: before publishing it, edit the release "
                         f"on GitHub and choose the existing tag {tag}")


def _release_of(data: dict[str, object], tag: str) -> bool:
    """Whether a release as GitHub lists it is ``tag``'s: by its tag, or a draft listed as "untagged-…" by its name."""
    if data.get("tag_name") == tag:
        return True
    return (data.get("draft") is True and str(data.get("tag_name", "")).startswith("untagged-")
            and data.get("name") == release_name(tag))


class GitHubReleases:
    """GitHub CLI handles archive uploads; API/read failures never mean missing release."""

    def __init__(self, repository: str, drafts: Iterable[object] = ()) -> None:
        """``drafts``: the draft releases as a token that can write lists them, for a caller whose own can't
        (GitHub leaves drafts out of its list then): ``helab.release``, from CI's main-drafts job."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Expected owner/repository")
        self.repository = repository
        self.drafts = {_integer(data.get("id")): data for data in map(_object, drafts)}

    def _request(self, method: str, endpoint: str, payload: dict[str, object] | None = None,
                 file: Path | None = None) -> object:
        command = ["gh", "api", "--method", method, endpoint]
        if payload is not None:
            command += ["--input", "-"]
        if file is not None:
            command += ["--input", str(file), "--header", "Content-Type: application/zip"]
        response = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                                  text=True, capture_output=True, check=True, timeout=300)
        return json.loads(response.stdout) if response.stdout.strip() else None

    def _pages(self, endpoint: str) -> list[object]:
        entries: list[object] = []
        page = 1
        while True:
            result = self._request("GET", f"{endpoint}?per_page=100&page={page}")
            if not isinstance(result, list):
                raise ValueError("Expected paginated API list")
            entries.extend(result)
            if len(result) < 100:
                return entries
            page += 1

    def _draft(self, value: object) -> Draft:
        data = _object(value)
        release_id = _integer(data.get("id"))
        draft = data.get("draft")
        if not isinstance(draft, bool):
            raise ValueError("Missing release draft state")
        assets: list[Asset] = []
        given = self.drafts.get(release_id) if draft else None  # (Whose files this token can't list either.)
        entries = given.get("assets") if given is not None else self._pages(
            f"repos/{self.repository}/releases/{release_id}/assets")
        if not isinstance(entries, list):
            raise ValueError("Missing release assets")
        for entry in entries:
            item = _object(entry)
            digest = item.get("digest")
            if digest is not None and not isinstance(digest, str):
                raise ValueError("Invalid asset digest")
            assets.append(Asset(_integer(item.get("id")), _string(item.get("name")),
                                _integer(item.get("size")), _string(item.get("state")), digest))
        return Draft(release_id, draft, _string(data.get("body") or ""), tuple(assets))

    def get_release(self, tag: str) -> Draft | None:
        # Listing with push-capable authentication includes drafts; by-tag lookup
        # is documented for published releases and must not be used as an absence test.
        # GitHub lists a draft under "untagged-<hash>" rather than its tag (v0.0.5a1 and
        # v0.0.6a1 stopped right after creating theirs), so a draft also matches by its name.
        # One listed by both is as listed here, later: published in between, it is no draft any more.
        listed = [_object(item) for item in self._pages(f"repos/{self.repository}/releases")]
        ids = {item.get("id") for item in listed}
        matches = [item for item in [*listed, *(self.drafts[key] for key in self.drafts if key not in ids)]
                   if _release_of(item, tag)]
        if len(matches) > 1:
            raise ValueError("Multiple releases use this tag; resolve them manually")
        return self._draft(matches[0]) if matches else None

    def get_release_by_id(self, release_id: int, tag: str) -> Draft | None:
        """Release ``release_id`` read directly (not from the list, which can lag behind a new draft), or None
        when GitHub answers 404 or it is no longer a release of ``tag``. Any other failure is raised."""
        try:
            data = _object(self._request("GET", f"repos/{self.repository}/releases/{release_id}"))
        except subprocess.CalledProcessError as exc:
            if "HTTP 404" in (exc.stderr or ""):
                return None
            raise
        if not _release_of(data, tag):
            return None
        return self._draft(data)

    def verify_tag(self, tag: str, commit: str) -> None:
        data = _object(self._request("GET", f"repos/{self.repository}/git/ref/tags/{quote(tag, safe='')}"))
        obj = _object(data.get("object"))
        for _ in range(8):
            if obj.get("type") == "commit":
                if obj.get("sha") != commit:
                    raise ValueError("Remote tag points to another commit")
                return
            if obj.get("type") != "tag":
                break
            data = _object(self._request("GET", f"repos/{self.repository}/git/tags/{_string(obj.get('sha'))}"))
            obj = _object(data.get("object"))
        raise ValueError("Release tag does not resolve to a commit")

    def create(self, tag: str, commit: str, prerelease: bool, body: str) -> Draft:
        return self._draft(self._request("POST", f"repos/{self.repository}/releases", {
            "tag_name": tag, "target_commitish": commit, "draft": True,
            "prerelease": prerelease, "name": release_name(tag), "body": body,
        }))

    def generated_notes(self, tag: str, commit: str, previous: str | None) -> str:
        """GitHub's generated notes for ``tag`` since ``previous`` (``POST /releases/generate-notes``,
        which changes nothing)."""
        payload: dict[str, object] = {"tag_name": tag, "target_commitish": commit}
        if previous is not None:
            payload["previous_tag_name"] = previous
        return _string(_object(self._request("POST", f"repos/{self.repository}/releases/generate-notes",
                                             payload)).get("body") or "")

    def full_release_tags(self) -> list[str]:
        """The tags of this repository's published full releases: neither drafts nor marked pre-release."""
        tags = []
        for item in self._pages(f"repos/{self.repository}/releases"):
            data = _object(item)
            if data.get("draft") is False and data.get("prerelease") is False:
                tags.append(_string(data.get("tag_name")))
        return tags

    def save_body(self, release_id: int, body: str, prerelease: bool) -> None:
        self._request("PATCH", f"repos/{self.repository}/releases/{release_id}",
                      {"body": body, "prerelease": prerelease})

    def delete_asset(self, asset_id: int) -> None:
        self._request("DELETE", f"repos/{self.repository}/releases/assets/{asset_id}")

    def release_tag(self, release_id: int) -> str:
        """The tag draft ``release_id`` is on, as GitHub reads it by its id; raises once it is published."""
        data = _object(self._request("GET", f"repos/{self.repository}/releases/{release_id}"))
        if data.get("draft") is not True:
            raise ValueError("Draft was published; refusing to change its tag")
        return _string(data.get("tag_name"))

    def set_tag(self, release_id: int, tag: str, commit: str) -> None:
        self._request("PATCH", f"repos/{self.repository}/releases/{release_id}",
                      {"tag_name": tag, "target_commitish": commit})

    def upload(self, release_id: int, name: str, path: Path) -> None:
        endpoint = f"https://uploads.github.com/repos/{self.repository}/releases/{release_id}/assets?name={quote(name, safe='')}"
        self._request("POST", endpoint, file=path)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository")
    parser.add_argument("--tag")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--prerelease", choices=["true", "false"], default="true")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--server-url", help="the GitHub server's URL (github.server_url), for the notes' links")
    parser.add_argument("--run-url", help="this workflow run's page, for the notes")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--check", type=Path, metavar="ARCHIVE",
                        help="check one platform archive's build stamps against --commit and this checkout's "
                        "version, with no tag or draft (each build's own check, before any release)")
    args = parser.parse_args(argv)
    if args.check is not None:
        from helab._version import __version__
        validate_archive(args.check.name, args.check, f"v{__version__}", args.commit)
        print(f"{args.check.name}: built cleanly from {__version__} at {args.commit}")
        return
    if not args.tag or args.artifacts is None:
        parser.error("--tag and --artifacts are required (or --check ARCHIVE)")
    artifacts = {name: args.artifacts / name for name in ASSET_NAMES}
    if args.validate_only:
        validate_archives(artifacts, args.tag, args.commit)
    else:
        if not args.repository or not args.server_url or not args.run_url:
            parser.error("--repository, --server-url and --run-url are required when uploading")
        api = GitHubReleases(args.repository)

        def body() -> str:
            # The draft matters more than its notes: neither a failing git nor GitHub's notes stops it (the tag is
            # pushed by now, so a failure here would stop every rerun the same way).
            try:
                history = tags_in_history(Path(__file__).resolve().parent.parent, args.commit)
            except (subprocess.SubprocessError, OSError) as exc:
                print(f"::warning::The tags in {args.commit}'s history are unavailable ({exc}); the notes compare "
                      "with no previous tag.", file=sys.stderr)
                history = []
            # Compared with the previous published full release; if the releases can't be listed, with the newest
            # lower v-tag in the history (the draft matters more than its notes).
            try:
                previous = previous_release(args.tag, history, api.full_release_tags())
            except (subprocess.SubprocessError, ValueError, OSError) as exc:
                print(f"::warning::The published releases are unavailable ({exc}); the notes compare with the newest "
                      "earlier tag instead.", file=sys.stderr)
                previous = previous_tag(args.tag, history)
            try:
                notes = api.generated_notes(args.tag, args.commit, previous)
            except (subprocess.SubprocessError, ValueError) as exc:  # The draft matters more than its notes.
                print(f"::warning::GitHub's generated notes are unavailable ({exc}); the draft has none.",
                      file=sys.stderr)
                notes = ""
            text = release_body(tag=args.tag, commit=args.commit, previous=previous, server_url=args.server_url,
                                repository=args.repository, run_url=args.run_url, notes=notes,
                                when=datetime.now(timezone.utc))
            print(f"Release body:\n{text}")
            return text

        publish_draft(api, args.tag, args.commit, args.prerelease == "true", artifacts, body)


if __name__ == "__main__":
    main()

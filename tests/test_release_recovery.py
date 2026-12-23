from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

import pytest

from helab import release as selection
from helab.build_info import checkout_build_info, read_build_info, write_build_info
from helab.release import decide_release, plan_release
from helab.release_draft import (
    ASSET_NAMES, Asset, Draft, GitHubReleases, Manifest, manifest_body, publish_draft,
    read_manifest, release_complete, validate_archives,
)

SHA = "a" * 40
LATER_SHA = "b" * 40
TAG = "v0.0.5a1"
ROOT = Path(__file__).resolve().parent.parent


def archives(root: Path, *, commit: str = SHA, dirty: bool = False, extra: str = "first") -> dict[str, Path]:
    root.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    for name in ASSET_NAMES:
        path = root / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("HeLab/_internal/helab/_build_info.json", json.dumps({
                "version": "0.0.5a1", "commit": commit, "dirty": dirty,
            }))
            archive.writestr("HeLab/payload.txt", extra)
        result[name] = path
    return result


class MemoryReleases:
    def __init__(self) -> None:
        self.release: Draft | None = None
        self.tag_sha = SHA
        self.uploads: list[str] = []
        self.deleted: list[int] = []
        self.creations = 0
        self.body_updates = 0
        self.fail_before: str | None = None
        self.fail_after: str | None = None
        self.tag_name = TAG
        self.tag_sets = 0
        self.tag_sticks = True

    def get_release(self, tag: str) -> Draft | None:
        assert tag == TAG
        return self.release

    def get_release_by_id(self, release_id: int, tag: str) -> Draft | None:
        assert tag == TAG
        return self.release if self.release is not None and self.release.id == release_id else None

    def verify_tag(self, tag: str, commit: str) -> None:
        assert tag == TAG
        if self.tag_sha != commit:
            raise ValueError("Remote tag points to another commit")

    def create(self, tag: str, commit: str, prerelease: bool, body: str) -> Draft:
        assert self.release is None and tag == TAG and commit == SHA and prerelease
        self.creations += 1
        self.release = Draft(1, True, body, ())
        return self.release

    def save_body(self, release_id: int, body: str, prerelease: bool) -> None:
        assert self.release is not None and self.release.id == release_id and self.release.draft
        self.body_updates += 1
        self.release = replace(self.release, body=body)

    def delete_asset(self, asset_id: int) -> None:
        assert self.release is not None and self.release.draft
        self.deleted.append(asset_id)
        self.release = replace(self.release, assets=tuple(a for a in self.release.assets if a.id != asset_id))

    def upload(self, release_id: int, name: str, path: Path) -> None:
        assert self.release is not None and self.release.id == release_id and self.release.draft
        if self.fail_before == name:
            raise RuntimeError("Upload failed before completion")
        self.uploads.append(name)
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        asset = Asset(100 + len(self.uploads), name, path.stat().st_size, "uploaded", digest)
        self.release = replace(self.release, assets=self.release.assets + (asset,))
        if self.fail_after == name:
            raise RuntimeError("Response lost after successful upload")

    def release_tag(self, release_id: int) -> str:
        assert self.release is not None and self.release.id == release_id
        if not self.release.draft:
            raise ValueError("Draft was published; refusing to change its tag")
        return self.tag_name

    def set_tag(self, release_id: int, tag: str, commit: str) -> None:
        assert self.release is not None and self.release.id == release_id and self.release.draft and commit == SHA
        self.tag_sets += 1
        if self.tag_sticks:
            self.tag_name = tag


@pytest.mark.parametrize("response_lost", [False, True])
def test_full_rerun_recovers_tagged_partial_draft_and_preserves_completed_assets(
    tmp_path: Path, response_lost: bool,
) -> None:
    files = archives(tmp_path / "first")
    api = MemoryReleases()
    if response_lost:
        api.fail_after = ASSET_NAMES[0]
    else:
        api.fail_before = ASSET_NAMES[1]
    with pytest.raises(RuntimeError):
        publish_draft(api, TAG, SHA, True, files, "Release notes")
    assert not release_complete(api.release, SHA)
    assert decide_release("0.0.5a1", [TAG], "refs/heads/main",
                          completed=release_complete(api.release, SHA)).should_release
    api.fail_before = api.fail_after = None
    rebuilt = archives(tmp_path / "rebuilt", extra="rebuilt with different bytes/date")
    publish_draft(api, TAG, SHA, True, rebuilt, "New workflow notes")
    assert api.creations == 1
    assert api.uploads == list(ASSET_NAMES)
    assert api.deleted == []
    assert release_complete(api.release, SHA)
    assert not decide_release("0.0.5a1", [TAG], "refs/heads/main", completed=True).should_release
    publish_draft(api, TAG, SHA, True, rebuilt, "Retry again")
    assert api.uploads == list(ASSET_NAMES)


def test_existing_tag_without_draft_is_recoverable(tmp_path: Path) -> None:
    api = MemoryReleases()
    assert decide_release("0.0.5a1", [TAG], "refs/heads/main").should_release
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.creations == 1 and release_complete(api.release, SHA)


def test_starter_or_wrong_digest_is_replaced_but_manual_assets_survive(tmp_path: Path) -> None:
    files = archives(tmp_path)
    fingerprints = validate_archives(files, TAG, SHA)
    api = MemoryReleases()
    api.release = Draft(1, True, manifest_body("Human notes", Manifest(SHA, fingerprints)), (
        Asset(1, ASSET_NAMES[0], 0, "starter", None),
        Asset(2, ASSET_NAMES[1], fingerprints[ASSET_NAMES[1]].size, "uploaded", "sha256:" + "0" * 64),
        Asset(3, "manual-notes.txt", 15, "uploaded", None),
    ))
    assert not release_complete(api.release, SHA)
    publish_draft(api, TAG, SHA, True, files, "Ignored replacement notes")
    assert api.deleted == [1, 2]
    assert api.release is not None and "Human notes" in api.release.body
    assert any(asset.name == "manual-notes.txt" for asset in api.release.assets)
    assert release_complete(api.release, SHA)


def test_legacy_incomplete_draft_is_rebuilt_from_verified_tag(tmp_path: Path) -> None:
    api = MemoryReleases()
    api.release = Draft(1, True, "Older notes without a manifest", (
        Asset(1, ASSET_NAMES[0], 99, "uploaded", None),
    ))
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.creations == 0 and api.deleted == [1]
    assert release_complete(api.release, SHA)


def test_published_release_is_not_updated_even_if_assets_are_missing(tmp_path: Path) -> None:
    api = MemoryReleases()
    original = Draft(1, False, "Published alpha", ())
    api.release = original
    assert release_complete(original, SHA)
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.release == original
    assert not api.uploads and not api.deleted and api.body_updates == 0


@pytest.mark.parametrize("wrong_tag,wrong_manifest", [(True, False), (False, True)])
def test_commit_collision_refuses_any_release_mutation(tmp_path: Path, wrong_tag: bool, wrong_manifest: bool) -> None:
    api = MemoryReleases()
    if wrong_tag:
        api.tag_sha = LATER_SHA
    if wrong_manifest:
        api.release = Draft(1, True, manifest_body("Notes", Manifest(LATER_SHA, {})), ())
    with pytest.raises(ValueError):
        publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.creations == api.body_updates == 0 and not api.uploads and not api.deleted


def add_link(archive: Path, name: str, target: str) -> None:
    """A symlink entry as ``zip -y`` stores one (the macOS zip keeps HeLab.app's links)."""
    info = zipfile.ZipInfo(name)
    info.external_attr = (0o120755 << 16)
    with zipfile.ZipFile(archive, "a") as stream:
        stream.writestr(info, target)


def test_a_stamp_linked_to_the_packaged_one_is_checked_through_it(tmp_path: Path) -> None:
    # 0.0.7a1's macOS zip (run 41110274554): Contents/Frameworks/helab/_build_info.json links to
    # Contents/Resources/helab/_build_info.json, and reading the link as JSON stopped the release.
    files = archives(tmp_path)
    add_link(files[ASSET_NAMES[0]], "HeLab/Frameworks/helab/_build_info.json", "../../_internal/helab/_build_info.json")
    assert set(validate_archives(files, TAG, SHA)) == set(ASSET_NAMES)


@pytest.mark.parametrize("target", ["../../payload.txt", "../../_internal/helab/missing/_build_info.json"])
def test_a_linked_stamp_must_lead_to_a_packaged_stamp(tmp_path: Path, target: str) -> None:
    files = archives(tmp_path)
    add_link(files[ASSET_NAMES[0]], "HeLab/Frameworks/helab/_build_info.json", target)
    with pytest.raises(ValueError, match="links outside the stamps"):
        validate_archives(files, TAG, SHA)


def test_an_archive_with_only_a_linked_stamp_has_none(tmp_path: Path) -> None:
    files = archives(tmp_path)
    only_link = tmp_path / "only-link.zip"
    with zipfile.ZipFile(only_link, "w") as archive:
        archive.writestr("HeLab/payload.txt", "first")
    add_link(only_link, "HeLab/Frameworks/helab/_build_info.json", "../../payload.txt")
    files[ASSET_NAMES[0]] = only_link
    with pytest.raises(ValueError, match="no packaged build stamp"):
        validate_archives(files, TAG, SHA)


@pytest.mark.parametrize("commit,dirty", [(LATER_SHA, False), (SHA, True)])
def test_wrong_commit_or_dirty_archives_are_rejected_before_mutation(tmp_path: Path, commit: str, dirty: bool) -> None:
    api = MemoryReleases()
    with pytest.raises(ValueError):
        publish_draft(api, TAG, SHA, True, archives(tmp_path, commit=commit, dirty=dirty), "Notes")
    assert api.creations == api.body_updates == 0 and api.uploads == []


def built(root: Path, name: str, *, version: str, commit: str = SHA, dirty: bool = False) -> Path:
    """One platform's archive as its build job zips it, its stamp saying ``version``."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("HeLab/_internal/helab/_build_info.json",
                         json.dumps({"version": version, "commit": commit, "dirty": dirty}))
    return path


@pytest.mark.parametrize("name", ASSET_NAMES)
def test_a_build_checks_its_own_archive_without_a_tag(tmp_path: Path, name: str,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """A39.1: each PR build runs ``release_draft --check`` on its archive against its build commit and the
    checkout's version: the release's stamp check, with no tag and no draft, before any merge."""
    from helab._version import __version__
    from helab.release_draft import main
    main(["--check", str(built(tmp_path, name, version=__version__)), "--commit", SHA])
    assert capsys.readouterr().out == f"{name}: built cleanly from {__version__} at {SHA}\n"
    linked = built(tmp_path / "linked", name, version=__version__)
    add_link(linked, "HeLab/Frameworks/helab/_build_info.json", "../../_internal/helab/_build_info.json")
    main(["--check", str(linked), "--commit", SHA])  # (0.0.7a1's macOS zip: a linked stamp.)
    for wrong in (built(tmp_path / "commit", name, version=__version__, commit=LATER_SHA),
                  built(tmp_path / "dirty", name, version=__version__, dirty=True),
                  built(tmp_path / "version", name, version="0.0.1")):
        with pytest.raises(ValueError, match="not built cleanly"):
            main(["--check", str(wrong), "--commit", SHA])
    add_link(linked, "HeLab/Other/helab/_build_info.json", "../../payload.txt")
    with pytest.raises(ValueError, match="links outside the stamps"):
        main(["--check", str(linked), "--commit", SHA])


def test_the_release_still_needs_its_tag_and_the_three_archives(tmp_path: Path) -> None:
    from helab.release_draft import main
    with pytest.raises(SystemExit):
        main(["--validate-only", "--commit", SHA, "--artifacts", str(tmp_path)])
    with pytest.raises(SystemExit):
        main(["--validate-only", "--commit", SHA, "--tag", TAG])
    files = archives(tmp_path)
    main(["--validate-only", "--commit", SHA, "--tag", TAG, "--artifacts", str(tmp_path)])
    files[ASSET_NAMES[1]].unlink()
    with pytest.raises(FileNotFoundError):
        main(["--validate-only", "--commit", SHA, "--tag", TAG, "--artifacts", str(tmp_path)])


def test_each_python_3_13_build_checks_its_archive_against_its_commit() -> None:
    """A39.1: the build job's step (ci-build.yml) runs the check on what it built, for every OS."""
    workflow = (ROOT / ".github" / "workflows" / "ci-build.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Check the build's stamps against its commit", 1)[1].split("\n      - name:", 1)[0]
    assert "if: inputs.python-minor == '13' && inputs.build-sha == github.sha" in step
    assert 'python -m helab.release_draft --check "$archive" --commit "$BUILD_SHA"' in step
    assert "BUILD_SHA: ${{ inputs.build-sha }}" in step
    assert workflow.index("Zip the macOS app") < workflow.index("Check the build's stamps") < workflow.index(
        "Archive build artifacts")
    assert "if: inputs.os == 'macos' && (inputs.upload || inputs.python-minor == '13')" in workflow


def test_publication_during_recovery_stops_further_writes(tmp_path: Path) -> None:
    class PublishedDuringUpload(MemoryReleases):
        def upload(self, release_id: int, name: str, path: Path) -> None:
            super().upload(release_id, name, path)
            assert self.release is not None
            self.release = replace(self.release, draft=False)
    api = PublishedDuringUpload()
    with pytest.raises(ValueError, match="published"):
        publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.uploads == [ASSET_NAMES[0]]


def test_a_new_draft_the_release_list_does_not_show_yet_is_still_filled(tmp_path: Path) -> None:
    """HeLabCore's v0.0.8a1 (2026-12-17): the draft was made, the release list read a moment later didn't
    show it, and the job stopped with an empty draft. The draft is read by its id, so a list that lags
    behind doesn't stop the upload."""
    class ListLags(MemoryReleases):
        def get_release(self, tag: str) -> Draft | None:
            assert tag == TAG
            return None
    api = ListLags()
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.creations == 1 and api.uploads == list(ASSET_NAMES)
    assert release_complete(api.release, SHA)


def test_a_second_release_of_the_tag_still_stops_the_upload(tmp_path: Path) -> None:
    class Replaced(MemoryReleases):
        def get_release(self, tag: str) -> Draft | None:
            assert tag == TAG
            return None if self.release is None else replace(self.release, id=2)
    api = Replaced()
    with pytest.raises(ValueError, match="replaced"):
        publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.uploads == []


def test_a_release_read_by_its_id_is_none_when_gone_or_another_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    api = GitHubReleases("owner/repo")
    answers: dict[str, object] = {
        "repos/owner/repo/releases/1": {"tag_name": TAG, "id": 1, "draft": True, "body": "Notes"},
        "repos/owner/repo/releases/2": {"tag_name": "v0.0.4", "id": 2, "draft": True, "body": ""},
        "repos/owner/repo/releases/3": {"tag_name": "untagged-ab12", "id": 3, "draft": True, "body": "",
                                        "name": f"Automated Release {TAG}"},
    }

    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        if endpoint.endswith("assets?per_page=100&page=1"):
            return []
        if endpoint == "repos/owner/repo/releases/404":
            raise subprocess.CalledProcessError(1, "gh api", stderr="gh: Not Found (HTTP 404)")
        if endpoint == "repos/owner/repo/releases/500":
            raise subprocess.CalledProcessError(1, "gh api", stderr="gh: Server Error (HTTP 500)")
        return answers[endpoint]
    monkeypatch.setattr(api, "_request", request)
    assert api.get_release_by_id(1, TAG) == Draft(1, True, "Notes", ())
    assert api.get_release_by_id(2, TAG) is None
    assert api.get_release_by_id(3, TAG) == Draft(3, True, "", ())
    assert api.get_release_by_id(404, TAG) is None
    with pytest.raises(subprocess.CalledProcessError):  # Only a 404 means gone.
        api.get_release_by_id(500, TAG)


def mock_git(monkeypatch: pytest.MonkeyPatch, *, version: str = "0.0.5a1", ancestor: bool = True) -> None:
    def git(root: Path, *args: str) -> str:
        if args == ("tag", "-l"):
            return TAG
        if args == ("rev-parse", "HEAD"):
            return LATER_SHA
        if args == ("rev-parse", f"refs/tags/{TAG}^{{commit}}"):
            return SHA
        if args[0] == "merge-base":
            assert args[-2:] == (SHA, LATER_SHA)
            if not ancestor:
                raise subprocess.CalledProcessError(1, "git merge-base")
            return ""
        if args == ("show", f"{SHA}:helab/_version.py"):
            return f'__version__ = "{version}"'
        raise AssertionError(args)
    monkeypatch.setattr(selection, "_git", git)


def test_later_main_push_rebuilds_tagged_sha_instead_of_uploading_new_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_git(monkeypatch)
    plan = plan_release(tmp_path, "0.0.5a1", "refs/heads/main", None)
    assert plan.decision.should_release
    assert plan.release_sha == plan.build_sha == SHA
    assert plan.build_sha != LATER_SHA
    assert plan.build_ref == f"refs/tags/{TAG}" and plan.build_branch == "detached"
    complete = plan_release(tmp_path, "0.0.5a1", "refs/heads/main", Draft(1, False, "Published", ()))
    assert not complete.decision.should_release and complete.build_sha == LATER_SHA


@pytest.mark.parametrize("version,ancestor", [("0.0.4a1", True), ("0.0.5a1", False)])
def test_tag_version_or_lineage_mismatch_blocks_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       version: str, ancestor: bool) -> None:
    mock_git(monkeypatch, version=version, ancestor=ancestor)
    with pytest.raises(ValueError):
        plan_release(tmp_path, "0.0.5a1", "refs/heads/main", None)


def test_manifest_tag_collision_is_rejected_even_for_published_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_git(monkeypatch)
    release = Draft(1, False, manifest_body("Published", Manifest(LATER_SHA, {})), ())
    with pytest.raises(ValueError, match="disagree"):
        plan_release(tmp_path, "0.0.5a1", "refs/heads/main", release)


def test_detached_pr_stamp_records_source_branch_and_merge_ref_without_replacing_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(ROOT), str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "checkout", "--quiet", "--detach", "HEAD"], check=True)
    # git's first status on a checkout just written refreshes its whole index (and on Windows meets the virus
    # scanner over every new file): past build_info's 2 s per git call on a slow runner, which then stamped
    # "unknown" (Windows CI 41481668334). Done once here, untimed, so what follows tests the stamp, not that.
    subprocess.run(["git", "-C", str(checkout), "status", "--porcelain"], check=True, capture_output=True)
    commit = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    assert checkout_build_info(checkout).branch == "detached"
    monkeypatch.delenv("HELAB_BUILD_BRANCH", raising=False)
    monkeypatch.delenv("HELAB_BUILD_REF", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_HEAD_REF", "feature/versioning")
    monkeypatch.setenv("GITHUB_REF", "refs/pull/17/merge")
    monkeypatch.setenv("GITHUB_SHA", LATER_SHA)  # Context cannot replace the actual checked-out SHA.
    path = tmp_path / "stamp.json"
    info = write_build_info(checkout, path)
    assert info.commit == commit and info.commit != LATER_SHA
    assert info.branch == "feature/versioning" and info.build_ref == "refs/pull/17/merge"
    assert read_build_info(path) == info
    monkeypatch.setenv("HELAB_BUILD_BRANCH", "detached")
    monkeypatch.setenv("HELAB_BUILD_REF", f"refs/tags/{TAG}")
    recovery = write_build_info(checkout, path)
    assert recovery.commit == commit and recovery.build_ref == f"refs/tags/{TAG}"
    assert recovery.branch == "detached"


def test_api_errors_are_not_treated_as_a_missing_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, "gh api", stderr="HTTP 403")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        GitHubReleases("owner/repo").get_release(TAG)


def test_api_lists_drafts_across_pages_and_peels_annotated_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    api = GitHubReleases("owner/repo")
    calls: list[str] = []
    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        calls.append(endpoint)
        if endpoint.endswith("releases?per_page=100&page=1"):
            return [{"tag_name": "other"}] * 100
        if endpoint.endswith("releases?per_page=100&page=2"):
            return [{"tag_name": TAG, "id": 1, "draft": True, "body": "Notes"}]
        if endpoint.endswith("assets?per_page=100&page=1"):
            return []
        if "git/ref/tags" in endpoint:
            return {"object": {"type": "tag", "sha": "annotated"}}
        if "git/tags/annotated" in endpoint:
            return {"object": {"type": "commit", "sha": SHA}}
        raise AssertionError(endpoint)
    monkeypatch.setattr(api, "_request", request)
    assert api.get_release(TAG) == Draft(1, True, "Notes", ())
    api.verify_tag(TAG, SHA)
    with pytest.raises(ValueError, match="another commit"):
        api.verify_tag(TAG, LATER_SHA)
    assert any("page=2" in call for call in calls)


def test_a_draft_listed_as_untagged_is_found_by_its_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub lists a draft as "untagged-<hash>", not its tag: v0.0.5a1's and v0.0.6a1's CI created
    their draft, failed to find it again and stopped before uploading. Another draft or a
    published release with that name isn't taken for it."""
    api = GitHubReleases("owner/repo")
    listed = [{"tag_name": "untagged-0855e2edbc65d73ef84f", "id": 7, "draft": True, "body": "Notes",
               "name": f"Automated Release {TAG}"},
              {"tag_name": "untagged-1111", "id": 8, "draft": True, "name": "Automated Release v0.0.4a"},
              {"tag_name": "v0.0.3b", "id": 9, "draft": False, "name": f"Automated Release {TAG}"}]

    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        if endpoint.endswith("releases?per_page=100&page=1"):
            return listed
        if endpoint.endswith("assets?per_page=100&page=1"):
            return []
        raise AssertionError(endpoint)
    monkeypatch.setattr(api, "_request", request)
    assert api.get_release(TAG) == Draft(7, True, "Notes", ())
    listed.append(dict(listed[0], id=10))
    with pytest.raises(ValueError, match="Multiple releases"):
        api.get_release(TAG)


def finished_draft(tmp_path: Path) -> dict[str, object]:
    """v0.0.5a1's draft with every file uploaded, as CI's main-drafts job passes it on (listed as "untagged-…")."""
    api = MemoryReleases()
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.release is not None
    return {"id": 7, "draft": True, "tag_name": "untagged-1", "name": f"Automated Release {TAG}",
            "body": api.release.body, "assets": [asdict(asset) for asset in api.release.assets]}


def read_only(monkeypatch: pytest.MonkeyPatch, api: GitHubReleases, listed: list[dict[str, object]]) -> None:
    """``api`` with a token that only reads: GitHub lists it the published releases, and a draft's files are a 404."""
    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        assert method == "GET"
        if endpoint == "repos/owner/repo/releases?per_page=100&page=1":
            return listed
        for release in listed:
            if endpoint == f"repos/owner/repo/releases/{release['id']}/assets?per_page=100&page=1":
                return release["assets"]
        raise subprocess.CalledProcessError(1, endpoint, stderr="HTTP 404")
    monkeypatch.setattr(api, "_request", request)


def test_a_draft_given_to_a_token_that_only_reads_is_known(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = finished_draft(tmp_path)
    alone = GitHubReleases("owner/repo")
    read_only(monkeypatch, alone, [])
    assert alone.get_release(TAG) is None  # (Why the drafts are listed by a job of their own.)
    api = GitHubReleases("owner/repo", [draft])
    read_only(monkeypatch, api, [])
    release = api.get_release(TAG)
    assert release is not None and release.id == 7 and release_complete(release, SHA)
    assert api.get_release("v0.0.6") is None


def test_a_draft_published_since_it_was_listed_is_read_as_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = finished_draft(tmp_path)
    api = GitHubReleases("owner/repo", [draft])
    read_only(monkeypatch, api, [{**draft, "draft": False, "tag_name": TAG}])
    release = api.get_release(TAG)
    assert release is not None and not release.draft and release.id == 7


@pytest.mark.parametrize("text", [None, "", "null", "{}"])
def test_no_list_of_drafts_is_an_error_not_no_drafts(text: str | None) -> None:
    with pytest.raises(ValueError, match="no list of main's draft releases"):
        selection.given_drafts(text)
    assert selection.given_drafts("[]") == []


@pytest.mark.parametrize("complete", [True, False])
def test_the_selection_on_main_reads_the_drafts_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           complete: bool) -> None:
    """``python -m helab.release`` as get-version runs it on main, its token reading only: a finished draft isn't
    built again, an unfinished one is; without the drafts it stops."""
    draft = {**finished_draft(tmp_path), **({} if complete else {"assets": []})}
    output = tmp_path / "output"
    monkeypatch.setattr(selection, "__version__", "0.0.5a1")
    monkeypatch.setattr(selection, "_git", lambda root, *arguments: {
        "tag": TAG, "rev-parse": LATER_SHA if arguments[-1] == "HEAD" else SHA,
        "show": '__version__ = "0.0.5a1"', "merge-base": ""}[arguments[0]])
    monkeypatch.setattr(GitHubReleases, "_request", lambda *arguments, **options: [])
    monkeypatch.setattr("sys.argv", ["release", "--ref", "refs/heads/main", "--repository", "owner/repo",
                                     "--output", str(output)])
    monkeypatch.delenv("HELAB_DRAFT_RELEASES", raising=False)
    with pytest.raises(ValueError, match="no list"):
        selection.main()
    monkeypatch.setenv("HELAB_DRAFT_RELEASES", json.dumps([draft]))
    selection.main()
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["should_release"] == ("false" if complete else "true")
    assert values["build_sha"] == (LATER_SHA if complete else SHA)


def test_only_the_release_job_and_the_draft_list_can_write() -> None:
    """Least privilege: the workflow's jobs read, but the release job and main-drafts, which runs one API call and
    nothing else: no checkout, no package, no other action."""
    workflow = (ROOT / ".github" / "workflows" / "dev-cicd.yml").read_text(encoding="utf-8")
    top, jobs = workflow.split("\njobs:\n", 1)
    assert "\npermissions:\n  contents: read\n" in top and "write" not in top.split("\npermissions:\n", 1)[1]
    named = {match[1]: body for body in re.split(r"\n(?=  [a-z-]+:\n)", "\n" + jobs)
             if (match := re.match(r"\s*([a-z-]+):\n", body))}
    assert {name for name, body in named.items() if re.search(r"^ +[a-z-]+: write\b", body, re.MULTILINE)} == {
        "main-drafts", "release"}
    drafts = named["main-drafts"]
    assert "uses:" not in drafts and "pip" not in drafts.replace("pipefail", "") and drafts.count("- name:") == 1
    assert "if: github.ref == 'refs/heads/main'" in drafts and "shell: bash" in drafts
    assert "needs: main-drafts" in named["get-version"]
    assert "HELAB_DRAFT_RELEASES: ${{ needs.main-drafts.outputs.drafts }}" in named["get-version"]


def test_duplicate_or_missing_digest_assets_do_not_count_as_complete(tmp_path: Path) -> None:
    api = MemoryReleases()
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.release is not None
    snapshot = api.release
    assert read_manifest(snapshot.body) is not None
    duplicate = replace(snapshot, assets=snapshot.assets + (replace(snapshot.assets[0], id=500, state="starter"),))
    assert not release_complete(duplicate, SHA)
    missing_digest = replace(snapshot, assets=(replace(snapshot.assets[0], digest=None),) + snapshot.assets[1:])
    assert not release_complete(missing_digest, SHA)


# A59.1: a new draft's notes link their tag, the previous release's and this run's page.
HISTORY = ["CI-CD-everything-passed", "reverted-cicd", "v.0.0.1i", "v0.0.1", "v0.0.1b", "v0.0.1x", "v0.0.2e",
           "v0.0.3", "v0.0.3b", "v0.0.5a1", "v0.0.6a1", "v0.0.8a1"]
GITHUB_NOTES = ("## What's Changed\n* HeLab 0.0.7a1: the TXY converter by @someone in https://github.com/o/r/pull/10\n"
                "* HeLab 0.0.8a1: caching v2 by @someone in https://github.com/o/r/pull/11\n\n\n"
                "**Full Changelog**: https://github.com/o/r/compare/v0.0.6a1...v0.0.8a1")


@pytest.mark.parametrize(("tag", "previous"), [
    ("v0.0.8a1", "v0.0.6a1"),  # No v0.0.7a1: its release job failed before tagging it.
    ("v0.0.6a1", "v0.0.5a1"),
    ("v0.0.5a1", "v0.0.3"),
    ("v0.0.3", "v0.0.3b"),  # 0.0.3b is 0.0.3's beta, before it.
    ("v0.0.3b", "v0.0.1"),  # v0.0.2e and v0.0.1x aren't PEP 440 versions.
    ("v0.0.9a1", "v0.0.8a1"),  # Not yet tagged itself.
    ("v0.0.9", "v0.0.8a1"),
])
def test_the_previous_tag_is_the_newest_lower_version_in_the_history(tag: str, previous: str) -> None:
    from helab.release_draft import previous_tag
    assert previous_tag(tag, HISTORY) == previous


def test_a_first_release_or_a_history_of_other_tags_has_no_previous_tag() -> None:
    from helab.release_draft import previous_tag
    assert previous_tag("v0.0.1", HISTORY) == "v0.0.1b"
    assert previous_tag("v0.0.1b", HISTORY) is None
    assert previous_tag("v0.0.5a1", ["CI-CD-everything-passed", "v.0.0.1i", "v0.0.1x", "v0.0.6a1"]) is None
    with pytest.raises(ValueError, match="Not a release tag"):
        previous_tag("v.0.0.1i", HISTORY)


def test_only_tags_in_the_commits_history_are_candidates(tmp_path: Path) -> None:
    """A tag on a branch never merged (a release job that tagged and failed) isn't the previous one."""
    from helab.release_draft import previous_tag, tags_in_history

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(tmp_path), "-c", "user.name=Test", "-c",
                                        "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                                        "-c", "tag.gpgsign=false", *args], text=True).strip()
    git("init", "-q", "-b", "main")
    for tag in ("v0.0.5a1", "v0.0.6a1", "CI-CD-everything-passed"):
        git("commit", "-q", "--allow-empty", "-m", tag)
        git("tag", tag)
    git("checkout", "-q", "-b", "side")
    git("commit", "-q", "--allow-empty", "-m", "v0.0.7a1")
    git("tag", "v0.0.7a1")
    git("checkout", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "v0.0.8a1")
    git("tag", "v0.0.8a1")
    history = tags_in_history(tmp_path, git("rev-parse", "HEAD"))
    assert "v0.0.7a1" not in history and "v0.0.8a1" in history
    assert previous_tag("v0.0.8a1", history) == "v0.0.6a1"


def test_the_notes_link_the_tag_the_changes_since_the_previous_tag_and_the_run() -> None:
    from datetime import datetime, timezone

    from helab.release_draft import release_body
    body = release_body(tag="v0.0.8a1", commit=SHA, previous="v0.0.6a1", server_url="https://github.com/",
                        repository="o/r", run_url="https://github.com/o/r/actions/runs/41746737106",
                        notes=GITHUB_NOTES, when=datetime(2026, 11, 4, 11, 47, tzinfo=timezone.utc))
    assert body.startswith("## Release [v0.0.8a1](https://github.com/o/r/tree/v0.0.8a1)\n")
    assert "**Date:** 2026-11-04 11:47 UTC" in body
    assert f"**Commit:** [{SHA}](https://github.com/o/r/commit/{SHA})" in body
    assert "**Workflow Run:** [View Details](https://github.com/o/r/actions/runs/41746737106)" in body
    assert "api.github.com" not in body
    assert "## What's Changed\n* HeLab 0.0.7a1" in body and "pull/11" in body
    assert body.count("Full Changelog") == 1  # GitHub's own line gives way to ours, at the end.
    assert body.rstrip().endswith("**Full Changelog**: https://github.com/o/r/compare/v0.0.6a1...v0.0.8a1")
    assert body.index("What's Changed") < body.index("### Build Artifacts")


def test_notes_without_a_previous_tag_or_generated_notes_still_link_the_tags_commits() -> None:
    from datetime import datetime, timezone

    from helab.release_draft import release_body
    body = release_body(tag="v0.0.1", commit=SHA, previous=None, server_url="https://github.com", repository="o/r",
                        run_url="https://github.com/o/r/actions/runs/1", notes="",
                        when=datetime(2026, 11, 4, tzinfo=timezone.utc))
    assert body.rstrip().endswith("**Full Changelog**: https://github.com/o/r/commits/v0.0.1")
    assert "\n\n\n" not in body
    marked = release_body(tag="v0.0.1", commit=SHA, previous=None, server_url="https://github.com",
                          repository="o/r", run_url="r", notes=manifest_body("Notes", Manifest(SHA, {})),
                          when=datetime(2026, 11, 4, tzinfo=timezone.utc))
    assert read_manifest(marked) is None  # Only manifest_body adds the manifest, once.


class NotedReleases(MemoryReleases):
    """MemoryReleases as main makes GitHubReleases, with GitHub's generated notes."""
    notes: str | Exception = GITHUB_NOTES
    released: list[str] | Exception = ["v0.0.3b"]  # Its published full releases' tags.
    made: list["NotedReleases"] = []
    asked: list[tuple[str, str, str | None]] = []

    def __init__(self, repository: str) -> None:
        super().__init__()
        assert repository == "o/r"
        NotedReleases.made.append(self)

    def full_release_tags(self) -> list[str]:
        if isinstance(self.released, Exception):
            raise self.released
        return list(self.released)

    def generated_notes(self, tag: str, commit: str, previous: str | None) -> str:
        NotedReleases.asked.append((tag, commit, previous))
        if isinstance(self.notes, Exception):
            raise self.notes
        return self.notes


def run_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, notes: str | Exception,
             git_fails: Exception | None = None, history: tuple[str, ...] = ("v0.0.3b", "v0.0.5a1", "CI"),
             released: list[str] | Exception | None = None) -> NotedReleases:
    from helab import release_draft

    def tags_in_history(root: Path, commit: str) -> list[str]:
        if git_fails is not None:
            raise git_fails
        return list(history)
    monkeypatch.setattr(NotedReleases, "notes", notes)
    if released is not None:
        monkeypatch.setattr(NotedReleases, "released", released)
    monkeypatch.setattr(NotedReleases, "made", [])
    monkeypatch.setattr(NotedReleases, "asked", [])
    monkeypatch.setattr(release_draft, "GitHubReleases", NotedReleases)
    monkeypatch.setattr(release_draft, "tags_in_history", tags_in_history)
    archives(tmp_path)
    release_draft.main(["--repository", "o/r", "--tag", TAG, "--commit", SHA, "--artifacts", str(tmp_path),
                        "--server-url", "https://github.com", "--run-url", "https://github.com/o/r/actions/runs/7"])
    [api] = NotedReleases.made
    return api


def test_a_new_draft_gets_githubs_notes_since_the_previous_tag(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    api = run_main(monkeypatch, tmp_path, GITHUB_NOTES)
    assert NotedReleases.asked == [(TAG, SHA, "v0.0.3b")]
    assert api.release is not None and api.creations == 1
    assert "## What's Changed" in api.release.body and "actions/runs/7" in api.release.body
    assert "compare/v0.0.3b...v0.0.5a1" in api.release.body
    assert read_manifest(api.release.body) is not None  # The manifest marker is kept, after the notes.
    assert api.release.body.index("Full Changelog") < api.release.body.index("helab-release-manifest")


def test_a_draft_is_made_without_githubs_notes_when_they_are_unavailable(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    api = run_main(monkeypatch, tmp_path, subprocess.CalledProcessError(1, "gh api", stderr="HTTP 502"))
    assert api.release is not None and api.creations == 1 and len(api.uploads) == len(ASSET_NAMES)
    assert "What's Changed" not in api.release.body and "compare/v0.0.3b...v0.0.5a1" in api.release.body
    assert "::warning::GitHub's generated notes are unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("failure", [subprocess.CalledProcessError(128, "git tag --merged", stderr="fatal: bad object"),
                                     FileNotFoundError(2, "No such file or directory: 'git'")])
def test_a_draft_is_made_when_the_tags_history_is_unavailable(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: Exception) -> None:
    """The tag is pushed before the notes are built: a failing ``git tag --merged`` must not stop the draft (every
    rerun would fail the same way). The notes then compare with no previous tag; GitHub's are still asked for."""
    api = run_main(monkeypatch, tmp_path, GITHUB_NOTES, git_fails=failure)
    assert api.release is not None and api.creations == 1 and len(api.uploads) == len(ASSET_NAMES)
    assert NotedReleases.asked == [(TAG, SHA, None)]
    assert f"**Full Changelog**: https://github.com/o/r/commits/{TAG}" in api.release.body
    assert read_manifest(api.release.body) is not None
    assert "::warning::The tags in" in capsys.readouterr().err


# Tony (2026-11-04): the notes compare with the previous published full GitHub release (an alpha published as one
# counts), in the commit's history and of a lower version.

@pytest.mark.parametrize(("tag", "released", "previous"), [
    ("v0.0.9", ["v0.0.8a1", "v0.0.6a1", "v0.0.3b"], "v0.0.8a1"),  # An alpha published as a full release counts.
    ("v0.0.8a1", ["v0.0.8a1", "v0.0.3b", "v0.0.3"], "v0.0.3"),  # v0.0.6a1, v0.0.5a1: not full releases.
    ("v0.0.6a1", ["v0.0.8a1", "v0.0.3b"], "v0.0.3b"),  # A higher version isn't earlier.
    ("v0.0.9", ["v0.0.8b1", "v0.0.10"], None),  # Not in the history; or higher.
    ("v0.0.9", [], None),
])
def test_the_notes_compare_with_the_previous_full_release_in_the_history(
        tag: str, released: list[str], previous: str | None) -> None:
    from helab.release_draft import previous_release
    assert previous_release(tag, HISTORY, released) == previous


def test_only_published_full_releases_are_listed_as_previous(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drafts and releases marked pre-release on GitHub are skipped, across pages; an alpha published as a full
    release is listed."""
    api = GitHubReleases("owner/repo")
    first = [{"tag_name": "v0.0.8a1", "draft": False, "prerelease": False}] + [
        {"tag_name": f"untagged-{n}", "draft": True, "prerelease": True} for n in range(99)]
    second = [{"tag_name": "v0.0.6a1", "draft": False, "prerelease": True},
              {"tag_name": "v0.0.9", "draft": True, "prerelease": False},
              {"tag_name": "v0.0.3b", "draft": False, "prerelease": False}]

    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        assert method == "GET"
        if endpoint.endswith("releases?per_page=100&page=1"):
            return first
        if endpoint.endswith("releases?per_page=100&page=2"):
            return second
        raise AssertionError(endpoint)
    monkeypatch.setattr(api, "_request", request)
    assert api.full_release_tags() == ["v0.0.8a1", "v0.0.3b"]


LONG_HISTORY = ("v0.0.1", "v0.0.3", "v0.0.3b", "v0.0.4a1", "v0.0.5a1", "CI-CD-everything-passed")


def test_a_new_draft_compares_with_the_previous_full_release(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """v0.0.3 and v0.0.4a1 are newer, but not published full releases: the notes compare with v0.0.3b."""
    api = run_main(monkeypatch, tmp_path, GITHUB_NOTES, history=LONG_HISTORY, released=["v0.0.1", "v0.0.3b"])
    assert NotedReleases.asked == [(TAG, SHA, "v0.0.3b")]
    assert api.release is not None and "compare/v0.0.3b...v0.0.5a1" in api.release.body


def test_unlisted_releases_fall_back_to_the_newest_earlier_tag(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    api = run_main(monkeypatch, tmp_path, GITHUB_NOTES, history=LONG_HISTORY,
                   released=subprocess.CalledProcessError(1, "gh api", stderr="HTTP 502"))
    assert NotedReleases.asked == [(TAG, SHA, "v0.0.4a1")]
    assert api.release is not None and api.creations == 1 and "compare/v0.0.4a1...v0.0.5a1" in api.release.body
    assert "::warning::The published releases are unavailable" in capsys.readouterr().err


def test_with_neither_releases_nor_history_the_draft_has_no_previous_tag(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    api = run_main(monkeypatch, tmp_path, GITHUB_NOTES, git_fails=FileNotFoundError(2, "git"),
                   released=ValueError("Expected paginated API list"))
    assert NotedReleases.asked == [(TAG, SHA, None)] and api.release is not None and api.creations == 1
    assert f"**Full Changelog**: https://github.com/o/r/commits/{TAG}" in api.release.body
    err = capsys.readouterr().err
    assert "::warning::The tags in" in err and "::warning::The published releases are unavailable" in err


@pytest.mark.parametrize("draft", [True, False])
def test_a_resumed_or_published_release_keeps_its_notes_and_asks_for_none(tmp_path: Path, draft: bool) -> None:
    api = MemoryReleases()
    api.release = Draft(1, draft, "Tony's edited notes", ())
    asked: list[str] = []

    def body() -> str:
        asked.append("asked")
        return "New notes"
    publish_draft(api, TAG, SHA, True, archives(tmp_path), body)
    assert not asked and api.release is not None and "Tony's edited notes" in api.release.body
    assert api.creations == 0 and api.body_updates == (len(ASSET_NAMES) if draft else 0)


def test_the_release_job_passes_the_run_page_from_the_server_url() -> None:
    workflow = (ROOT / ".github" / "workflows" / "dev-cicd.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  release:\n", 1)[1]
    assert "github.event.repository.url" not in job and "--body" not in job
    step = job.split("- name: Create or resume the draft and its verified assets", 1)[1]
    assert "RUN_URL: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}" in step
    assert '--server-url "$SERVER_URL" --run-url "$RUN_URL"' in step
    assert job.index("""pip install "$(grep -E '^packaging==' requirements.lock)\"""") < job.index("python -m helab.release_draft")
    assert "fetch-depth: 0" in job  # tags_in_history needs the tags and history.


def test_a_finished_draft_on_its_tag_is_left_alone(tmp_path: Path) -> None:
    api = MemoryReleases()
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.tag_sets == 0 and api.tag_name == TAG


def test_a_draft_left_untagged_is_put_back_on_its_tag(tmp_path: Path) -> None:
    """Published as "untagged-<hash>", a draft becomes a release of a new tag of that name (v0.0.9a1,
    2026-12-18), which the update check can't read as a version: the finished draft is put back on its tag."""
    api = MemoryReleases()
    api.tag_name = "untagged-64c267f920f907c1d5be"
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.tag_sets == 1 and api.tag_name == TAG


def test_a_draft_that_stays_untagged_stops_the_job_before_anyone_publishes_it(tmp_path: Path) -> None:
    api = MemoryReleases()
    api.tag_name = "untagged-64c267f920f907c1d5be"
    api.tag_sticks = False
    with pytest.raises(ValueError, match="choose the existing tag v0.0.5a1"):
        publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.release is not None and release_complete(api.release, SHA)


def test_a_published_release_is_never_moved_to_another_tag(tmp_path: Path) -> None:
    api = MemoryReleases()
    api.release = Draft(1, False, manifest_body("Notes", Manifest(SHA, {})), ())
    api.tag_name = "untagged-64c267f920f907c1d5be"
    publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.tag_sets == 0


def test_the_api_reads_and_sets_a_releases_tag_by_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    api = GitHubReleases("owner/repo")
    calls: list[tuple[str, str, object]] = []
    draft = True

    def request(method: str, endpoint: str, payload: dict[str, object] | None = None,
                file: Path | None = None) -> object:
        calls.append((method, endpoint, payload))
        return {"tag_name": "untagged-1", "id": 7, "draft": draft} if method == "GET" else {}
    monkeypatch.setattr(api, "_request", request)
    assert api.release_tag(7) == "untagged-1"
    api.set_tag(7, TAG, SHA)
    assert calls == [("GET", "repos/owner/repo/releases/7", None),
                     ("PATCH", "repos/owner/repo/releases/7", {"tag_name": TAG, "target_commitish": SHA})]
    draft = False
    with pytest.raises(ValueError, match="published"):
        api.release_tag(7)


def test_a_draft_published_just_before_its_tag_is_settled_is_left_alone(tmp_path: Path) -> None:
    """Published between the last upload's check and the tag read: its tag is not changed."""
    class PublishedAtTheEnd(MemoryReleases):
        def release_tag(self, release_id: int) -> str:
            assert self.release is not None
            self.release = replace(self.release, draft=False)
            return super().release_tag(release_id)
    api = PublishedAtTheEnd()
    api.tag_name = "untagged-64c267f920f907c1d5be"
    with pytest.raises(ValueError, match="published"):
        publish_draft(api, TAG, SHA, True, archives(tmp_path), "Notes")
    assert api.tag_sets == 0


def test_ci_can_be_run_by_hand_with_every_test_and_build_but_never_releases() -> None:
    """Actions › CI CD › Run workflow (Tony, 2026-12-18): the compatibility Pythons run as for a PR, and only a
    push to main reaches the release job."""
    workflow = (ROOT / ".github" / "workflows" / "dev-cicd.yml").read_text(encoding="utf-8")
    on = "\n" + workflow.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert "\n  push:" in on and "\n  pull_request:" in on and "\n  workflow_dispatch:" in on
    assert workflow.count("enabled: ${{ github.event_name != 'push' }}") == 2
    assert "github.event_name == 'pull_request' }}" not in workflow.replace("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", "")
    release = workflow.split("\n  release:\n", 1)[1].split("runs-on:", 1)[0]
    assert "github.event_name == 'push' &&" in release

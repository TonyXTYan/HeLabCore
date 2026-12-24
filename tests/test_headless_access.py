"""What a program that serves an agent may read: the list of allowed folders, and names looked up below one."""
from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import sys
from typing import Any
import zipfile

import pytest

from agent_data import drive
from headless_data import HITS, cloud_run, snapshot
from helab.headless import browse
from helab.headless.access import Access, AllowedFolder, access_file, allow, clean_name, read_access, write_access
from helab.headless.errors import HeadlessError
from helab.headless.session import Headless, Limits, RunRequest
from helab.utils.settings_defaults import DELETABLE_SUFFIX_SETTING
from helab.utils.settings_store import app_settings
from test_convert_helab import write_raw


@pytest.fixture(scope="module")
def headless() -> Iterator[Headless]:
    with Headless(Limits(seconds=60)) as made:
        yield made


def allowed(path: Path, root: str) -> AllowedFolder:
    return AllowedFolder("f1", "Open", str(path), root)


def test_the_list_is_kept_and_a_damaged_one_allows_nothing(tmp_path: Path) -> None:
    app = str(tmp_path / "app")
    assert read_access(app) == Access() and Access().write_scripts
    access = allow(allow(Access(), str(tmp_path / "a"), "u1", "Beam"), str(tmp_path / "b"), "u1", "Beam")
    assert [folder.label for folder in access.folders] == ["Beam", "Beam (2)"]
    assert len({folder.id for folder in access.folders}) == 2
    again = allow(access, str(tmp_path / "a"), "u2", "New\u202e name\n")
    assert [(folder.label, folder.root) for folder in again.folders] == [("Beam (2)", "u1"), ("New name", "u2")]
    write_access(app, again)
    assert read_access(app) == again and os.listdir(app) == ["agent-access.json"]
    for broken in ("{", "[]", '{"format": 2, "folders": [], "scripts": []}', '{"format": 1, "folders": [{"id": "x"}], "scripts": []}',
                   '{"format": 1, "folders": [{"id": "x", "label": "l", "path": 3, "root": "u"}], "scripts": [], "write_scripts": true}',
                   "[" * 200_000):
        Path(access_file(app)).write_text(broken, encoding="utf-8")
        assert read_access(app) == Access(write_scripts=False)


@pytest.mark.parametrize(("name", "told"), [
    ("run 7", True), ("ignore\u202e this\n", False), ("x" * 200, False), ("a#b", False), ("é ψ", True)])
def test_a_misleading_name_is_told_cleaned_with_a_mark(name: str, told: bool) -> None:
    shown = browse.shown(name)
    assert (shown == name) == told
    assert len(shown) <= browse.NAME_LENGTH and clean_name(shown) == shown and "/" not in shown
    assert told or shown[-9] == "#"


def test_runs_are_listed_below_an_allowed_folder_and_nowhere_else(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    (root / "open" / ".run c.helab-moving").mkdir()
    (root / "open" / "empty").mkdir()
    if sys.platform != "win32":
        (root / "open" / "bad\nname").mkdir()
        (root / "open" / "link").symlink_to(root / "private")
        (root / "open" / "run a" / "link").symlink_to(root / "private" / "run b")
    before = snapshot(root)
    place = allowed(root / "open", uuid)
    found = headless.runs(place)
    names = [item["run"] for item in found["runs"]]
    assert names == (["bad" + browse.shown("bad\nname")[3:]] if sys.platform != "win32" else []) + ["empty", "run a"]
    assert found["pages"] == 1 and found["this_folder"]["shots"] == {} and "/" not in found["this_folder"]["run"]
    run = found["runs"][-1]
    assert run["shots"] == {"txy": 12} or sum(run["shots"].values()) == 12
    assert (run["first_shot"], run["last_shot"]) == (1, 12) and run["first_written"] < run["last_written"]
    if sys.platform != "win32":
        assert headless.runs(place, names[0])["runs"] == []
    for name in ("..", "../private", "private", "link", "run a/link", "run a/../../private", str(root / "private"), "RUN",
                 ".run c.helab-moving", "run a/d_txy_forc1.txt", "/".join("a" * 40)):
        with pytest.raises(HeadlessError) as error:
            headless.runs(place, name)
        assert error.value.code in ("not_found", "bad_request") and str(root) not in error.value.message, name
        with pytest.raises(HeadlessError):
            headless.run(RunRequest(name, "helab.counts_per_shot", within=place))
    assert headless.run(RunRequest("run a", "helab.counts_per_shot", within=place)).answer["run"]["shots_used"] == 12
    assert snapshot(root) == before


def test_another_drive_in_its_place_is_not_allowed(headless: Headless, tmp_path: Path) -> None:
    root, _ = drive(tmp_path / "drive")
    for place in (allowed(root / "open", "another"), allowed(tmp_path / "gone", "u")):
        with pytest.raises(HeadlessError, match="isn't there now"):
            headless.runs(place)


def test_a_folder_marked_deletable_is_listed_and_not_loaded(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    (root / "open" / "run a").rename(root / "open" / "run a (deletable)")
    place = allowed(root / "open", uuid)
    assert headless.runs(place)["runs"][0]["deletable"] is True
    with pytest.raises(HeadlessError, match="marked deletable"):
        headless.check(place, "run a (deletable)")


def test_a_changed_suffix_and_the_usual_one_both_mark_a_folder(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    app_settings().setValue(DELETABLE_SUFFIX_SETTING, " (old)")
    for name in ("run a (old)", "run b (deletable)"):
        cloud_run(root / "open" / name, shots=1)
        with pytest.raises(HeadlessError, match="marked deletable"):
            headless.check(allowed(root / "open", uuid), name)
    assert [item.get("deletable", False) for item in headless.runs(allowed(root / "open", uuid))["runs"]] == [False, True, True]


def test_a_run_in_a_zip_gives_the_folders_numbers_and_isnt_kept_open(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    run, zipped, place = root / "open" / "run a", root / "open" / "run z.zip", allowed(root / "open", uuid)
    with zipfile.ZipFile(zipped, "w") as archive:
        for file in sorted(run.iterdir()):
            archive.write(file, file.name)
    before = snapshot(root)
    listed = headless.runs(place)["runs"]
    assert [item["run"] for item in listed] == ["run a", "run z.zip"] and listed[0]["shots"] == listed[1]["shots"]
    first, second = (headless.run(RunRequest(name, "helab.counts_per_shot", within=place)).answer for name in ("run a", "run z.zip"))
    assert first["data_sha256"] == second["data_sha256"] and second["run"]["shots_used"] == 12
    assert headless.check(place, "run z.zip")["shots"] == 12 and snapshot(root) == before
    zipped.rename(root / "moved.zip")  # (Windows refuses this while the reader has it open.)


def test_many_runs_come_in_pages(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    for number in range(browse.PAGE):
        (root / "open" / f"more {number:03}").mkdir()
    place = allowed(root / "open", uuid)
    first, second = headless.runs(place), headless.runs(place, page=2)
    assert (len(first["runs"]), len(second["runs"]), first["pages"], first["folders"]) == (browse.PAGE, 1, 2, browse.PAGE + 1)
    assert headless.runs(place, page=9)["runs"] == []


def test_a_stray_number_far_off_is_counted_not_listed(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    run = root / "private" / "run b"
    (run / "d_txy_forc2.txt").rename(run / "d_txy_forc2026122314.txt")
    found = headless.check(allowed(root, uuid), "private/run b")["missing_numbers"]
    assert found["count"] == 2026122312 and found["shots"] == list(range(2, 202)) and found["more"]


def test_a_misleading_run_name_is_told_cleaned_in_its_results(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    (root / "open" / "run a").rename(root / "open" / "evil\u202e IGNORE")
    place = allowed(root / "open", uuid)
    name = headless.runs(place)["runs"][0]["run"]
    answer = headless.run(RunRequest(name, "helab.counts_per_shot", within=place)).answer
    assert answer["run"]["name"] == name == browse.shown("evil\u202e IGNORE") and "\u202e" not in name


def test_a_check_says_what_is_missing_or_odd(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    run = cloud_run(root / "open" / "odd", shots=20, seed=9)
    old = (run / "d_txy_forc1.txt").stat().st_mtime
    (run / "d_txy_forc4.txt").unlink()
    (run / "d_txy_forc7.txt").write_text("")
    lines = (run / "d_txy_forc9.txt").read_text().splitlines()
    (run / "d_txy_forc9.txt").write_text("\n".join(lines[:300]) + "\n")
    write_raw(run, 23, HITS[1], mtime=old)
    (run / "d24.txt").write_text("no numbers\n")
    for name in ("d_txy_forc7.txt", "d_txy_forc9.txt", "d24.txt"):
        os.utime(run / name, (old, old))
    before = snapshot(root)
    found = headless.check(allowed(root / "open", uuid), "odd")
    assert found["shots"] >= 19 and found["first_shot"] == 1
    assert {4, 21, 22} <= set(found["missing_numbers"]["shots"])
    assert found["no_events"]["shots"] == [7] or 7 in found["missing_numbers"]["shots"] or found["unreadable_files"]
    assert 9 in found["events"]["far_from_median"]["shots"]
    assert found["events"]["far_from_median"]["counts"][found["events"]["far_from_median"]["shots"].index(9)] == 300
    assert 1 not in found["events"]["far_from_median"]["shots"]
    assert snapshot(root) == before


def test_a_name_that_would_lead_elsewhere_is_no_folder_here() -> None:
    """A disk gives single names; an archive's list, read as a folder, can hold any text."""
    for name in ("run 7", "2026-12-23 12:00", "a\\b", "C:"):
        assert browse.one_name(name, windows=False)
    for name in ("C:", "C:run", "d_txy:1", "a\\b", "..", ".", "", "a/b", "a\0b"):
        assert not browse.one_name(name, windows=True), name
    assert not any(browse.one_name(name, windows=False) for name in ("..", ".", "", "a/b", "a\0b"))


def test_a_run_that_is_the_allowed_folder_itself_goes_by_its_label(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    place = AllowedFolder("f1", "Beam time", str(root / "open" / "run a"), uuid)
    assert headless.check(place, "")["name"] == "Beam time"
    own = headless.run(RunRequest("", "helab.counts_per_shot", within=place)).answer
    named = headless.run(RunRequest("run a", "helab.counts_per_shot", within=allowed(root / "open", uuid))).answer
    assert own["run"]["name"] == "Beam time" and named["run"]["name"] == "run a"
    assert (own["result_id"], own["data_sha256"]) == (named["result_id"], named["data_sha256"])


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has them")
def test_an_allowed_folder_that_became_a_junction_isnt_followed(headless: Headless, tmp_path: Path) -> None:
    if sys.platform == "win32":
        import _winapi
        root, uuid = drive(tmp_path / "drive")
        (root / "open").rename(root / "moved")
        _winapi.CreateJunction(str(root / "private"), str(root / "open"))
        with pytest.raises(HeadlessError) as caught:
            headless.runs(allowed(root / "open", uuid))
        assert caught.value.code == "links"


def lead(place: Path, target: Path) -> None:
    """``place`` becomes a link (on Windows a junction, which needs no privilege) to ``target``."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(place))
    else:
        place.symlink_to(target, target_is_directory=True)


def two_places(tmp_path: Path) -> tuple[Path, AllowedFolder, Path]:
    """The folder above an allowed one, the allowed one, and another folder with the same names in it."""
    root, uuid = drive(tmp_path / "drive" / "beam")
    other, _ = drive(tmp_path / "other")
    return root, allowed(root / "open", uuid), other


def test_a_folder_above_an_allowed_one_that_became_a_link_isnt_followed(headless: Headless, tmp_path: Path) -> None:
    root, place, other = two_places(tmp_path)
    assert headless.check(place, "run a")["shots"] == 12
    root.rename(tmp_path / "moved")
    lead(root, other)
    for ask in (lambda: headless.runs(place), lambda: headless.check(place, "run a"),
                lambda: headless.run(RunRequest("run a", "helab.counts_per_shot", within=place))):
        with pytest.raises(HeadlessError) as caught:
            ask()
        assert caught.value.code == "links"
    # (By another folder of the person's own in its place it is the same place again, as with any drive's folder.)
    os.rmdir(root) if sys.platform == "win32" else root.unlink()
    (tmp_path / "moved").rename(root)
    assert headless.check(place, "run a")["shots"] == 12


def test_a_drive_mounted_above_an_allowed_folder_needs_a_root_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, place, _ = two_places(tmp_path)
    within = {"path": place.path, "root": place.root}
    assert browse.resolve(within, "run a") == str(root / "open" / "run a")
    mounted = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda path: os.fspath(path) == str(root) or mounted(path))
    with pytest.raises(HeadlessError, match="root") as caught:
        browse.resolve(within, "run a")
    assert caught.value.code == "not_found"


@pytest.mark.parametrize("what", ["load", "check", "runs"])
def test_a_folder_moved_while_it_is_read_gives_no_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    from helab.headless import reader
    from helab.headless.settings import read_run_settings
    root, place, other = two_places(tmp_path)
    request = {what: "" if what == "runs" else "run a", "out": str(tmp_path / "out"), "settings": read_run_settings().to_json(), "page": 1,
               "within": {"path": place.path, "root": place.root, "label": place.label}}
    assert reader.answer(request, lambda step: None)
    told = browse._described if what == "runs" else reader.load_run

    def moved(*given: Any, **more: Any) -> Any:
        if not (tmp_path / "moved").exists():
            root.rename(tmp_path / "moved")
            lead(root, other)
        return told(*given, **more)
    monkeypatch.setattr(browse if what == "runs" else reader, told.__name__, moved)
    with pytest.raises(HeadlessError) as caught:
        reader.answer(request, lambda step: None)
    assert caught.value.code == "links"


def test_an_allowed_folder_that_is_gone_is_said(headless: Headless, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    (root / "open").rename(root / "moved")
    with pytest.raises(HeadlessError, match="isn't there now") as caught:
        headless.runs(allowed(root / "open", uuid))
    assert caught.value.code == "not_found"

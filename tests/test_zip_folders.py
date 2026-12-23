"""A zip read as a run folder (``helab.archive.zip_read``, ``helab.io_ops.archives``): the same shots, dates and
converted TXY as the folder it was made from, whichever tool made it; damage said, never read as data; nothing
ever written into one. Archives are made here, in the tests' temp folder."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import time
from types import SimpleNamespace
from typing import Any, Callable, Iterator
import warnings
import zipfile
import zlib

import numpy as np
import pytest

from helab.archive import names
from helab.archive.manifest import FileEntry, Manifest
from helab.archive.zip_read import ArchiveError, ZipArchive
from helab.convert.profile import MATLAB_2019
from helab.io_ops import archives, infra, transfer
from helab.io_ops.browse import list_folder
from helab.io_ops.markers import create_root
from helab.io_ops.raw_fill import raw_fill
from helab.io_ops.scanning import scan
from helab.utils import txy_sources

from test_convert_helab import of, raw_bytes, run as run_convert
from test_txy_loading import first, opened, run_load, v4_options

SHOTS = (1, 2, 3)
EXACT = 1_700_000_000_123_456_700  # Between Unix's 1 s, NTFS's 100 ns and zip's own 2 s.


@pytest.fixture(autouse=True)
def closed() -> Iterator[None]:
    yield
    archives.close_all()  # (In the app each helper ends; here one process reads them all.)


def make_run(tmp_path: Path) -> Path:
    source = tmp_path / "data" / "run"
    source.mkdir(parents=True)
    for shot in SHOTS:
        (source / f"d{shot}.txt").write_bytes(raw_bytes(*(10_000 * hit for hit in range(1, shot + 1))))
        (source / f"d_txy_forc{shot}.txt").write_text("".join(f"{shot}.{row},2,3\n" for row in range(50)))
        for name in (f"d{shot}.txt", f"d_txy_forc{shot}.txt"):
            os.utime(source / name, ns=(EXACT, EXACT + shot * 10**9))
    (source / "logs").mkdir()
    (source / "logs" / "run.log").write_text("ok")
    return source


def manifest_of(source: Path) -> bytes:
    files = tuple(FileEntry(path.relative_to(source).as_posix(), path.stat().st_size, path.stat().st_mtime_ns,
                            hashlib.sha256(path.read_bytes()).hexdigest())
                  for path in sorted(source.rglob("*")) if path.is_file())
    return Manifest("id", "2026-12-23T00:00:00Z", "0", "run", files, ("logs",)).to_json().encode()


def pack(source: Path, target: Path, method: int = zipfile.ZIP_DEFLATED, manifest: bool = True,
         extra: Callable[[int], bytes] = lambda mtime_ns: b"") -> Path:
    with zipfile.ZipFile(target, "w", method) as made:
        if manifest:
            made.writestr("helab-manifest.json", manifest_of(source))
        for path in sorted(source.rglob("*")):
            info = zipfile.ZipInfo.from_file(path, path.relative_to(source).as_posix())
            if path.is_file():
                info.compress_type, info.extra = method, extra(path.stat().st_mtime_ns)
                made.writestr(info, path.read_bytes())
            else:
                made.writestr(info, b"")
    old = time.time() - 600
    os.utime(target, (old, old))
    return target


def zstd_zip(source: Path, target: Path) -> Path:
    """The same with Zstandard members (zip method 93), which this Python's zipfile can't write before 3.14."""
    zstandard = pytest.importorskip("zstandard")
    pack(source, target, zipfile.ZIP_STORED)
    with zipfile.ZipFile(target) as stored:
        members = [(info, stored.read(info)) for info in stored.infolist() if not info.is_dir()]
    body, listing = b"", b""
    for info, data in members:
        packed, name = zstandard.ZstdCompressor().compress(data), info.filename.encode()
        fields = struct.pack("<HHHHIII", 0, 93, 0, 0x21, zlib.crc32(data), len(packed), len(data))
        at = len(body)
        body += b"PK\3\4" + struct.pack("<H", 63) + fields + struct.pack("<HH", len(name), 0) + name + packed
        listing += (b"PK\1\2" + struct.pack("<HH", 63, 63) + fields
                    + struct.pack("<HHHHHII", len(name), 0, 0, 0, 0, 0, at) + name)
    target.write_bytes(body + listing + b"PK\5\6" + struct.pack("<HHHHIIH", 0, 0, len(members), len(members),
                                                                 len(listing), len(body), 0))
    return target


def shots_of(events: list[dict[str, Any]]) -> dict[int, Any]:
    return {event["shot"]: np.load(event["artifact"]) for event in events if event["kind"] == "shot"}


def same_shots(one: dict[int, Any], other: dict[int, Any]) -> bool:
    return sorted(one) == sorted(other) and all(np.array_equal(one[shot], other[shot]) for shot in one)


# The same run

@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, 93])
def test_a_packed_run_loads_as_its_folder_does(tmp_path: Path, method: int) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "run.zip"
    if method == 93:
        zstd_zip(source, target)
    else:
        pack(source, target, method)
    options = v4_options(tmp_path)
    folder, packed = run_load(source, tmp_path, options), run_load(target, tmp_path, options)
    assert same_shots(shots_of(folder), shots_of(packed)) and sorted(shots_of(packed)) == list(SHOTS)
    for field in ("raw_times", "fingerprint", "signature", "problematic", "failed_files"):
        assert first(folder, "loaded")[field] == first(packed, "loaded")[field], field


def test_a_loaded_zip_is_cached_and_read_again_only_when_it_changed(tmp_path: Path) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "run.zip"
    pack(source, target)
    options = v4_options(tmp_path)
    run_load(target, tmp_path, options)
    again = first(run_load(target, tmp_path, options), "loaded")
    assert again["cached"] and again["load_counts"]["read"] == 0
    (source / "d_txy_forc2.txt").write_text("9,9,9\n")
    os.utime(source / "d_txy_forc2.txt", ns=(EXACT, EXACT + 77 * 10**9))
    pack(source, target)
    os.utime(target, (time.time() - 60, time.time() - 60))
    events = run_load(target, tmp_path, options)
    assert np.array_equal(shots_of(events)[2], [[9, 9, 9]]) and first(events, "loaded")["load_counts"]["read"] == 1


def test_a_zips_raw_files_convert_as_the_folders_do_and_never_beside(tmp_path: Path) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "run.zip"
    pack(source, target)
    before = target.read_bytes()
    found: dict[str, dict[str, bytes]] = {}
    for path in (source, target):
        temps = tmp_path / f"temps-{path.name}"
        temps.mkdir()
        request: Any = {"path": str(path), "profile": MATLAB_2019.to_dict(), "destination": "temp",
                        "beside_confirmed": path == target, "temps": str(temps), "cache": None, "seen": None,
                        "workers": 0}
        events = run_convert(path, request)
        [plan] = of(events, "convert_plan")
        assert plan["output"] == "temp"
        found[path.name] = {txy.name: txy.read_bytes() for txy in temps.rglob("d_txy_helab_*.txt")}
    assert found["run"] == found["run.zip"] and len(found["run"]) == len(SHOTS)
    assert "never writes into a zip" in plan["fallback"]
    assert target.read_bytes() == before


def test_a_zips_raw_files_convert_on_read_and_fill_the_raw_layer(tmp_path: Path) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "run.zip"
    pack(source, target)
    options = v4_options(tmp_path)
    txy = {"source": txy_sources.HELAB_ONLY, "profile_hash": MATLAB_2019.content_hash(), "profile_tag": "m19v1"}
    folder, packed = (run_load(path, tmp_path, options, txy=txy) for path in (source, target))
    assert first(packed, "loaded")["load_counts"]["helab_on_read"] == len(SHOTS)
    assert same_shots(shots_of(folder), shots_of(packed))
    events: list[dict[str, Any]] = []
    raw_fill(str(target), options, events.append)  # type: ignore[arg-type]
    assert first(events, "raw_fill_done")["saved"] == len(SHOTS)
    with opened(options, target) as store:
        assert sorted(store.raw_rows(str(target)).value or {}) == list(SHOTS)


def test_a_zip_lists_as_a_folder_and_scans_as_one(tmp_path: Path) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "Run.ZIP"
    pack(source, target)
    (tmp_path / "data" / "._Run.ZIP").write_bytes(b"macOS's companion")
    events: list[dict[str, Any]] = []
    list_folder(str(tmp_path / "data"), events.append)  # type: ignore[arg-type]
    listed = [entry["name"] for event in of(events, "entries") for entry in event["entries"]]
    assert sorted(listed) == ["Run.ZIP", "run"]
    reports = []
    for path in (source, target):
        events = []
        scan(str(path), events.append)  # type: ignore[arg-type]
        reports.append({key: first(events, "status")[key] for key in ("raw", "txy", "signature", "has_dirs", "files")})
        [inside] = of(events, "entries")[0]["entries"]
        assert inside["path"] == str(path / "logs")
    assert reports[0] == reports[1]


# Dates

def ntfs(mtime_ns: int) -> bytes:
    filetime = mtime_ns // 100 + 116_444_736_000_000_000
    return struct.pack("<HHIHHQQQ", 0x000A, 32, 0, 1, 24, filetime, filetime, filetime)


def unix(mtime_ns: int) -> bytes:
    return struct.pack("<HHBi", 0x5455, 5, 1, mtime_ns // 10**9)


@pytest.mark.parametrize("extra, unit", [(ntfs, 100), (unix, 10**9), (lambda ns: unix(ns) + ntfs(ns), 100),
                                         (lambda ns: b"\x99\x99\x04\x00abcd" + unix(ns), 10**9),
                                         (lambda ns: b"", 2 * 10**9)])
def test_dates_come_from_the_finest_field_the_zip_has(tmp_path: Path, extra: Callable[[int], bytes], unit: int) -> None:
    source = make_run(tmp_path)
    target = pack(source, tmp_path / "run.zip", manifest=False, extra=extra)
    for shot in SHOTS:
        date = infra._stat(str(target / f"d{shot}.txt"), "test").st_mtime_ns
        assert date == (EXACT + shot * 10**9) // unit * unit


def test_an_index_that_doesnt_fit_the_files_dates_none_of_them(tmp_path: Path) -> None:
    source = make_run(tmp_path)
    target = tmp_path / "run.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("helab-manifest.json", manifest_of(source).replace(b'"size": ', b'"size": 9', 1))
        made.writestr("d1.txt", b"5,1\n")
    with_bad = ZipArchive(str(target))
    assert with_bad.manifest is None and "damaged index" in with_bad.manifest_problem and "d1.txt" in with_bad.files
    with_bad.close()
    with zipfile.ZipFile(target, "w") as made:  # (A good index, of files changed since.)
        made.writestr("helab-manifest.json", manifest_of(source))
        made.writestr("d1.txt", b"5,1\n")
    changed = ZipArchive(str(target))
    assert changed.manifest is not None and changed.files["d1.txt"].mtime_ns != EXACT + 10**9
    changed.close()


@pytest.mark.skipif(shutil.which("zip") is None, reason="needs the zip tool")
def test_a_zip_of_the_folder_by_the_zip_tool(tmp_path: Path) -> None:
    source = make_run(tmp_path)
    subprocess.run(["zip", "-qr", "run.zip", "run"], cwd=source.parent, check=True)
    top = source.parent / "run.zip"
    with infra._scandir(str(top), "test") as entries:
        assert [(entry.name, infra._is_dir(entry)) for entry in entries] == [("run", True)]
    options = v4_options(tmp_path)
    folder, packed = run_load(source, tmp_path, options), run_load(top / "run", tmp_path, options)
    assert same_shots(shots_of(folder), shots_of(packed))
    assert [date for _, date in first(packed, "loaded")["raw_times"]] == [
        (EXACT + shot * 10**9) // 10**9 * 10**9 for shot in SHOTS]


# Damage and oddities

def flip(target: Path, name: str) -> None:
    """Change one stored byte of a file in the zip."""
    with zipfile.ZipFile(target) as made:
        info = made.getinfo(name)
    data = bytearray(target.read_bytes())
    data[info.header_offset + 30 + len(name) + info.compress_size // 2] ^= 0x10
    target.write_bytes(data)


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, 93])
def test_a_damaged_shot_is_said_and_the_others_load(tmp_path: Path, method: int) -> None:
    source, target = make_run(tmp_path), tmp_path / "data" / "run.zip"
    zstd_zip(source, target) if method == 93 else pack(source, target, method)
    flip(target, "d_txy_forc2.txt")
    events = run_load(target, tmp_path, v4_options(tmp_path))
    loaded = first(events, "loaded")
    assert sorted(shots_of(events)) == [1, 3] and loaded["unread_files"] == 1
    assert "d_txy_forc2.txt: ArchiveError" in loaded["unread_reason"] and "Damaged" in loaded["unread_reason"]


def test_a_zip_cut_short_or_not_one_fails_and_says_so(tmp_path: Path) -> None:
    target = pack(make_run(tmp_path), tmp_path / "run.zip")
    whole = target.read_bytes()
    for data in (whole[:len(whole) // 2], b"", b"not a zip" * 100):
        target.write_bytes(data)
        with pytest.raises(OSError, match="Not a zip HeLab can read, or cut short"):
            scan(str(target), lambda event: None)
    target.unlink()
    with pytest.raises(FileNotFoundError):
        scan(str(target), lambda event: None)


@pytest.mark.parametrize("name, linked", [("d_txy_forc4.txt", True), ("run/d4.txt", True), ("d4.txt\0x", False)])
def test_a_shot_that_is_only_named_in_the_zip_is_never_left_out_unsaid(tmp_path: Path, name: str, linked: bool) -> None:
    """A link to its file elsewhere, which a folder would show; a name that other programs read up to its zero byte."""
    target = tmp_path / "run.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("d1.txt", "5,1\n")
        info = zipfile.ZipInfo("placeholder")
        info.filename = name
        if linked:
            info.create_system, info.external_attr = 3, 0o120777 << 16
        made.writestr(info, "../elsewhere/d4.txt")
    with pytest.raises(ArchiveError, match="that shot would be missing"):
        ZipArchive(str(target))


def test_what_a_zip_may_hold_besides_a_run(tmp_path: Path) -> None:
    target = tmp_path / "run.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("d1.txt", "5,1\n")
        made.writestr("deep/er/d2.txt", "5,2\n")  # (No entries of their own for its folders.)
        made.writestr("__MACOSX/._d1.txt", "x")
        made.writestr("../outside.txt", "x")
        made.writestr(".helab-root", "{}")
        made.writestr("inner.zip", "x")
        link = zipfile.ZipInfo("link.txt")
        link.external_attr = 0o120777 << 16
        made.writestr(link, "/etc/passwd")
    with infra._scandir(str(target), "test") as entries:
        assert {entry.name: infra._is_dir(entry) for entry in entries} == {"d1.txt": False, "deep": True,
                                                                          "inner.zip": False}
    with infra._scandir(str(target / "deep" / "er"), "test") as entries:
        assert [entry.path for entry in entries] == [str(target / "deep" / "er" / "d2.txt")]
    assert infra._isdir(str(target), "test") and not infra._isdir(str(target / "nothing"), "test")
    for missing in (target / "nothing", target / ".helab-root", target / "deep" / "no"):
        with pytest.raises(FileNotFoundError):
            infra._stat(str(missing), "test")
    with pytest.raises(NotADirectoryError):
        infra._scandir(str(target / "d1.txt"), "test")
    with pytest.raises(FileNotFoundError):  # (An archive is in a data root, never one.)
        infra._read_marker(str(target), "test")


# Every kind of name Windows takes for another place, or for another file, than the one in the zip.
ESCAPES = [
    "C:", "C:/", "C:/Windows/win.ini", "c:evil.txt", "sub/C:/x.txt", "sub/D:x.txt", r"\\server\share\x.txt",
    "//server/share/x.txt", r"\\?\C:\x.txt", "//?/C:/x.txt", r"\\.\C:\x.txt", r"\\.\PhysicalDrive0", "//./COM1",
    r"\\?\UNC\server\share\x.txt", r"\??\C:\x.txt", "/etc/passwd", r"\Windows\win.ini", "../x.txt", r"..\x.txt",
    "a/../../x.txt", r"a\..\..\x.txt", "..", "../..", "... /x.txt", ".. /x.txt", ".../x.txt", " /x.txt", "a/ ", "a/...",
    "NUL", "nul.txt", "CON", "con.log.txt", "aux/x.txt", "PRN ", "COM1", "com9.txt", "COM¹", "LPT1.txt", "lpt³",
    "CONIN$", "CONOUT$", "nul .txt", "x.txt.", "x.txt ", "x.txt:stream", "x.txt::$DATA", "a|b.txt", "a?b", "a*b", "a<b>",
    'a"b', "tab\tname.txt", "new\nline.txt", "zero\0byte.txt", "sub/", "./x.txt", "a//b.txt", "plain é.txt", "console.txt",
    "com10.txt", "nullify.txt", "3 V run.txt"]


@pytest.mark.parametrize("name", ESCAPES)
def test_no_name_in_a_zip_leads_outside_it_on_windows(name: str) -> None:
    """By Windows' own path rules, on any computer: joined to the zip's path, each name kept is a place inside it, and
    still the same place once Windows has tidied the path."""
    import ntpath
    parts = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
    if not all(names.usable_part(part, True) for part in parts):
        return  # (Left out, or the zip refused: below.)
    for archive in (r"D:\data\x.zip", r"\\server\share\x.zip"):
        path = archive
        for part in parts:
            path = ntpath.join(path, part)
        assert path == "\\".join([archive, *parts]) and ntpath.normpath(path) == path
        devices = ("con", "prn", "aux", "nul", "conin$", "conout$", "com1", "com9", "com¹", "lpt1", "lpt³")
        assert all(part == part.rstrip(" .") and part.split(".")[0].rstrip().lower() not in devices for part in parts)


def test_names_that_only_look_special_are_kept() -> None:
    for name in ("console.txt", "com10.txt", "nullify.txt", "auxiliary", "3 V run.txt", ".hidden", "plain é.txt", "a.b.c"):
        assert names.usable_part(name, True) and names.usable_part(name, False)
    for name in ("3:45 notes.txt", "why?.txt", "aux.txt", "x.", "C:", "x\\y"):  # (Fine on macOS and Linux, which made them.)
        assert names.usable_part(name, False) and not names.usable_part(name, True)


@pytest.mark.parametrize("name", ESCAPES)
def test_nothing_outside_a_zip_is_listed_or_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """By this computer's own rules, whichever it is: every path a listing gives lies in the zip, also as the system tidies
    it, and listing, stat'ing and reading them all asks the system for no file but the zip."""
    target = tmp_path / "x.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("d1.txt", "inside")
        info = zipfile.ZipInfo("placeholder")
        info.filename = name  # (As stored: ``ZipInfo`` would cut it at a zero byte.)
        made.writestr(info, b"inside")
    (tmp_path / "x.txt").write_text("outside")
    infra._stat(str(tmp_path), "test")  # (What each process asks once, such as where its temp folder is, isn't counted.)
    touched: list[str] = []

    def noted(real: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Any, *args: Any, **kwargs: Any) -> Any:
            touched.append(str(path))
            return real(path, *args, **kwargs)
        return call
    seen, folders = [], [str(target)]
    with monkeypatch.context() as patch:
        for call in ("stat", "scandir", "lstat"):
            patch.setattr(os, call, noted(getattr(os, call)))
        while folders:
            with infra._scandir(folders.pop(), "test") as entries:
                listed = [(entry.path, entry.is_dir()) for entry in entries]
            for path, folder in listed:
                assert path.startswith(str(target) + os.sep) and ".." not in path.split(os.sep)
                infra._stat(path, "test")
                if folder:
                    folders.append(path)
                    continue
                with archives.SourceFile(path) as stream:
                    assert stream.read() == b"inside"
                seen.append(path)
        for asked in (name, "../x.txt", "sub/../../x.txt", "C:/x.txt"):  # (Nor does asking for one.)
            path = f"{target}{os.sep}{asked}"
            if "\0" not in asked and path not in seen and os.path.normpath(path) not in seen:
                with pytest.raises(OSError):
                    archives.SourceFile(path)
    assert str(target / "d1.txt") in seen and set(touched) <= {str(target)}
    assert all(os.path.abspath(path) == path for path in seen)


@pytest.mark.parametrize("name", ["../d5.txt", "a/../../d_txy_forc5.txt"])
def test_a_shot_under_such_a_name_is_said_never_left_out(tmp_path: Path, name: str) -> None:
    target = tmp_path / "x.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("d1.txt", "5,1\n")
        made.writestr(name, "5,2\n")
    with pytest.raises(ArchiveError, match="that shot would be missing"):
        ZipArchive(str(target))


def test_a_zip_of_the_run_folder_keeps_its_exact_dates_and_hides_its_marker(tmp_path: Path) -> None:
    """As Finder and Explorer make it: the run's folder, its index and marker included, inside the zip."""
    source = make_run(tmp_path)
    target = tmp_path / "data" / "day.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("run/helab-manifest.json", manifest_of(source))
        made.writestr("run/.helab-root", "{}")
        for path in sorted(source.glob("*.txt")):
            made.write(path, f"run/{path.name}")
    for shot in SHOTS:
        assert infra._stat(str(target / "run" / f"d{shot}.txt"), "test").st_mtime_ns == EXACT + shot * 10**9
    with infra._scandir(str(target / "run"), "test") as entries:
        assert ".helab-root" not in [entry.name for entry in entries]
    marker = str(target / "run" / ".helab-root")
    with pytest.raises(FileNotFoundError):
        infra._stat(marker, "test")
    with pytest.raises(FileNotFoundError):
        archives.SourceFile(marker)


def test_a_zip_still_being_copied_is_left_for_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helab.io_ops import fingerprints
    whole = pack(make_run(tmp_path), tmp_path / "whole.zip").read_bytes()
    target = tmp_path / "data" / "run.zip"
    target.write_bytes(whole[:len(whole) // 2])
    monkeypatch.setattr(fingerprints, "SETTLE_SECONDS", 60.0)
    events: list[Any] = []
    scan(str(target), events.append, manual=False)
    assert [event["mode"] for event in events if event["kind"] == "scan_mode"] == ["metadata", "skipped"]
    with pytest.raises(ArchiveError, match="may still be being written: try again"):
        scan(str(target), events.append)
    old = time.time() - 600
    os.utime(target, (old, old))
    with pytest.raises(ArchiveError, match="cut short"):  # (Old enough, and still not whole.)
        scan(str(target), events.append, manual=False)
    target.write_bytes(whole)
    os.utime(target, (old, old))
    events.clear()
    scan(str(target), events.append, manual=False)
    [report] = [event for event in events if "files" in event]
    assert report["files"]["txy"]["count"] == len(SHOTS)


def test_a_file_whose_name_isnt_in_its_encoding_is_said(tmp_path: Path) -> None:
    target = tmp_path / "x.zip"
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("dé.txt", "5,1\n")
    data = bytearray(target.read_bytes())
    data[data.index("dé.txt".encode()) + 1] = 0xFF  # (The name before the file itself; the zip's list stays whole.)
    target.write_bytes(data)
    archive = ZipArchive(str(target))
    with pytest.raises(ArchiveError, match="Damaged"):
        archive.open("dé.txt")
    archive.close()


def test_a_live_check_of_a_zip_is_refused_in_the_helper_too(tmp_path: Path) -> None:
    from helab.io_ops.live import live_check
    target = pack(make_run(tmp_path), tmp_path / "run.zip")
    with pytest.raises(ValueError, match="Live watches folders"):
        live_check(str(target), str(tmp_path / "out"))


def test_two_files_of_one_name_and_encrypted_ones_are_refused(tmp_path: Path) -> None:
    target = tmp_path / "run.zip"
    with warnings.catch_warnings(), zipfile.ZipFile(target, "w") as made:
        warnings.simplefilter("ignore")
        made.writestr("d1.txt", "5,1\n")
        made.writestr("d1.txt", "5,2\n")
    with pytest.raises(ArchiveError, match="two entries named d1.txt"):
        ZipArchive(str(target))
    with zipfile.ZipFile(target, "w") as made:
        made.writestr("d1.txt", "5,1\n")
    data = bytearray(target.read_bytes())
    data[data.index(b"PK\1\2") + 8] |= 1
    target.write_bytes(data)
    archive = ZipArchive(str(target))
    with pytest.raises(ArchiveError, match="encrypted"):
        archive.open("d1.txt")
    archive.close()


def test_a_real_folder_named_like_a_zip_stays_a_folder(tmp_path: Path) -> None:
    source = make_run(tmp_path)
    folder = source.rename(source.parent / "run.zip")
    assert sorted(shots_of(run_load(folder, tmp_path, v4_options(tmp_path)))) == list(SHOTS)
    pack(folder, folder / "inner.zip")
    assert infra._stat(str(folder / "inner.zip" / "d1.txt"), "test").st_mtime_ns == EXACT + 10**9


def test_paths_into_archives() -> None:
    join = os.path.join
    assert names.within(join("a", "run.zip")) == join("a", "run.zip") == names.within(join("a", "run.zip", "x", "d1.txt"))
    assert names.splits(join("a.ZIP", "b.zip", "c")) == [("a.ZIP", "b.zip/c"), (join("a.ZIP", "b.zip"), "c")]
    for ordinary in ("", "zip", join("a", "run.zipped"), join("a", "run_zip", "b"), join("a", ".zip"),
                     join("a", "._run.zip")):
        assert names.within(ordinary) == ""


# Nothing written, nothing watched

def test_no_marker_and_no_copy(tmp_path: Path) -> None:
    source = make_run(tmp_path)
    target = pack(source, tmp_path / "data" / "run.zip")
    before = target.read_bytes()
    with pytest.raises(PermissionError, match="only reads archives"):
        create_root(str(target), None, lambda event: None)
    for path in (target, target / "logs"):
        events: list[dict[str, Any]] = []
        transfer.check(str(path), str(tmp_path / "copy"), events.append)  # type: ignore[arg-type]
        assert "zip file" in events[0]["problem"]
    assert target.read_bytes() == before


def test_the_app_refuses_live_beside_a_marker_and_a_copy(tmp_path: Path) -> None:
    from helab.views import explorer_convert
    from helab.views.explorer_live import LiveController
    from helab.views.folder_copies import FolderCopies
    from helab.views.FolderExplorer import FolderExplorer
    path = str(tmp_path / "run.zip" / "sub")
    cache: Any = SimpleNamespace(offline=False, folder_copies=None, mismatched={})
    explorer: Any = SimpleNamespace(displayed_dataset=None, closed=False, model=SimpleNamespace(cache=cache))
    assert "zip" in LiveController.live_unavailable(SimpleNamespace(explorer=explorer), path)  # type: ignore[arg-type]
    assert "never writes" in explorer_convert.beside_unavailable(cache, path)
    offered, why = FolderExplorer.place_root_state(explorer, path)
    assert not offered and "zip" in why
    copies: Any = SimpleNamespace(service=SimpleNamespace(offline=False))
    assert "zip" in FolderCopies.in_use(copies, path)


def test_a_large_zstandard_file_is_read_in_blocks(tmp_path: Path) -> None:
    """Its packed bytes may be larger than memory: only blocks are held, also with two files read in turns."""
    import tracemalloc
    source = tmp_path / "run"
    source.mkdir()
    for shot in (1, 2):
        (source / f"d{shot}.txt").write_bytes(os.urandom(24 * 1024 * 1024))
    archive = ZipArchive(str(zstd_zip(source, tmp_path / "run.zip")))
    names_ = [next(name for name in archive.files if name.endswith(f"d{shot}.txt")) for shot in (1, 2)]
    digests = [hashlib.sha256(), hashlib.sha256()]
    tracemalloc.start()
    try:
        files = [archive.open(name) for name in names_]
        while blocks := [file.read(1024 * 1024) for file in files]:
            for digest, block in zip(digests, blocks):
                digest.update(block)
            if not any(blocks):
                break
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        archive.close()
    assert [digest.hexdigest() for digest in digests] == [
        hashlib.sha256((source / f"d{shot}.txt").read_bytes()).hexdigest() for shot in (1, 2)]
    assert peak < 12 * 1024 * 1024

"""What opens HeLab's zips: each program is run where it exists, so what the app says a method opens in
(``methods.Method.opens``) is what was checked. A zip that claims to open everywhere must, on every system."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from helab.archive.methods import METHODS, Compression

from test_packing import Pack

EVERYWHERE = [str(Compression.parse(method.key)) for method in METHODS.values() if method.everywhere]
ALL = [str(Compression.parse(key)) for key in METHODS]
WINDOWS, MACOS = sys.platform == "win32", sys.platform == "darwin"


def packed(tmp_path: Path, choice: str) -> tuple[Pack, Path]:
    job = Pack(tmp_path, choice)
    job.run()
    out = tmp_path / "out"
    out.mkdir()
    return job, out


def check(job: Pack, out: Path, dates: int = 0) -> None:
    """Every file's bytes, and its date to within ``dates`` seconds (0: not checked)."""
    for name in job.before:
        assert (out / name).read_bytes() == (job.source / name).read_bytes(), name
        if dates:
            assert abs((out / name).stat().st_mtime - (job.source / name).stat().st_mtime) <= dates, name
    assert (out / "empty").is_dir()


def run(*command: str) -> None:
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, f"{command[0]}: {done.stdout[-1000:]} {done.stderr[-1000:]}"


@pytest.mark.parametrize("choice", ALL)
def test_7_zip(tmp_path: Path, choice: str) -> None:
    tool = shutil.which("7z") or shutil.which("7zz") or next(
        (path for path in (r"C:\Program Files\7-Zip\7z.exe",) if os.path.exists(path)), None)
    if tool is None:
        pytest.skip("7-Zip isn't here")
    if choice.startswith("zstd"):
        about = subprocess.run([tool, "i"], capture_output=True, text=True, timeout=60).stdout
        if "zstd" not in about.lower():
            pytest.skip("this 7-Zip is from before Zstandard (24.01)")
    job, out = packed(tmp_path, choice)
    run(tool, "t", str(job.target))
    run(tool, "x", str(job.target), f"-o{out}")
    check(job, out, dates=1)


@pytest.mark.parametrize("choice", EVERYWHERE)
def test_info_zips_unzip(tmp_path: Path, choice: str) -> None:
    if shutil.which("unzip") is None:
        pytest.skip("unzip isn't here")
    job, out = packed(tmp_path, choice)
    run("unzip", "-tq", str(job.target))
    run("unzip", "-q", str(job.target), "-d", str(out))
    if not WINDOWS:  # (Its Windows builds write accented names in the console's code page.)
        check(job, out, dates=2)


@pytest.mark.skipif(not MACOS, reason="macOS's own")
@pytest.mark.parametrize("choice", EVERYWHERE)
def test_macos_ditto(tmp_path: Path, choice: str) -> None:
    job, out = packed(tmp_path, choice)
    run("/usr/bin/ditto", "-x", "-k", str(job.target), str(out))
    check(job, out, dates=2)


@pytest.mark.skipif(not WINDOWS, reason="Windows' own")
@pytest.mark.parametrize("choice", EVERYWHERE)
def test_windows_explorer(tmp_path: Path, choice: str) -> None:
    """Explorer's own zip folders, through the shell object its window uses."""
    job, out = packed(tmp_path, choice)
    script = ("$shell = New-Object -ComObject Shell.Application; "
              f"$zip = $shell.NameSpace('{job.target}'); "
              "if ($zip -eq $null) { throw 'not a zip folder' }; "
              f"$shell.NameSpace('{out}').CopyHere($zip.Items(), 0x614)")
    run("powershell", "-NoProfile", "-NonInteractive", "-Command", script)
    end = time.monotonic() + 30  # (It copies on another thread.)
    while not all((out / name).exists() for name in job.before) and time.monotonic() < end:
        time.sleep(0.2)
    check(job, out, dates=2)


@pytest.mark.skipif(not WINDOWS, reason="Windows' own")
@pytest.mark.parametrize("choice", EVERYWHERE)
def test_windows_expand_archive_and_tar(tmp_path: Path, choice: str) -> None:
    job, out = packed(tmp_path, choice)
    run("powershell", "-NoProfile", "-NonInteractive", "-Command",
        f"Expand-Archive -LiteralPath '{job.target}' -DestinationPath '{out}'")
    check(job, out)
    again = tmp_path / "tar"
    again.mkdir()
    run(os.path.join(os.environ["SystemRoot"], "System32", "tar.exe"), "-xf", str(job.target), "-C", str(again))
    for name in job.before:
        if name.isascii():
            assert (again / name).read_bytes() == (job.source / name).read_bytes()

"""Compare zip settings (``helab.io_ops.zip_benchmark``, ``helab.archive.presets``, ``helab.views.ZipBenchmark``): what is
measured, how the presets are picked, and that the run is only read and the test zips always go. The speeds
themselves are the machine's and aren't tested. Everything is in the tests' temp folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from helab.archive import methods
from helab.archive.methods import Compression
from helab.archive.presets import CANDIDATES, Measured, Presets, pick
from helab.io_ops import packing, transfer, zip_benchmark
from helab.io_ops.transfer import Found, TransferError
from helab.utils import number_format
from helab.utils.settings_defaults import (COPY_DESTINATION_SETTING, ZIP_COMPRESSION_SETTING, ZIP_PRESET_SETTING,
                                           ZIP_PRESETS_SETTING, ZIP_SCRATCH_SETTING)
from helab.utils.settings_store import app_settings
from helab.views.CopiesWindow import PackFolderDialog
from helab.views import ZipBenchmark as ZipBenchmarkViews
from helab.views.ZipBenchmark import ZipBenchmarkDialog, benchmark_of, pack_time, saved_presets, speed

from test_folder_copies import App, app, still  # noqa: F401  (The fixtures.)
from test_packing import Pack

ID = "0123456789abcdef" * 2


def request(job: Pack, **fields: Any) -> dict[str, Any]:
    return {"operation": "zip_benchmark", "action": "run", "path": str(job.source), "place": str(job.drive), "id": ID,
            "choices": ["store", "deflate:6", "zstd:3"], "sample_bytes": 10**6, **fields}


def run(job: Pack, **fields: Any) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    zip_benchmark.zip_benchmark(request(job, **fields), events.append)  # type: ignore[arg-type]
    return events


def of(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [event for event in events if event["kind"] == kind]


def test_each_choice_is_measured_and_nothing_stays(tmp_path: Path) -> None:
    job = Pack(tmp_path)
    events = run(job)
    [sample] = of(events, "zip_benchmark_sample")
    size = sum((job.source / name).stat().st_size for name in job.before)
    assert (sample["run_files"], sample["run_bytes"], sample["bytes"]) == (len(job.before), size, size)
    assert sample["cores"] == packing.threads() and sample["source_speed"] > 0
    found = {event["measured"]["compression"]: Measured(**event["measured"])
             for event in of(events, "zip_benchmark_result")}
    assert list(found) == ["store", "deflate:6", "zstd:3"]
    for item in found.values():
        assert (item.bytes, item.read_bytes) == (size, size) and item.pack_speed > 0 and item.read_speed > 0
    assert found["store"].ratio < 1 < found["deflate:6"].ratio
    # As the real pack's zip is, but for its index.
    record = job.run()
    assert 0 < record.packed_bytes - found["deflate:6"].packed < 3000
    assert of(events, "zip_benchmark_cleaned") == [{"kind": "zip_benchmark_cleaned", "place": str(job.drive), "id": ID,
                                                    "gone": True}]
    assert os.listdir(job.drive) == ["run_042.zip"]
    job.check_source()


def test_a_slow_choice_stops_early(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zip_benchmark, "PACK_SECONDS", -1.0)
    monkeypatch.setattr(zip_benchmark, "READ_SECONDS", -1.0)
    monkeypatch.setattr(packing, "threads", lambda: 1)
    [event] = of(run(Pack(tmp_path), choices=["lzma:6"]), "zip_benchmark_result")
    assert 1 <= event["measured"]["files"] <= 3 and event["measured"]["read_bytes"] <= event["measured"]["bytes"]


def test_the_sample_is_spread_through_the_run() -> None:
    files = [Found(f"d{shot}.txt", 1000, 0) for shot in range(100)]
    files += [Found(f"d_txy_forc{shot}.txt", 100, 0) for shot in range(100)]
    sample = zip_benchmark.sample_of(files, 11_000)
    raw = [int(file.name[1:-4]) for file in sample if "txy" not in file.name]
    assert 9 <= len(raw) <= 11 and len(sample) - len(raw) in (9, 10, 11) and raw[0] < 10 and raw[-1] > 80
    assert sum(file.size for file in sample) <= 11_000
    assert zip_benchmark.sample_of(files, 10**9) == files
    assert len(zip_benchmark.sample_of([Found("d1.txt", 10**12, 0)], 10)) == 1
    assert zip_benchmark.sample_of([Found("empty", 0, 0)], 10) == []


@pytest.mark.parametrize("problem", ["space", "nowhere", "inside", "zip", "empty", "fails"])
def test_what_stops_it_is_said_and_nothing_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str) -> None:
    job = Pack(tmp_path)
    fields: dict[str, Any] = {}
    if problem == "space":
        monkeypatch.setattr(shutil, "disk_usage", lambda path: type("Usage", (), {"free": 1000})())
    elif problem == "nowhere":
        fields["place"] = str(tmp_path / "no")
    elif problem == "inside":
        fields["place"] = str(job.source / "notes")
    elif problem == "zip":
        job.run()
        fields["path"] = str(job.target)
    elif problem == "empty":
        fields["path"] = str(tmp_path / "none")
        (tmp_path / "none").mkdir()
    else:
        def fail(*_: Any) -> Any:
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(zip_benchmark, "read_sample", fail)
    words = {"space": "Not enough space", "nowhere": "isn't there", "inside": "can't go inside", "zip": "already",
             "empty": "no files", "fails": "destination is full"}[problem]
    events: list[Any] = []
    with pytest.raises(TransferError, match=words):
        zip_benchmark.zip_benchmark(request(job, **fields), events.append)
    assert of(events, "zip_benchmark_cleaned")[0]["gone"]  # (Also where it never made anything: no note of it stays.)
    assert os.listdir(job.drive) == (["run_042.zip"] if problem == "zip" else [])
    job.check_source()


def test_clean_deletes_only_what_it_made(tmp_path: Path) -> None:
    scratch = Path(zip_benchmark.scratch_path(str(tmp_path), ID))
    assert zip_benchmark.clean(str(tmp_path), ID)  # (Not there: gone.)
    scratch.mkdir()
    assert zip_benchmark.clean(str(tmp_path), ID) and not scratch.exists()
    scratch.mkdir()
    (scratch / "mine.txt").write_text("x")
    assert not zip_benchmark.clean(str(tmp_path), ID) and (scratch / "mine.txt").exists()
    for name in (zip_benchmark.MARK, zip_benchmark.ZIP):
        (scratch / name).write_text("x")
    assert not zip_benchmark.clean(str(tmp_path), ID) and os.listdir(scratch) == ["mine.txt"]
    with pytest.raises(ValueError):
        zip_benchmark.clean(str(tmp_path), "../x")
    assert not zip_benchmark.clean(str(tmp_path / "unplugged"), ID)  # (Nobody can say it is gone.)


def test_test_zips_that_cant_be_deleted_are_never_said_to_be_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = Pack(tmp_path)
    real, held = os.remove, True

    def remove(path: Any, **more: Any) -> None:
        if held and os.fspath(path).endswith(zip_benchmark.ZIP):
            raise PermissionError(13, "The process cannot access the file")
        real(path, **more)
    events: list[Any] = []
    monkeypatch.setattr(os, "remove", remove)
    with pytest.raises(TransferError, match="couldn't be written or read"):  # (Its own error, not the cleaning's.)
        zip_benchmark.zip_benchmark(request(job), events.append)
    assert not of(events, "zip_benchmark_cleaned")[0]["gone"]
    held = False
    assert run(job, action="clean")[0]["gone"] and os.listdir(job.drive) == []

    def unplug(*_: Any) -> Any:
        job.drive.rename(tmp_path / "unplugged")
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(zip_benchmark, "read_sample", unplug)
    events.clear()
    with pytest.raises(TransferError):
        zip_benchmark.zip_benchmark(request(job), events.append)
    assert not of(events, "zip_benchmark_cleaned")[0]["gone"]
    (tmp_path / "unplugged").rename(job.drive)
    assert run(job, action="clean")[0]["gone"] and os.listdir(job.drive) == []


def test_any_first_part_of_the_sample_holds_every_kind() -> None:
    kinds = ["raw"] * 60 + ["txy"] * 30 + ["log"] * 10
    order = zip_benchmark.mixed(100)
    assert sorted(order) == list(range(100)) and zip_benchmark.mixed(0) == []
    for part in (10, 20, 50):
        first = [kinds[index] for index in order[:part]]
        assert abs(first.count("raw") - 0.6 * part) <= 2 and abs(first.count("txy") - 0.3 * part) <= 2
        assert first.count("log") >= part // 20


def test_a_clock_that_stands_still_measures_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = Pack(tmp_path)
    monkeypatch.setattr(time, "perf_counter", lambda: 1.0)
    assert all(found["measured"]["read_seconds"] > 0 for found in of(run(job), "zip_benchmark_result"))


def test_a_killed_helpers_test_zips_are_cleaned(tmp_path: Path) -> None:
    job = Pack(tmp_path)
    command = [sys.executable, "-m", "helab.io_helper"]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, env=env)
    assert process.stdin is not None
    process.stdin.write(json.dumps(request(job, choices=["lzma:9"] * 500)) + "\n")
    process.stdin.close()
    scratch, end = Path(zip_benchmark.scratch_path(str(job.drive), ID)), time.monotonic() + 60
    while not (scratch / zip_benchmark.ZIP).exists():
        assert process.poll() is None and time.monotonic() < end
        time.sleep(0.005)
    process.kill()
    process.wait()
    assert scratch.exists()
    [event] = run(job, action="clean")
    assert event["gone"] and os.listdir(job.drive) == []
    job.check_source()


# The presets

def item(choice: str, ratio: float, pack: float, read: float) -> Measured:
    return Measured(choice, 10, int(1e9), int(1e9 / ratio), 1000 / pack, int(1e9), 1000 / read)


NUMBERS = [item("store", 1.0, 1000, 1700), item("deflate:1", 2.46, 240, 281), item("deflate:6", 2.84, 31, 291),
           item("deflate:9", 2.841, 12, 293), item("zstd:1", 2.79, 422, 640), item("zstd:19", 3.64, 7, 652),
           item("lzma:6", 4.09, 8, 71)]


def test_the_presets_and_close_calls() -> None:
    assert pick(NUMBERS, everywhere=True) == {
        "smallest": "deflate:6",  # (9 is 0.04 % smaller and takes three times as long.)
        "fastest_pack": "deflate:1", "fastest_read": "deflate:6"}
    assert pick(NUMBERS, everywhere=False) == {
        "smallest": "lzma:6", "fastest_pack": "zstd:1", "fastest_read": "zstd:19"}  # (As quick to read, and smaller.)
    assert pick(NUMBERS[:1], everywhere=True) == {} == pick([], False)
    assert all(str(methods.Compression.parse(choice)) == choice for choice in CANDIDATES)


def test_presets_are_saved_and_a_damaged_setting_is_none() -> None:
    presets = Presets(pick(NUMBERS, False), tuple(NUMBERS), False, 1.0, "run_1", "/drive")
    assert Presets.from_json(presets.to_json()) == presets and presets.of("smallest") == NUMBERS[-1]
    for text in ("", "{}", "[]", "null", presets.to_json().replace("lzma:6", "rar:6"),
                 presets.to_json().replace('"version": 1', '"version": 2')):
        assert Presets.from_json(text) is None


def test_a_whole_runs_time() -> None:
    sample = {"run_bytes": 10**10, "source_speed": 100e6}
    assert pack_time(NUMBERS[1], sample) == pytest.approx(10**10 / 100e6 + 10**10 / 281e6)  # (The drive is slower.)
    assert pack_time(NUMBERS[2], sample) == pytest.approx(10**10 / 31e6 + 10**10 / 291e6)


# The window

def test_the_window_measures_saves_and_packing_uses_it(app: App, qtbot: QtBot) -> None:  # noqa: F811
    app_settings().setValue(COPY_DESTINATION_SETTING, str(app.drive))
    dialog = ZipBenchmarkDialog(app.copies, str(app.source))
    qtbot.addWidget(dialog)
    assert not dialog.save_button.isEnabled() and not dialog.stop_button.isEnabled()
    dialog.start_button.click()
    benchmark = benchmark_of(app.copies)
    assert benchmark.running and dialog.stop_button.isEnabled() and app_settings().value(ZIP_SCRATCH_SETTING)
    assert "already running" in benchmark.start(str(app.source), str(app.drive), 1)
    qtbot.waitUntil(lambda: not benchmark.running, timeout=60_000)
    assert not benchmark.error and [found.compression for found in benchmark.measured] == list(CANDIDATES)
    assert os.listdir(app.drive) == [] and not app_settings().value(ZIP_SCRATCH_SETTING)
    # (Its files are random bytes, which nothing makes smaller: numbers of our own instead.)
    benchmark.measured = list(NUMBERS)
    benchmark.changed.emit()
    assert dialog.tree.topLevelItemCount() == len(NUMBERS) and dialog.uses.count() == 3
    dialog.everywhere.setChecked(False)
    dialog.uses.setCurrentIndex(dialog.uses.findData("fastest_pack"))
    dialog.save_button.click()
    presets = saved_presets()
    assert presets is not None and presets.choices["fastest_pack"] == "zstd:1" and not presets.everywhere
    assert app_settings().value(ZIP_PRESET_SETTING) == "fastest_pack" and "Saved" in dialog.message.text()
    assert not dialog.save_button.isEnabled()
    dialog.everywhere.setChecked(True)  # (Another choice can be saved too.)
    assert dialog.save_button.isEnabled() and "Saved" not in dialog.message.text()
    dialog.everywhere.setChecked(False)
    dialog.save_button.click()
    dialog.uses.activated.emit(0)
    assert dialog.save_button.isEnabled()
    pack = PackFolderDialog(app.copies, str(app.source))
    qtbot.addWidget(pack)
    assert pack.preset.currentData() == "fastest_pack" and str(pack.compression()) == "zstd:1"
    assert "2.79× smaller" in pack.preset.currentText()
    pack.level.setValue(5)
    assert pack.preset.currentData() == "" and str(pack.compression()) == "zstd:5"
    pack.preset.setCurrentIndex(pack.preset.findData("smallest"))
    pack._preset_chosen()
    assert str(pack.compression()) == "lzma:6" and pack.preset.currentData() == "smallest"
    qtbot.waitUntil(pack.ok.isEnabled, timeout=30_000)
    pack.buttons.accepted.emit()
    qtbot.waitUntil(lambda: not app.copies.jobs, timeout=30_000)
    assert app.record().options["compression"] == "lzma:6" and app_settings().value(ZIP_PRESET_SETTING) == "smallest"
    assert app_settings().value(ZIP_COMPRESSION_SETTING) is None


def test_stopping_deletes_the_test_zips(app: App, qtbot: QtBot) -> None:  # noqa: F811
    (app.source / "big.txt").write_bytes(os.urandom(12_000_000))
    os.utime(app.source / "big.txt", ns=(10**18, 10**18))
    app_settings().setValue(COPY_DESTINATION_SETTING, str(app.drive))
    dialog = ZipBenchmarkDialog(app.copies, str(app.source))
    qtbot.addWidget(dialog)
    dialog.start_button.click()
    benchmark = benchmark_of(app.copies)
    qtbot.waitUntil(lambda: bool(benchmark.now), timeout=30_000)
    dialog.close()
    qtbot.waitUntil(lambda: not benchmark.running, timeout=30_000)
    qtbot.waitUntil(lambda: not app_settings().value(ZIP_SCRATCH_SETTING), timeout=30_000)
    assert os.listdir(app.drive) == []


def test_closing_pack_into_zip_stops_the_comparison_it_opened(app: App, qtbot: QtBot) -> None:  # noqa: F811
    (app.source / "big.txt").write_bytes(os.urandom(12_000_000))
    os.utime(app.source / "big.txt", ns=(10**18, 10**18))
    app_settings().setValue(COPY_DESTINATION_SETTING, str(app.drive))
    presets = Presets({"smallest": "lzma:6"}, tuple(NUMBERS), False, 1.0, "run", str(app.drive))
    app_settings().setValue(ZIP_PRESETS_SETTING, presets.to_json())
    app_settings().setValue(ZIP_PRESET_SETTING, "smallest")
    pack = PackFolderDialog(app.copies, str(app.source))
    pack.show()
    pack.set_compression(Compression.parse("zstd:5"))
    pack.compare.click()
    first = pack.findChild(ZipBenchmarkDialog)
    assert first is not None
    with qtbot.waitSignal(first.destroyed):
        first.close()
    assert str(pack.compression()) == "zstd:5" and pack.preset.currentData() == ""  # (Nothing saved: the own choice stays.)
    pack.compare.click()
    second = pack.findChild(ZipBenchmarkDialog)
    assert second is not None
    second.start_button.click()
    benchmark = benchmark_of(app.copies)
    assert benchmark.running
    pack.close()
    qtbot.waitUntil(lambda: not benchmark.running, timeout=30_000)
    qtbot.waitUntil(lambda: not app_settings().value(ZIP_SCRATCH_SETTING), timeout=30_000)
    assert len(benchmark.measured) < len(CANDIDATES) and os.listdir(app.drive) == []


@pytest.mark.parametrize("system, text, unit", [("linux", "850 MB/s", 10**6), ("win32", "811 MiB/s", 2**20)])
def test_speeds_and_the_sample_are_in_the_systems_own_disk_units(
        app: App, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, system: str, text: str, unit: int) -> None:  # noqa: F811
    monkeypatch.setattr(number_format, "PLATFORM", system)
    assert speed(850e6) == text
    dialog = ZipBenchmarkDialog(app.copies, str(app.source))
    monkeypatch.undo()
    qtbot.addWidget(dialog)
    assert dialog.unit == unit and dialog.sample_size.suffix() == f" {text.split()[1][:-2]}"


def test_test_zips_on_a_drive_that_went_away_are_deleted_once_it_is_back(app: App, qtbot: QtBot) -> None:  # noqa: F811
    benchmark = benchmark_of(app.copies)
    away = app.tmp / "usb drive"
    scratch = Path(zip_benchmark.scratch_path(str(away), ID))
    scratch.mkdir(parents=True)
    for name in (zip_benchmark.MARK, zip_benchmark.ZIP):
        (scratch / name).write_text("x")
    ZipBenchmarkViews.note_scratch([{"place": str(away), "id": ID}])
    away.rename(app.tmp / "unplugged")
    assert benchmark.start(str(app.source), str(app.drive), 1_000_000) == ""
    assert [one["id"] for one in ZipBenchmarkViews.noted_scratch()] == [ID, benchmark.task]
    qtbot.waitUntil(lambda: not benchmark.running, timeout=60_000)
    qtbot.waitUntil(lambda: [one["id"] for one in ZipBenchmarkViews.noted_scratch()] == [ID], timeout=30_000)
    (app.tmp / "unplugged").rename(away)
    qtbot.waitUntil(lambda: not any(request.operation == "zip_benchmark" for request in (
        *app.service.active, *app.service.pending, *app.service.retired)), timeout=30_000)
    benchmark.clean_leftover()
    qtbot.waitUntil(lambda: not ZipBenchmarkViews.noted_scratch(), timeout=30_000)
    assert os.listdir(away) == []


def test_it_isnt_started_where_live_is_on(still: App, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(still.copies, "in_use", lambda path: "Live is on")
    dialog = ZipBenchmarkDialog(still.copies, str(still.source))
    qtbot.addWidget(dialog)
    dialog.place.setText("somewhere")
    dialog.start_button.click()
    assert "full folder path" in dialog.message.text()
    dialog.place.setText(str(still.drive))
    dialog.start_button.click()
    assert dialog.message.text() == "Live is on." and not benchmark_of(still.copies).running

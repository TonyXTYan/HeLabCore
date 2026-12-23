"""What a cache move may delete, and when: the old folder's files go one by one, only those this move copied and whose
copy still holds the same data; anything else at the old path stays, and is named (``cache_move.cleanup`` and
``recover``). Recovery runs at a later start, so either disk may be away, another folder or disk may answer at the old
path, and the copy may have lost data since it was checked."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from typing import Any

import pytest

from helab.utils import cache_move
from helab.utils.cache_move import COPY, RENAME
from helab.utils.cache_store import CacheStore, store_root
from test_cache_move import RECORD, Crash, Setting, crash_at, make_cache, never, no_progress


def tree(folder: str) -> dict[str, bytes]:
    """Every file below ``folder`` with its contents, but the move's own marks and what SQLite makes to read (its
    index, an empty log)."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in Path(folder).rglob("*")
            if path.is_file() and not path.name.startswith(".helab-") and not path.name.endswith("-shm")
            and not (path.name.endswith("-wal") and not path.stat().st_size)}


def data_files(folder: str) -> list[Path]:
    return sorted(Path(store_root(folder), "datasets").iterdir())


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str, Setting]:
    """A cache moved to another disk and stopped once the setting named it: app folder, old and new cache folder,
    setting. The old folder is still whole."""
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved" / "caches")
    make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    setting = Setting(source)
    with pytest.raises(Crash):
        record = cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never)
        cache_move.cutover(app, record, setting.write, crash_at("setting_updated"))
    assert setting.value == target
    return app, source, target, setting


def recover(app: str, setting: Setting) -> str:
    return cache_move.recover(app, setting.read, setting.write)


def test_a_folder_that_replaced_the_old_one_is_left_alone(lab: tuple[str, str, str, Setting]) -> None:
    app, source, target, setting = lab
    shutil.rmtree(source)
    Path(source, "thesis").mkdir(parents=True)
    Path(source, "thesis", "chapter1.tex").write_text("the user's")
    message = recover(app, setting)
    assert tree(source) == {"thesis/chapter1.tex": b"the user's"} and source in message
    assert setting.value == target and cache_move.read_record(app) is None  # (Finished: it isn't tried again.)
    assert recover(app, setting) == ""


def test_another_copy_of_the_cache_at_the_old_path_is_left_alone(lab: tuple[str, str, str, Setting], tmp_path: Path) -> None:
    """Another disk under the old one's letter or name, holding a backup of the same cache: the same store id."""
    app, source, target, setting = lab
    backup = tmp_path / "backup"
    shutil.copytree(target, backup)  # (The cache as a backup would hold it, without the old folder's own mark.)
    shutil.rmtree(source)
    backup.rename(source)
    before = tree(source)
    assert source in recover(app, setting)
    assert tree(source) == before and setting.value == target


def test_files_put_in_the_old_folder_stay(lab: tuple[str, str, str, Setting]) -> None:
    app, source, target, setting = lab
    Path(source, "notes.txt").write_text("mine")
    Path(store_root(source), "datasets", "mine.npz").write_bytes(b"mine")
    changed = data_files(source)[0]
    changed.write_bytes(b"changed since")
    message = recover(app, setting)
    left = tree(source)
    assert left["notes.txt"] == b"mine" and b"changed since" in left.values()
    assert sorted(left) == sorted(["notes.txt", *(path.relative_to(source).as_posix() for path in (
        Path(store_root(source), "datasets", "mine.npz"), changed))])
    assert source in message and cache_move.read_record(app) is None


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs rights there")
def test_the_new_cache_reached_through_the_old_path_is_never_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The new disk now answers at the old path too (a drive letter or a mount point given to it, a link)."""
    app, old, new = str(tmp_path / "app"), tmp_path / "old", tmp_path / "new"
    source, target = str(old / "caches"), str(new / "caches")
    store_id = make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    setting = Setting(source)
    record = cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never)
    cache_move.cutover(app, record, setting.write)
    before = tree(target)
    shutil.rmtree(old)
    old.symlink_to(new)
    recover(app, setting)
    assert tree(target) == before
    assert cache_move.valid_at(target, store_id)


@pytest.mark.parametrize("damage", ["missing", "truncated", "zeros"])
@pytest.mark.parametrize("step", ["verified", "setting_updated"])
def test_the_old_folder_stays_whole_when_the_copy_lost_data(lab: tuple[str, str, str, Setting], damage: str, step: str) -> None:
    """Since it was checked: a power cut can leave a file with its size and without its data."""
    app, source, target, setting = lab
    record = cache_move.read_record(app)
    assert record is not None
    if step == "verified":
        setting.value = source
        cache_move.write_record(app, {**record, "step": step})
    victim = data_files(target)[1]
    size = victim.stat().st_size
    if damage == "missing":
        victim.unlink()
    else:
        victim.write_bytes(bytes(10 if damage == "truncated" else size))
    before = tree(source)
    message = recover(app, setting)
    assert tree(source) == before
    assert os.path.isdir(target) and source in message and target in message
    # Before the switch the old folder is simply still the cache; after it, HeLab may have saved to the new one.
    assert setting.value == (source if step == "verified" else target)
    assert cache_move.read_record(app) is None


def test_data_the_new_cache_dropped_itself_doesnt_hold_up_the_deletion(lab: tuple[str, str, str, Setting]) -> None:
    app, source, target, setting = lab
    with CacheStore(store_root(target)) as store:  # (In use since: one folder cleared, another saved.)
        store.remove(["datasets"], ["/data/run0"])
        store.save_dataset("/data/new", store.write_dataset_file(os.urandom(4000)), RECORD, store.start_dataset_job("/data/new"))
    assert "finished" in recover(app, setting)
    assert not os.path.exists(source) and cache_move.read_record(app) is None
    with CacheStore(store_root(target)) as store:
        assert store.read_dataset("/data/run2").value is not None


def test_a_half_deleted_old_folder_is_never_taken_back(lab: tuple[str, str, str, Setting], tmp_path: Path) -> None:
    """The deletion was cut short, and the new disk is away at the next start."""
    app, source, target, setting = lab
    data_files(source)[0].unlink()
    away = tmp_path / "unplugged"
    os.rename(target, away)
    left = tree(source)
    message = recover(app, setting)
    assert setting.value == target and target in message and tree(source).items() <= left.items()
    os.rename(away, target)  # Back again: it is the cache, with nothing lost.
    recover(app, setting)
    assert setting.value == target and all(path.exists() for path in data_files(target))


def test_the_new_folder_stays_the_cache_while_its_disk_is_away(lab: tuple[str, str, str, Setting], tmp_path: Path) -> None:
    """HeLab may have saved to it since the switch, and it is back once the disk is."""
    app, source, target, setting = lab
    away = tmp_path / "unplugged"
    os.rename(target, away)
    before = tree(source), tree(str(away))
    message = recover(app, setting)
    assert setting.value == target and (tree(source), tree(str(away))) == before
    assert target in message and source in message and "drive" in message
    os.rename(away, target)
    assert recover(app, setting) == "" and setting.value == target


def test_a_damaged_new_folder_gives_way_to_the_whole_old_one(lab: tuple[str, str, str, Setting]) -> None:
    app, source, target, setting = lab
    Path(store_root(target), "records.sqlite").write_bytes(b"not a database" * 100)
    left = tree(target)
    message = recover(app, setting)
    assert setting.value == source and cache_move.store_id_at(source)
    assert tree(target) == left and f"may still be in {target}" in message


@pytest.mark.parametrize("away", [True, False], ids=["away", "damaged"])
def test_an_unchecked_copy_is_kept_while_the_old_folder_isnt_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, away: bool) -> None:
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved" / "caches")
    make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    setting = Setting(source)
    with pytest.raises(Crash):
        cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never, crash_at("copied"))
    if away:
        os.rename(source, tmp_path / "unplugged")
    else:
        data_files(source)[0].unlink()
    copy = tree(target)
    message = recover(app, setting)
    assert tree(target) == copy and target in message


def test_a_crash_after_any_deletion_is_finished_at_the_next_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    stops = 0
    while True:
        base = tmp_path / str(stops)
        app, source, target = str(base / "app"), str(base / "caches"), str(base / "moved")
        store_id = make_cache(Path(source))
        before = tree(source)
        setting = Setting(source)
        record = cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never)
        updated = cache_move.cutover(app, record, setting.write)
        assert updated is not None
        seen = [0]

        def crash(point: str) -> None:
            seen[0] += point == "file-deleted"
            if point == "file-deleted" and seen[0] == stops + 1:
                raise Crash(point)
        try:
            cache_move.finish(app, updated, crash)
        except Crash:
            assert cache_move.valid_at(target, store_id)
            assert recover(app, setting) == f"An interrupted cache move to {target} was finished."
        else:
            break
        assert not os.path.exists(source) and tree(target) == before
        assert setting.value == target and cache_move.read_record(app) is None
        assert [name for name in os.listdir(app) if name.startswith("cache-move")] == []
        stops += 1
    assert stops == len(before)


def test_what_couldnt_be_deleted_is_tried_again_but_not_what_took_its_place(
        lab: tuple[str, str, str, Setting], monkeypatch: pytest.MonkeyPatch) -> None:
    """The record stays after a deletion that failed, for every later start: by then the path may be another folder's."""
    app, source, target, setting = lab
    held = str(data_files(source)[1])
    remove = os.remove

    def in_use(path: Any) -> None:
        if str(path) == held:
            raise PermissionError("in use")
        remove(path)
    monkeypatch.setattr(os, "remove", in_use)
    assert "couldn't be fully deleted" in recover(app, setting)
    assert list(tree(source)) == [Path(held).relative_to(source).as_posix()] and cache_move.read_record(app) is not None
    monkeypatch.undo()
    shutil.rmtree(source)
    os.makedirs(source)
    Path(source, "mine.txt").write_text("the user's")
    assert "isn't the old cache folder" in recover(app, setting)
    assert tree(source) == {"mine.txt": b"the user's"} and cache_move.read_record(app) is None


def test_every_copied_file_is_flushed_and_read_back_before_the_move_counts_as_checked(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved")
    make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    flushed: set[int] = set()
    read: list[str] = []
    fsync, sha256 = os.fsync, cache_move.sha256

    def flush(descriptor: int) -> None:
        flushed.add(os.fstat(descriptor).st_ino)
        fsync(descriptor)

    def digest(path: str) -> str:
        read.append(path)
        return sha256(path)
    monkeypatch.setattr(os, "fsync", flush)
    monkeypatch.setattr(cache_move, "sha256", digest)
    steps: list[tuple[int, int]] = []
    cache_move.move(cache_move.start(source, target, app, COPY), app, lambda done, total: steps.append((done, total)), never)
    copied = [path for path in Path(target).rglob("*") if path.is_file() and not path.name.startswith(".helab-")
              and not path.name.endswith(("-wal", "-shm"))]  # (Those two: made since, by reading.)
    assert copied and all(path.stat().st_ino in flushed for path in copied)
    assert sorted(read) == sorted(map(str, copied))
    assert [done for done, _ in steps] == sorted(done for done, _ in steps) and steps[-1][0] == steps[-1][1]


def test_a_copy_with_the_right_sizes_and_other_data_fails_verification(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved")
    store_id = make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    copy_tree = cache_move._copy_tree

    def damaged(*args: Any) -> None:
        copy_tree(*args)
        victim = data_files(args[1])[0]
        victim.write_bytes(bytes(victim.stat().st_size))
    monkeypatch.setattr(cache_move, "_copy_tree", damaged)
    record = cache_move.start(source, target, app, COPY)
    with pytest.raises(cache_move.MoveError, match="doesn't hold what was copied"):
        cache_move.move(record, app, no_progress, never)
    assert cache_move.abort(app, cache_move.read_record(app) or record) == []
    assert cache_move.valid_at(source, store_id) and not os.path.exists(target)
    assert [name for name in os.listdir(source) if name.startswith(".helab-")] == []


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs rights there")
def test_a_cache_folder_with_a_link_in_it_isnt_moved_to_another_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy would leave out what it leads to."""
    source, target = str(tmp_path / "caches"), str(tmp_path / "moved")
    make_cache(Path(source))
    (tmp_path / "bigger").mkdir()
    Path(source, "converted-txy").symlink_to(tmp_path / "bigger")
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    assert "holds a link" in cache_move.check_target(source, target)["problem"]
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: True)
    assert not cache_move.check_target(source, target)["problem"]  # (A rename takes it along.)


def test_a_list_never_names_a_file_outside_the_folder(lab: tuple[str, str, str, Setting]) -> None:
    app, _, _, _ = lab
    record = cache_move.read_record(app)
    assert record is not None and cache_move.read_files(app, record) is not None
    assert cache_move.read_files(app, {**record, "id": "another"}) is None
    for name in ("../mine.txt", "store-v4/../../mine.txt", os.path.abspath("mine.txt")):
        cache_move.write_files(app, record, {name: (1, 1, "")}, [])
        assert cache_move.read_files(app, record) is None


def without_files(app: str) -> None:
    """As a HeLab from before the list left the move."""
    for name in os.listdir(app):
        if name.startswith("cache-move.files"):
            os.remove(os.path.join(app, name))


@pytest.mark.parametrize("step", ["verified", "setting_updated"])
def test_a_move_begun_by_an_older_helab_deletes_nothing(lab: tuple[str, str, str, Setting], step: str) -> None:
    app, source, target, setting = lab
    without_files(app)
    record = cache_move.read_record(app)
    assert record is not None
    cache_move.write_record(app, {**record, "step": step})
    before = tree(source)
    message = recover(app, setting)
    assert setting.value == target and source in message
    assert tree(source) == before
    assert cache_move.read_record(app) is None and recover(app, setting) == ""


def stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str = "copied") -> tuple[str, str, str, Setting]:
    """A copy that was written and not checked: app folder, old folder (still the cache), copy, setting."""
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved" / "caches")
    make_cache(Path(source))
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    with pytest.raises(Crash):
        cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never, crash_at(point))
    return app, source, target, Setting(source)


@pytest.mark.parametrize("case", ["a backup took its place", "an older HeLab's record"])
def test_an_unchecked_copy_is_kept_unless_the_old_folder_is_known_to_be_the_same(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    app, source, target, setting = stopped(tmp_path, monkeypatch)
    if case == "an older HeLab's record":
        record = cache_move.read_record(app)
        assert record is not None
        cache_move.write_record(app, {key: value for key, value in record.items() if key != "marks"})
    else:
        for name in os.listdir(source):
            if name.startswith(".helab-move-from-"):
                os.remove(os.path.join(source, name))
    copy, old = tree(target), tree(source)
    message = recover(app, setting)
    assert (tree(target), tree(source)) == (copy, old) and target in message and setting.value == source
    assert recover(app, setting) == ""


def test_the_copy_answering_at_the_old_path_isnt_deleted_as_the_copy_of_itself(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target, setting = stopped(tmp_path, monkeypatch)
    if sys.platform == "win32":
        pytest.skip("making a link needs rights there")
    shutil.rmtree(source)
    os.symlink(target, source)
    copy = tree(target)
    recover(app, setting)
    assert tree(target) == copy


def test_what_is_left_of_an_undone_copy_is_never_taken_for_a_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target, setting = stopped(tmp_path, monkeypatch)
    held = str(data_files(target)[1])
    remove = os.remove

    def in_use(path: Any) -> None:
        if str(path) == held:
            raise PermissionError("in use")
        remove(path)
    monkeypatch.setattr(os, "remove", in_use)
    assert "couldn't be deleted" in recover(app, setting) and setting.value == source
    assert os.path.exists(held) and cache_move.store_id_at(target) is None
    monkeypatch.undo()
    assert "stays in" in recover(app, setting)  # (The next start knows it, and finishes.)
    assert not os.path.exists(target) and cache_move.store_id_at(source)


def test_an_unchecked_copy_isnt_offered_as_a_cache_unless_it_is_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target, _ = stopped(tmp_path, monkeypatch)
    cache_move.delete_record(app)
    assert cache_move.check_target(source, target, app)["problem"] == ""
    data_files(target)[0].unlink()
    assert "isn't whole" in cache_move.check_target(source, target, app)["problem"]


def test_a_deletion_that_keeps_failing_says_what_else_is_there_and_ends(
        lab: tuple[str, str, str, Setting], monkeypatch: pytest.MonkeyPatch) -> None:
    """No other move can start while the record stays."""
    app, source, _, setting = lab
    held = str(data_files(source)[1])
    Path(source, "notes.txt").write_text("mine")
    remove = os.remove

    def read_only(path: Any) -> None:
        if str(path) == held:
            raise PermissionError("read only")
        remove(path)
    monkeypatch.setattr(os, "remove", read_only)
    for _ in range(cache_move.TRIES - 1):
        message = recover(app, setting)
        assert "notes.txt" in message and "The rest is safe to delete" in message and "next time" in message
    message = recover(app, setting)
    assert "stops trying" in message and "notes.txt" in message
    assert cache_move.read_record(app) is None and Path(source, "notes.txt").read_text() == "mine"


def test_a_waiting_saves_parts_belong_to_the_copy(lab: tuple[str, str, str, Setting]) -> None:
    """A layer unit too big for the budget waits with its segment files; no other table names them."""
    app, source, target, setting = lab
    for folder in (source, target):
        part = Path(store_root(folder), "layers", "part-1.npz")
        part.parent.mkdir(exist_ok=True)
        part.write_bytes(b"part")
        with sqlite3.connect(os.path.join(store_root(folder), "records.sqlite")) as conn:
            if "parts" not in [column[1] for column in conn.execute("PRAGMA table_info(pending_saves)")]:
                conn.execute("ALTER TABLE pending_saves ADD COLUMN parts TEXT")
            conn.execute("INSERT INTO pending_saves (pending_id, path, reason, file, bytes, record, gen_datasets, epoch, "
                         "job_seq, created_at, parts) VALUES ('p', '/d', 'over_budget', 'layers/part-1.npz', 4, '{}', 0, 0, "
                         "0, 0, ?)", (json.dumps([{"file": "layers/part-1.npz", "bytes": 4}]),))
        conn.close()
    store_id = str(cache_move.store_id_at(target))
    assert cache_move.verify(target, store_id) == ""
    Path(store_root(target), "layers", "part-1.npz").unlink()
    assert "part-1.npz" in cache_move.verify(target, store_id)
    before = tree(source)
    recover(app, setting)
    assert tree(source) == before


def test_a_shifted_date_is_settled_by_the_contents(lab: tuple[str, str, str, Setting]) -> None:
    app, source, target, setting = lab
    for path in data_files(source):  # (A FAT disk's times move with the time zone.)
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 3600))
    changed = data_files(source)[0]
    contents = b"x" * changed.stat().st_size
    changed.write_bytes(contents)
    assert str(changed.relative_to(source)) in recover(app, setting)
    assert tree(source) == {changed.relative_to(source).as_posix(): contents} and setting.value == target


def test_the_systems_own_files_are_neither_copied_nor_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "moved")
    make_cache(Path(source))
    data = data_files(source)[0]
    for path in (Path(source, ".DS_Store"), data.with_name(f"._{data.name}")):
        path.write_bytes(b"system")
    monkeypatch.setattr(cache_move, "same_disk", lambda source, target: False)
    setting = Setting(source)
    record = cache_move.move(cache_move.start(source, target, app, COPY), app, no_progress, never)
    updated = cache_move.cutover(app, record, setting.write)
    assert updated is not None and cache_move.finish(app, updated) == ([], "")
    assert not os.path.exists(source)
    assert not [name for name in tree(target) if "DS_Store" in name or "._" in name]


def test_a_renamed_cache_is_found_again_once_its_drive_is_back(tmp_path: Path) -> None:
    app, source, target = str(tmp_path / "app"), str(tmp_path / "caches"), str(tmp_path / "renamed")
    store_id = make_cache(Path(source))
    setting = Setting(source)
    with pytest.raises(Crash):
        cache_move.move(cache_move.start(source, target, app, RENAME), app, no_progress, never, crash_at("renamed"))
    os.rename(target, tmp_path / "unplugged")
    message = recover(app, setting)
    assert setting.value == target and "drive" in message
    os.rename(tmp_path / "unplugged", target)
    assert recover(app, setting) == "" and cache_move.valid_at(setting.value, store_id)

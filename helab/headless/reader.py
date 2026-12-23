"""The process that reads a run: it copies the run's shots to a private temporary folder, with a record of what
they are (``run.json``), for the compute process.

Only HeLab's own code runs here, and the same code that loads a folder for the window
(``helab.io_ops.loading.load``), with the disk cache opened read only: cached shots, HeLab's own TXY and raw
files converted as they are read all come out as they do there. Nothing is saved, not even when a cached run was
last used.

    python -P -m helab.headless.reader CONFIG.json

``CONFIG.json`` (removed once read): ``temp``, its own folder, ``runs``, where the copies go, and ``sqlite``, the folders of
the databases it reads: SQLite may make a ``-shm`` file beside one, so the operating system lets it write there while
the guard inside Python doesn't. Requests: ``{"id", "load": path, "out": folder, "settings": RunSettings,
"links": bool}``, where ``load`` is a path or, with ``"within": {"path", "root"}``, a name below that allowed folder
(``helab.headless.browse``); ``{"id", "check": …}``, the same but for what is missing or odd in it; ``{"id", "runs": name,
"within", "page"}``. Answers: ``{"id", "progress": …}``, then ``{"id", "done": record}`` or ``{"id", "error": …}``.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any, Mapping

from helab.headless import barrier, lines
from helab.headless.errors import HeadlessError
from helab.headless.settings import RunSettings

RECORD = "run.json"
# What the compute process is told of the load's own record: nothing with a path in it.
KEPT = ("fingerprint", "raw_times", "signature", "source", "loaded_at", "verified", "unsettled_files", "failed_files",
        "unread_files", "problematic", "cache_reason", "txy_reader", "rows", "bytes", "files", "total_files")
KEPT_TXY = ("source", "origins", "profiles", "profile_hash", "profile_tag", "on_read", "fallback", "tab")
MESSAGES: Mapping[str, tuple[Any, str]] = {
    "TXY files are still being written": ("still_writing", "The run's files are still being written. Try again in a moment."),
    "Folder changed while loading": ("still_writing", "The run changed while it was read. Try again in a moment."),
    "No converted TXY files": ("no_data", "This folder has no TXY files, and none can be made from its raw files here."),
    "No current HeLab TXY": ("no_data", "This folder has no current HeLab TXY, and its TXY choice reads no others."),
    "No readable TXY files": ("no_data", "None of this folder's TXY files can be read."),
    "TXY files couldn't be opened": ("no_data", "This folder's TXY files can't be opened now. Try again."),
}


def listing(path: str, links: bool) -> dict[str, set[int]]:
    """The folder's shot numbers by kind of file. ``HeadlessError`` when it can't be listed, or, unless ``links``,
    when a shot's file is a link: it could stand for a file outside the folders a person allowed."""
    from helab.io_ops.infra import _scandir
    from helab.utils import file_kinds
    found: dict[str, set[int]] = {}
    linked = 0
    try:
        with _scandir(path, "headless: listing") as entries:
            for entry in entries:
                if matched := file_kinds.match(entry.name):
                    kind, shot = matched
                    found.setdefault(kind.name, set()).add(shot)
                    linked += not links and entry.is_symlink()
    except (FileNotFoundError, NotADirectoryError) as error:
        raise HeadlessError("not_found", "This run's folder isn't there. Is its drive connected?") from error
    except OSError as error:
        raise HeadlessError("not_found", f"This run's folder can't be read: {error.strerror or type(error).__name__}") from error
    if linked:
        raise HeadlessError("links", f"{linked} of this run's shot files are links to other places, which aren't followed here.")
    return found


def load_run(path: str, out: str, settings: RunSettings, links: bool, progress: Any = lambda event: None,
             name: str = "") -> dict[str, Any]:
    """Load ``path`` as the window would and leave its shots in ``out`` (``<shot>.npy``) with ``run.json``; the
    record."""
    from helab.headless.folder import read_folder
    from helab.io_ops import fingerprints
    from helab.io_ops.loading import load
    from helab.convert.profile import DetectorProfile
    from helab.utils import file_kinds, large_folder, txy_choice, txy_sources
    from helab.utils.ram_limits import RamLimits
    path = os.path.abspath(path)
    fingerprints.configure_settle(settings.settle_seconds)
    listed = listing(path, links)
    folder = read_folder(path, settings)
    keyed = bool(settings.store and folder.key)
    choices = txy_choice.TxyChoices(
        settings.txy_list, DetectorProfile.from_dict(dict(settings.profile)),
        txy_choice.by_tag(DetectorProfile.from_dict(dict(item)) for item in settings.user_profiles),
        folder.txy_list, settings.backend, bool(settings.policy))
    txy = {**txy_choice.load_options(choices, store=settings.store, temps=settings.temps, key=folder.key), "reading": True}
    limits = large_folder.limits(settings.ram_budget, settings.total_ram, RamLimits.checked(settings.ram_limits))
    events: list[dict[str, Any]] = []

    def hear(event: Any) -> None:
        if event.get("kind") == "progress":
            progress({"read": event.get("checked_files"), "files": event.get("total_files")})
        elif event.get("kind") == "heartbeat":
            progress({})  # (A long listing: it goes on.)
        else:
            events.append(dict(event))
    os.makedirs(out, exist_ok=True)
    try:
        load(path, out, hear, {"directory": settings.store, "reading": True, "policy": settings.policy} if keyed else None,
             limits=limits, txy=txy)
    except HeadlessError:
        raise
    except (OSError, ValueError) as error:
        for words, (code, message) in MESSAGES.items():
            if words in str(error):
                raise HeadlessError(code, message) from error
        text = error.strerror if isinstance(error, OSError) and error.strerror else ""
        raise HeadlessError("no_data", f"This run can't be loaded: {text or type(error).__name__}") from error
    by_kind = {str(event["kind"]): event for event in events}
    if (large := by_kind.get("too_large")) is not None:
        size = f"about {large['estimate'] / 2 ** 30:.1f} GiB"
        raise HeadlessError("too_large", f"This run would take {size} of RAM, more than HeLab loads without asking "
                                         "(Settings › Cache › RAM limits). Open it in the window instead.")
    if (missing := by_kind.get("shots_missing")) is not None:
        raise HeadlessError("no_data", f"{missing['missing_count']} shots that HeLab knows aren't in this folder any more. Open "
                                       "it in HeLab and answer its question first.")
    loaded = by_kind.get("loaded")
    if loaded is None:
        raise HeadlessError("no_data", "This run can't be loaded.")
    shots = sorted(int(event["shot"]) for event in events if event["kind"] == "shot")
    record = {name: loaded[name] for name in KEPT if name in loaded}
    made = loaded.get(txy_sources.TXY_FIELD)
    record[txy_sources.TXY_FIELD] = {name: made[name] for name in KEPT_TXY if name in made} if isinstance(made, dict) else {}
    raw = listed.get(file_kinds.RAW.name, set())
    notes = list(folder.notes)
    notes += [f"Disk cache: {event['message']}" for event in events if event["kind"] == "cache_warning"]
    # (A key of its own for each folder, for a script that tells folders apart by it. The real one holds the names of the folders
    # above the run, and no result ID uses it.)
    key = "root://" + hashlib.sha256(folder.key.encode()).hexdigest()[:16] if folder.key else ""
    found = {
        "name": name or os.path.basename(path) or path, "key": key, "shots": shots, "metadata": record,
        "constants": {"lab": dict(settings.lab_constants), "folder": folder.layer()},
        "inherited": sorted(name for name, (_, place) in folder.constants.items() if place != path),
        "raw_without_txy": sorted(raw - set(shots)), "notes": notes,
        "ram": {"budget": settings.ram_budget, "limits": dict(settings.ram_limits), "total": settings.total_ram}}
    with open(os.path.join(out, RECORD), "w", encoding="utf-8") as file:
        json.dump(found, file)
    return found


def answer(request: Mapping[str, Any], progress: Any) -> dict[str, Any]:
    """What a request asks for."""
    from helab.headless import browse
    within = request.get("within")
    settings = RunSettings.from_json(request["settings"])
    if "runs" in request:
        return browse.runs(request["within"], request["runs"], int(request["page"]), settings.deletable)
    checking = "check" in request
    asked = path = request["check"] if checking else request["load"]
    if within:
        path = browse.resolve(within, asked)
        if browse.deletable(path, settings.deletable):
            raise HeadlessError("not_found", "This folder is marked deletable: use the copy that is kept.")
    record = load_run(path, request["out"], settings,
                      bool(request.get("links")) and not within, progress,
                      (browse.shown(os.path.basename(path)) if path != within["path"] else within["label"]) if within else "")
    if within and browse.resolve(within, asked) != path:
        raise HeadlessError("not_found", browse.GONE)
    return browse.checked(record, request["out"]) if checking else record


def main(argv: list[str]) -> int:
    """The process: close in, then answer requests until the caller closes the stream."""
    requests, answers = lines.child_streams()
    with open(argv[0], encoding="utf-8") as file:
        config = json.load(file)
    os.remove(argv[0])
    barrier.private_environment(config["temp"])
    try:
        held = barrier.close_in([config["temp"], config["runs"], *config["sqlite"]], None)
        why = ""
    except barrier.BarrierUnavailable as error:
        held, why = barrier.Barrier(), str(error)
    refused: list[str] = []
    barrier.install_guard([config["temp"], config["runs"]], refused.append)
    asked = lines.messages(requests)
    # (Loaded before the first run, not in its time. A checkout's ``build_info`` asks git, which is refused here.)
    from helab.headless import browse as _browse, folder as _folder  # noqa: F401
    from helab.io_ops import archives as _archives, loading as _loading  # noqa: F401
    from helab.utils import constants as _constants  # noqa: F401
    lines.send(answers, {"ready": True, "barrier": held.system, "why": why})
    for request in asked:
        number = request["id"]
        refused.clear()
        try:
            try:
                done = answer(request, lambda step: lines.send(answers, {"id": number, "progress": step}))
            finally:
                _archives.close_all()  # (A zip kept open couldn't be moved or deleted on Windows until this process ends.)
            lines.send(answers, {"id": number, "done": done, "refused": refused})
        except HeadlessError as error:
            lines.send(answers, {"id": number, "error": error.to_json(), "refused": refused})
        except Exception as error:  # (HeLab's own mistake: its place in the code goes to the log, not its words.)
            import traceback
            traceback.print_exc()
            failure = HeadlessError("failed", f"HeLab couldn't read this run ({type(error).__name__}).")
            lines.send(answers, {"id": number, "error": failure.to_json(), "refused": refused})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""What the tools do, without the protocol: each method takes plain values and gives a ``Reply``.

It decides what an agent may reach (``helab.headless.access``, read again at every call), and hands the work to
``helab.headless``. No reply holds a path: a folder is its ID and a name below it."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, TypeVar

from helab.headless import barrier
from helab.headless.access import Access, AllowedFolder, read_access
from helab.headless.errors import HeadlessError
from helab.headless.session import Headless, Outcome, RunRequest
from helab_agent.jobs import Job, Jobs, Work
from helab_agent.pages import PagesFull, save_page
from helab_agent.replies import cut, output_page, overview
from helab_agent.scripts import EXAMPLE, AgentScripts, ScriptProblem, Version

WAIT = 45.0
DRIVE_WAIT = 2.0  # (For a look at whether a folder is there.)
T = TypeVar("T")
SHOW = ("numbers", "picture", "interactive")
AGENT = re.compile(r"agent:([^@]*)(?:@(\d{1,6}))?")
YOURS = re.compile(r"(scripts-[0-9a-f]{6}):(.+)", re.DOTALL)
STOPPED = "The person took this folder off the list of what agents may read."


@dataclass(frozen=True)
class Reply:
    """A tool's answer: plain values, and a picture as PNG bytes."""
    value: dict[str, Any]
    picture: bytes = b""


@dataclass(frozen=True)
class Made:
    """A finished analysis as it is kept."""
    outcome: Outcome
    asked: str
    page: str = ""


def script_folder_id(path: str) -> str:
    """What an agent calls one of the person's script folders."""
    return "scripts-" + hashlib.sha256(os.path.normcase(os.path.abspath(path)).encode()).hexdigest()[:6]


def size_of(result: Any) -> int:
    """The bytes a finished job keeps."""
    if isinstance(result, Made):
        return sum(array.nbytes for array in result.outcome.arrays.values()) + len(result.outcome.picture)
    return 0


class Service:
    """The tools' work. ``wait`` is how long one reply may take before it gives a job instead."""

    def __init__(self, app: str, data: Path, headless: Headless, wait: float = WAIT) -> None:
        self.app, self.data, self.headless, self.wait = app, data, headless, wait
        self.scripts = AgentScripts(data / "scripts")
        self.pages = data / "results"
        self.jobs = Jobs(size_of)
        self._looks_lock = threading.Lock()
        self._looks: dict[str, Future[Any]] = {}
        self._asked: dict[str, float] = {}

    def end(self) -> None:
        """Stop the work and take no more; ``close`` waits for it."""
        self.jobs.end()

    def close(self) -> None:
        """Stop the work and end the two processes."""
        self.jobs.close()
        self.headless.close()

    # What is allowed

    def access(self) -> Access:
        """What is allowed now."""
        return read_access(self.app)

    def recheck(self) -> None:
        """Stop what isn't allowed any more (called each second)."""
        access = self.access()
        allowed = {folder.id for folder in access.folders} | {script_folder_id(path) for path in access.scripts}
        if access.write_scripts:
            allowed.add("agent")
        self.jobs.forget(lambda needs: needs <= allowed, STOPPED)

    def _soon(self, name: str, work: Callable[[], T], otherwise: T) -> T:
        """``work``'s answer, or ``otherwise`` when a drive that doesn't answer holds it up. One try at a time for each ``name``,
        whose answer goes to everyone who waits for it."""
        with self._looks_lock:
            found: Future[Any] | None = self._looks.get(name)
            patience = DRIVE_WAIT
            if found is not None and found.done():
                found = None  # (Late: what was so when it was asked for.)
            elif found is not None:
                patience = max(0.05, DRIVE_WAIT - (time.monotonic() - self._asked[name]))  # (It may have had its time already.)
            if found is None:
                found = self._looks[name] = Future()
                self._asked[name] = time.monotonic()
                threading.Thread(target=self._look, args=(name, work, found), name="agent look", daemon=True).start()
        try:
            answer: T = found.result(patience)
        except Exception:  # (Not in time, or it can't be read.)
            return otherwise
        return answer

    def _look(self, name: str, work: Callable[[], Any], found: Future[Any]) -> None:
        try:
            found.set_result(work())
        except Exception as error:
            found.set_exception(error)
        with self._looks_lock:
            if self._looks.get(name) is found:
                del self._looks[name], self._asked[name]

    def _real(self, path: str) -> str:
        return self._soon(f"real {path}", lambda: os.path.realpath(path), path)

    def _reachable(self, path: str) -> bool:
        return self._soon(f"there {path}", lambda: os.path.isdir(path), False)

    def _folder(self, access: Access, run: str) -> tuple[AllowedFolder, str]:
        identifier, _, name = run.partition("/")
        folder = access.folder(identifier)
        if folder is None:
            raise HeadlessError("not_found", "No such folder is allowed. Name a run as list_runs does: the folder's ID, / and the "
                                             "run's name. list_folders gives the IDs.")
        return folder, name

    def _script(self, access: Access, analysis: str) -> tuple[str, str, str, str]:
        """(script folder, analysis ID in it, origin, what must stay allowed) of an analysis's name here."""
        if analysis.startswith("agent:"):
            version = self._version(access, analysis)
            return str(version.folder), "", "agent", "agent"
        if matched := YOURS.fullmatch(analysis):
            for path in access.scripts:
                if script_folder_id(path) == matched[1]:
                    return path, matched[2], "yours", matched[1]
            raise HeadlessError("not_found", "This script folder isn't allowed for agents (Settings › Plugins).")
        return "", analysis, "", ""

    @staticmethod
    def _scripts_off(access: Access) -> str:
        """Why agents' scripts can't be used ("" when they can)."""
        if not barrier.can_be_whole():
            return ("Scripts written by agents don't run on Windows, which can't keep one from network drives and other files. "
                    "HeLab's own analyses and the person's allowed script folders do.")
        return "" if access.write_scripts else "Scripts by agents are switched off (Settings › Plugins)."

    def _version(self, access: Access, analysis: str) -> Version:
        if why := self._scripts_off(access):
            raise HeadlessError("barrier" if not barrier.can_be_whole() else "not_found", why)
        matched = AGENT.fullmatch(analysis)
        try:
            return self.scripts.find(matched[1] if matched else "", int(matched[2]) if matched and matched[2] else None)
        except ScriptProblem as problem:
            raise HeadlessError("not_found", str(problem)) from problem

    # The tools

    def list_folders(self) -> Reply:
        """The allowed folders."""
        folders = [{"folder": folder.id, "label": folder.label, "reachable": self._reachable(folder.path)} for folder in self.access().folders]
        hint = {} if folders else {"hint": "Nothing is allowed yet. The person allows a folder in HeLab's window: right-click it › "
                                           "Allow agents to read…, or Settings › Plugins."}
        return Reply({"folders": folders, **hint})

    def list_runs(self, folder: str, under: str, page: int) -> Reply:
        """The folders below an allowed one."""
        allowed, above = self._folder(self.access(), folder)
        name = "/".join(part for part in (above, under) if part)

        def work(cancel: threading.Event, progress: Callable[[Mapping[str, Any]], None]) -> dict[str, Any]:
            found = self.headless.runs(allowed, name, page, cancel)
            for item in (found["this_folder"], *found["runs"]):
                item["run"] = f"{allowed.id}/{item['run']}".rstrip("/")
            return found
        return self._answer(self.jobs.add(work, frozenset({allowed.id})))

    def check_run(self, run: str) -> Reply:
        """What is missing or odd in a run."""
        allowed, name = self._folder(self.access(), run)
        return self._answer(self.jobs.add(lambda cancel, progress: self.headless.check(allowed, name, cancel, progress),
                                          frozenset({allowed.id})))

    def list_analyses(self, analysis: str) -> Reply:
        """All analyses in short, or one with its settings."""
        access = self.access()
        if analysis:
            folder, wanted, origin, needed = self._script(access, analysis)
            return self._answer(self.jobs.add(lambda cancel, progress: self._one(folder, wanted, origin, analysis, cancel),
                                              frozenset(filter(None, (needed,)))))

        def work(cancel: threading.Event, progress: Callable[[Mapping[str, Any]], None]) -> dict[str, Any]:
            found = [_short(item, item["analysis"]) for item in self.headless.catalogue("", cancel)["analyses"]]
            errors: list[dict[str, Any]] = []
            for path in access.scripts:
                name = script_folder_id(path)
                try:
                    given = self.headless.catalogue(path, cancel)
                except HeadlessError as error:
                    if cancel.is_set():
                        raise
                    errors.append({"scripts": name, "error": error.code, "message": cut(error.message, 300)})
                    continue
                found += [_short(item, f"{name}:{item['analysis']}") | {"origin": "yours"} for item in given["analyses"]
                          if item["origin"] != "bundled"]
                errors += [{"scripts": name, **_brief(item, private=True)} for item in given["errors"][:10]]
            return {"analyses": found, **({"scripts_that_failed": errors} if errors else {}),
                    "hint": "list_analyses with one analysis gives its settings. Scripts by agents: list_scripts."}
        return self._answer(self.jobs.add(work, frozenset(script_folder_id(path) for path in access.scripts)))

    def _one(self, folder: str, wanted: str, origin: str, asked: str, cancel: threading.Event) -> dict[str, Any]:
        try:
            given = self.headless.catalogue(folder, cancel, origin == "agent")
        except HeadlessError as error:
            raise unquoted(error) if origin == "yours" else error
        own = [item for item in given["analyses"] if (item["origin"] != "bundled") == bool(folder)
               and (item["analysis"] == wanted or origin == "agent")]
        if len(own) != 1:
            if origin == "agent":
                message = "The script can't be used: " + ("it gives more than one analysis" if own else "it gives no analysis")
            else:
                message = "There is no such analysis: list_analyses names them."
            raise HeadlessError("failed" if origin == "agent" else "not_found", message,
                                {"errors": [_brief(item, origin == "yours") for item in given["errors"][:5]]} if folder and given["errors"] else {})
        item = own[0]
        return {"analysis": asked, "title": item["title"], "about": item["about"], "version": item["version"],
                "file_sha256": item["file_sha256"], "origin": origin or "bundled", "actions": item["actions"]}

    def run_analysis(self, run: str, analysis: str, action: str, settings: Mapping[str, Any], show: str) -> Reply:
        """Run one analysis on one run."""
        if show not in SHOW:
            raise HeadlessError("bad_request", f"show is one of {', '.join(SHOW)}.")
        access = self.access()
        allowed, name = self._folder(access, run)
        folder, wanted, origin, needed = self._script(access, analysis)
        request = RunRequest(name, wanted, action, dict(settings), show == "picture", folder, origin, False, allowed,
                             origin == "agent")

        def work(cancel: threading.Event, progress: Callable[[Mapping[str, Any]], None]) -> Made:
            try:
                outcome = self.headless.run(request, cancel, progress)
            except HeadlessError as error:
                raise unquoted(error) if origin == "yours" else error
            answer = {**scrub(outcome.answer, self._places()), "notes": list(scrub(outcome.answer["notes"], self._places()))}
            page = ""
            if show == "interactive":
                try:
                    page = save_page(self.pages, answer, outcome.figures) if outcome.figures else ""
                    if not page:
                        answer["notes"].append("No interactive page: this analysis has no figure. Ask for a picture")
                except PagesFull as error:
                    answer["notes"].append(f"No interactive page: {error}")
                except OSError as error:  # (The numbers are there all the same.)
                    answer["notes"].append(f"No interactive page: it couldn't be saved ({error.strerror or type(error).__name__})")
            return Made(Outcome(answer, outcome.arrays, (), outcome.picture), analysis, page)
        return self._answer(self.jobs.add(work, frozenset(filter(None, (allowed.id, needed)))))

    def get_result(self, job: str, table: str, page: int, wait: float) -> Reply:
        """A job's state, its result, or a page of one of its tables."""
        return self._answer(self.jobs.find(job), table, page, max(0.0, min(wait, self.wait)))

    def cancel_run(self, job: str) -> Reply:
        """Stop a job."""
        found = self.jobs.find(job)
        self.jobs.stop(found)
        found.done.wait(5.0)
        return Reply({"job": job, "state": "cancelled" if found.error is not None and found.error.code == "cancelled" else found.state})

    def save_script(self, name: str, source: str, note: str) -> Reply:
        """Keep a new version of an agent script and try whether it loads."""
        if why := self._scripts_off(self.access()):
            raise HeadlessError("barrier" if not barrier.can_be_whole() else "not_found", why)
        try:
            version = self.scripts.save(name, source, note)
        except ScriptProblem as problem:
            raise HeadlessError("bad_request", str(problem)) from problem
        saved = {"saved": version.analysis, "sha256": version.sha256}

        def work(cancel: threading.Event, progress: Callable[[Mapping[str, Any]], None]) -> dict[str, Any]:
            try:
                return {**saved, "loads": True, **self._one(str(version.folder), "", "agent", version.analysis, cancel)}
            except HeadlessError as error:
                if cancel.is_set():
                    raise
                return {**saved, "loads": False, "error": error.code, "message": cut(error.message, 1_000), "details": error.details}
        return self._answer(self.jobs.add(work, frozenset({"agent"})))

    def list_scripts(self, name: str = "") -> Reply:
        """The agent scripts with their newest version, or every version of one, newest first."""
        def told(item: Version) -> dict[str, Any]:
            return {"version": item.number, "saved_at": item.saved_at, "sha256": item.sha256[:16], "note": cut(item.note, 80)}
        why = self._scripts_off(self.access())
        may = {"may_write": not why, **({"why_not": why} if why else {})}
        if name:
            versions = self.scripts.versions(name)
            if not versions:
                raise HeadlessError("not_found", "No agent script has this name. Without a name, list_scripts gives them all.")
            return Reply({"name": name, "versions": [told(item) for item in reversed(versions)], **may})
        found = [(name, self.scripts.versions(name)) for name in self.scripts.names()]
        return Reply({"scripts": [{"name": name, "versions": len(versions), "newest": told(versions[-1])} for name, versions in found if versions],
                      **may})

    def read_script(self, name: str, version: int, start: int) -> Reply:
        """An agent script's text, from character ``start``; ``example`` is one to start from."""
        if name == EXAMPLE:
            return Reply({"name": name, "source": (Path(__file__).parent / "example.py").read_text(encoding="utf-8")})
        try:
            found = self.scripts.find(name, version or None)
        except ScriptProblem as problem:
            raise HeadlessError("not_found", str(problem)) from problem
        text, most = found.source(), 18_000
        part = text[max(0, start):max(0, start) + most]
        following = {"next_start": max(0, start) + most} if max(0, start) + most < len(text) else {}
        return Reply({"name": name, "version": found.number, "sha256": found.sha256, "note": found.note, "source": part, **following})

    # Replies

    def _places(self) -> list[str]:
        """The folders whose place is nobody's business: a script can print where it is, an error can name a file."""
        access = self.access()
        found = {self.app, str(self.data), self.headless.temporary(), tempfile.gettempdir(), os.path.expanduser("~"), sys.prefix,
                 str(Path(__file__).parents[1]), *(folder.path for folder in access.folders), *access.scripts}
        allowed = {*(folder.path for folder in access.folders), *access.scripts}  # (These can be on a drive that doesn't answer.)
        found |= {self._real(place) if place in allowed else os.path.realpath(place) for place in found if place}
        return sorted((place for place in found if len(place.rstrip("/\\")) > 3), key=len, reverse=True)

    def clean(self, value: Any) -> Any:
        """``value`` without those places."""
        return scrub(value, self._places())

    def _answer(self, job: Job, table: str = "", page: int = 1, wait: float | None = None) -> Reply:
        job.done.wait(self.wait if wait is None else wait)
        self.recheck()  # (Allowed until now, or not given.)
        if not job.done.is_set():
            return Reply({"state": job.state, "job": job.id, **({"progress": dict(job.progress)} if job.progress else {}),
                          "hint": "get_result with this job waits for it; cancel_run stops it."})
        if job.error is not None:
            raise job.error
        result = job.result
        if not isinstance(result, Made):
            return Reply({"state": "completed", **result})
        answer, arrays = result.outcome.answer, result.outcome.arrays
        if table:
            for item in answer["outputs"]:
                if item["name"] == table and item["kind"] != "figure":
                    return Reply({"state": "completed", "job": job.id, "result_id": answer["result_id"], **output_page(item, arrays, page)})
            raise HeadlessError("not_found", "This result has no such table.",
                                {"tables": [item["name"] for item in answer["outputs"] if item["kind"] != "figure"]})
        shown = {"state": "completed", "job": job.id, "asked": result.asked, **overview(answer, arrays)}
        if result.page:
            shown["page"] = {"file": result.page, "where": "The person opens it from HeLab: Settings › Plugins › Open results folder."}
        return Reply(shown, result.outcome.picture)


def _short(item: Mapping[str, Any], name: str) -> dict[str, Any]:
    return {"analysis": name, "title": item["title"], "about": cut(item["about"], 200), "version": item["version"], "actions": list(item["actions"])}


def _brief(item: Mapping[str, Any], private: bool = False) -> dict[str, Any]:
    return {name: cut(without_source(str(value)) if private and name == "details" else str(value), 1_500) for name, value in item.items()}


def unquoted(error: HeadlessError) -> HeadlessError:
    """An error of the person's own script without its lines: the tracebacks quote them, that of the run and those of the
    files of the folder that didn't load."""
    details = dict(error.details)
    if "traceback" in details:
        details["traceback"] = without_source(str(details["traceback"]))
    if "errors" in details:
        details["errors"] = [_brief(item, private=True) for item in details["errors"][:5]]
    return HeadlessError(error.code, error.message, details)


def without_source(text: str) -> str:
    """A traceback without the lines of code it quotes: a person's script stays theirs."""
    # (Kept of the indented lines: those that name a file, and the rulers of an exception group.)
    return "\n".join(line for line in text.splitlines() if not re.match(r"[\s|]{4,}\S", line) or re.match(r"[\s|+]*File \"", line)
                     or re.fullmatch(r"[\s|]*\+[-+]{3,}( (\d+|\.\.\.) -{3,})?\s*", line))


def _forms(place: str) -> list[str]:
    """``place`` as texts have it: as it is, as Python shows it in quotes (``\\\\`` for ``\\``), and in an address."""
    from urllib.parse import quote
    slashes = place.replace("\\", "/")
    return sorted({place, place.replace("\\", "\\\\"), slashes, quote(slashes), quote(slashes, safe="/:")}, key=len, reverse=True)


def scrub(value: Any, places: Sequence[str]) -> Any:
    """``value`` with each of ``places`` in its texts replaced by ``…``."""
    if not places:
        return value
    pattern = re.compile("|".join(re.escape(form) for place in places for form in _forms(place)), re.IGNORECASE if sys.platform in ("win32", "darwin") else 0)

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            return pattern.sub("…", item)
        if isinstance(item, Mapping):
            return {walk(name): walk(entry) for name, entry in item.items()}
        return [walk(entry) for entry in item] if isinstance(item, (list, tuple)) else item
    return walk(value)


__all__ = ["Reply", "Service", "Work", "script_folder_id"]

"""Check the agent server in a built HeLab: ``python native/check_agent.py path/to/helab-agent``.

It gives the program an app folder, settings and synthetic shots of its own in a temporary folder, tries the operating
system's barrier (``helab-agent check``), then talks to ``helab-agent serve`` as a client does: list, check, run an
analysis, draw a picture, save and run a script (on Windows: be refused one), and read the numbers back. At the end nothing it started may be left.
Run from HeLab's folder with HeLab's packages installed (ci-build.yml does, on each system)."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import replace
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
SECONDS = 180.0
SHOTS = 6
SCRIPT = '''from helab.scripts.quick import quickplot

@quickplot("Atoms", xlabel="Shot", ylabel="Atoms")
def atoms(shots):
    return [(shot.id, len(shot.t_seconds)) for shot in shots]
'''
# Which of these a script can read: all of them where nothing stops it.
LOOK = '''from helab.scripts.quick import quickplot

def read(path):
    try:
        with open(path, "rb") as file:
            return len(file.read(1))
    except OSError:
        return 0

@quickplot("Look", xlabel="File", ylabel="Read")
def look(shots):
    return [(number, read(path)) for number, path in enumerate({places!r})]
'''


class Server:
    """The program's ``serve``, spoken to in lines of JSON."""

    def __init__(self, program: str, environment: dict[str, str], errors: Path) -> None:
        self.errors = errors
        self.process = subprocess.Popen([program, "serve"], env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=errors.open("wb"))
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.number = 0
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(b"")

    def say(self, **message: Any) -> None:
        """One message."""
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def ask(self, method: str, **params: Any) -> Any:
        """A request's result."""
        self.number += 1
        self.say(id=self.number, method=method, params=params)
        limit = time.monotonic() + SECONDS
        while True:
            line = self.lines.get(timeout=max(0.1, limit - time.monotonic()))
            if not line:
                raise SystemExit(f"The server ended: {self.errors.read_text(errors='replace')[-3000:]}")
            answer = json.loads(line)
            if answer.get("id") == self.number:
                if "result" not in answer:
                    raise SystemExit(f"{method} failed: {answer}")
                return answer["result"]

    def tool(self, tool: str, refused: bool = False, **given: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """A tool's reply and everything it holds; waits for a job. ``refused``: the reply must be a refusal."""
        result = self.ask("tools/call", name=tool, arguments=given)
        value: dict[str, Any] = json.loads(result["content"][0]["text"])
        print(f"{tool}: {json.dumps(value)[:300]}", flush=True)
        if value.get("state") in ("waiting", "running"):
            return self.tool("get_result", job=value["job"], wait_s=40)
        if bool(result.get("isError")) != refused:
            raise SystemExit(f"{tool} failed: {json.dumps(value, indent=1)}\n{self.errors.read_text(errors='replace')[-3000:]}")
        return value, result["content"]


def prepare(place: Path) -> tuple[dict[str, str], str, int]:
    """The app folder, settings and data of this check: (environment, run, events)."""
    settings_file, app, data = place / "settings.ini", place / "app", place / "data"
    environment = {**os.environ, "HELAB_TEST_SETTINGS_FILE": str(settings_file), "HELAB_APP_DIR_OVERRIDE": str(app),
                   "HELAB_DIR_TEMPS_OVERRIDE": str(place / "temps"), "HELAB_DIR_CACHES_OVERRIDE": str(place / "caches"),
                   "HELAB_NO_CONSOLE_FILE": "1", "QT_QPA_PLATFORM": "offscreen"}
    os.environ.update(environment)  # (Before anything of HeLab is imported: this process too stays out of the person's folders.)
    from PyQt6.QtCore import QSettings

    import numpy as np

    from helab.headless.access import Access, allow, write_access
    from helab.utils.data_roots import new_marker
    settings = QSettings(str(settings_file), QSettings.Format.IniFormat)
    settings.setValue("plugins_enabled", "agent@helab")
    settings.sync()
    run = data / "run 1"
    run.mkdir(parents=True)
    marker, raw = new_marker(str(data))
    (data / ".helab-root").write_bytes(raw)
    random, events = np.random.default_rng(1), 0
    for shot in range(1, SHOTS + 1):
        count = 900 + 10 * shot
        shot_events = np.c_[np.sort(random.normal(.4178, .002, count)), random.normal(0, .004, count), random.normal(0, .005, count)]
        np.savetxt(run / f"d_txy_forc{shot}.txt", shot_events, fmt="%.8f", delimiter=",")
        old = time.time() - 86_400
        os.utime(run / f"d_txy_forc{shot}.txt", (old, old))
        events += count
    access = allow(Access(), str(data), marker.uuid, "Check")
    write_access(str(app), replace(access, write_scripts=True))
    return environment, f"{access.folders[0].id}/run 1", events


def main(argv: Sequence[str] | None = None) -> int:
    """The check; 0 when all of it passed."""
    import psutil
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("program", help="the built app's helab-agent")
    program = os.path.abspath(parser.parse_args(argv).program)
    with tempfile.TemporaryDirectory(prefix="helab-agent-check-", ignore_cleanup_errors=True) as temporary:
        place = Path(temporary)
        environment, run, events = prepare(place)
        before = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in (place / "data").rglob("*") if path.is_file()}
        tried = subprocess.run([program, "check"], env=environment, capture_output=True, text=True, timeout=SECONDS)
        print(tried.stdout, tried.stderr[-3000:], sep="\n", flush=True)
        if tried.returncode or "Barrier: works" not in tried.stdout:
            raise SystemExit("helab-agent check failed")
        server = Server(program, environment, place / "errors.txt")
        try:
            server.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "check", "version": "1"})
            server.say(method="notifications/initialized")
            if len(server.ask("tools/list")["tools"]) != 10:
                raise SystemExit("The server hasn't ten tools")
            listed, _ = server.tool("list_runs", folder=run.partition("/")[0])
            checked, _ = server.tool("check_run", run=run)
            value, content = server.tool("run_analysis", run=run, analysis="helab.counts_per_shot", show="picture")
            page, _ = server.tool("run_analysis", run=run, analysis="helab.release_time", show="interactive")
            example, _ = server.tool("read_script", name="example")
            if sys.platform == "win32":  # (Refused there: nothing keeps such a script from a network drive.)
                refused, _ = server.tool("save_script", refused=True, name="atoms", source=SCRIPT)
                script = {"refuses a script of the agent's": refused["error"] == "barrier"}
            else:
                saved, _ = server.tool("save_script", name="atoms", source=SCRIPT)
                own, _ = server.tool("run_analysis", run=run, analysis="agent:atoms")
                private = [str(path) for path in (place / "data" / "run 1" / "d_txy_forc1.txt", place / "settings.ini",
                                                  place / "app" / "agent-access.json", Path(os.path.realpath("/etc/hosts")))]
                if not all(Path(path).read_bytes()[:1] for path in private):
                    raise SystemExit("One of the files a script mustn't read can't be read here either")
                server.tool("save_script", name="look", source=LOOK.format(places=private))
                seen, _ = server.tool("run_analysis", run=run, analysis="agent:look")
                script = {"loads a script": saved["loads"],
                          "runs a script": sum(row[1] for row in own["outputs"][0]["values"]) == events,
                          "keeps a script from other files": [row[1] for row in seen["outputs"][0]["values"]] == [0] * 4}
            facts = {
                "lists the run": [item["run"] for item in listed["runs"]] == [run],
                "counts every event": checked["events"]["total"] == value["run"]["events"] == events,
                "draws a picture": any(item["type"] == "image" for item in content),
                "has the example script": "def " in example["source"],
                "saves a page": (place / "app" / "plugins" / "agent" / "results" / page["page"]["file"]).is_file(),
                **script,
                "changes no data": before == {path: (path.stat().st_mtime_ns, path.read_bytes())
                                              for path in (place / "data").rglob("*") if path.is_file()}}
            children = psutil.Process(server.process.pid).children(recursive=True)
        finally:
            assert server.process.stdin is not None
            server.process.stdin.close()
            try:
                server.process.wait(30)
            except subprocess.TimeoutExpired:
                server.process.kill()
                raise SystemExit("The server didn't end with its client") from None
        facts["leaves nothing running"] = not psutil.wait_procs(children, timeout=15)[1]
        for fact, holds in facts.items():
            print(f"{'ok  ' if holds else 'FAIL'} {fact}")
        return 0 if all(facts.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""The agent server through its protocol, with the official client of both generations; left out without the extra
``agent`` (``requirements-agent.lock``)."""
# pyright: reportMissingImports=false
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

pytest.importorskip("mcp", reason="the extra agent isn't installed")

import anyio
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent_data import SCRIPT, allow_only, drive, mine, needs_whole
from headless_data import snapshot
from helab.headless.barrier import can_be_whole
from helab.headless.errors import HeadlessError
from helab.headless.session import Headless, Limits
from helab.plugins import registry
from helab.utils import cache_locks
from helab.utils.constants import app_folder
from helab_agent.log import CallLog
from helab_agent.server import make_server, watch
from helab_agent.service import Service
from test_plugins import ROOT, package, turn_on

MODES = ("legacy", "2026-07-28")
TOOLS = {"list_folders", "list_runs", "check_run", "list_analyses", "run_analysis", "get_result", "cancel_run", "save_script",
         "list_scripts", "read_script"}


@pytest.fixture(scope="module")
def headless() -> Iterator[Headless]:
    with Headless(Limits(seconds=60)) as made:
        yield made


@pytest.fixture
def service(headless: Headless, tmp_path: Path) -> Iterator[Service]:
    made = Service(app_folder(), tmp_path / "plugin", headless)
    yield made
    made.jobs.close()


async def ask(client: Client, tool: str, **given: Any) -> tuple[Any, dict[str, Any]]:
    result: Any = await client.call_tool(tool, given)
    return result, json.loads(result.content[0].text)


def talk(target: Any, mode: str, story: Callable[[Client], Awaitable[None]]) -> None:
    async def go() -> None:
        with anyio.fail_after(120):
            async with Client(target, mode=mode) as client:
                await story(client)
    anyio.run(go)


@pytest.mark.parametrize("mode", MODES)
def test_a_client_goes_from_folders_to_a_picture_and_a_page(service: Service, tmp_path: Path, mode: str) -> None:
    root, uuid = drive(tmp_path / "drive")
    folder, before = allow_only(root / "open", uuid), snapshot(root)
    log = CallLog(tmp_path / "logs")

    async def story(client: Client) -> None:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == TOOLS
        for name, tool in tools.items():
            assert tool.description and tool.annotations is not None and tool.annotations.open_world_hint is False
            assert tool.annotations.read_only_hint is (name != "save_script") and "context" not in tool.input_schema["properties"]
        _, folders = await ask(client, "list_folders")
        assert folders["folders"][0]["folder"] == folder
        _, runs = await ask(client, "list_runs", folder=folder)
        run = runs["runs"][0]["run"]
        assert (await ask(client, "check_run", run=run))[1]["shots"] == 12
        result, value = await ask(client, "run_analysis", run=run, analysis="helab.release_time", show="picture")
        assert not result.is_error and result.content[1].mime_type == "image/png" and value["constants"]
        table = next(item["name"] for item in value["outputs"] if item["kind"] == "table")
        assert (await ask(client, "get_result", job=value["job"], table=table))[1]["values"]
        result, value = await ask(client, "run_analysis", run=f"{folder}/../private/run b", analysis="helab.release_time")
        assert result.is_error and value["error"] == "not_found"
        assert (await ask(client, "run_analysis", run=run, analysis="helab.release_time", show="interactive"))[1]["page"]["file"]
        result, value = await ask(client, "save_script", name="atoms", source=SCRIPT)
        if can_be_whole():
            assert value["loads"] is True
            assert (await ask(client, "run_analysis", run=run, analysis="agent:atoms"))[1]["analysis"]["origin"] == "agent"
        else:
            assert result.is_error and value["error"] == "barrier"
        # (Inputs that don't fit a tool's schema never reach it.)
        assert (await client.call_tool("run_analysis", {"run": run, "analysis": "helab.release_time", "show": "film"})).is_error
    talk(make_server(service, log, "0"), mode, story)
    assert snapshot(root) == before
    lines = [json.loads(line) for line in next((tmp_path / "logs").iterdir()).read_text(encoding="utf-8").splitlines()]
    assert [line["tool"] for line in lines][:3] == ["list_folders", "list_runs", "check_run"] and {line["outcome"] for line in lines} - {"barrier"} == {"ok", "not_found"}
    assert str(root) not in json.dumps(lines)


def test_a_slow_run_gives_a_job_that_can_be_stopped(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    scripts, slow = mine(tmp_path / "scripts", SCRIPT.replace("    return", "    import time; time.sleep(90)\n    return"))
    run = f"{allow_only(root / 'open', uuid, scripts=(scripts,))}/run a"
    service.wait = 0.5

    async def story(client: Client) -> None:
        _, value = await ask(client, "run_analysis", run=run, analysis=slow)
        assert value["state"] in ("waiting", "running")
        # Another call is answered meanwhile.
        assert (await ask(client, "list_folders"))[1]["folders"]
        assert (await ask(client, "cancel_run", job=value["job"]))[1]["state"] == "cancelled"
        result, ended = await ask(client, "get_result", job=value["job"])
        assert result.is_error and ended["error"] == "cancelled"
    started = time.monotonic()
    talk(make_server(service, CallLog(tmp_path / "logs"), "0"), "legacy", story)
    assert time.monotonic() - started < 60


def test_the_server_leaves_when_helab_is_being_updated(service: Service) -> None:
    left: list[int] = []
    lock = cache_locks.FileLock(os.path.join(service.app, cache_locks.UPDATE_LOCK))
    ended = threading.Event()
    thread = threading.Thread(target=watch, args=(service, ended, 0.05, left.append))
    thread.start()
    try:
        time.sleep(0.3)
        assert not left
        holder = subprocess.Popen([sys.executable, "-c", (
            "import sys; from helab.utils.cache_locks import FileLock; lock = FileLock(sys.argv[1]); assert lock.try_lock(); "
            "print('held', flush=True); sys.stdin.read()"), lock.path], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert holder.stdout is not None and holder.stdout.readline().strip() == b"held"
        thread.join(20)
        holder.communicate(timeout=20)
        assert left == [0]
    finally:
        ended.set()
        thread.join(5)


def test_the_server_leaves_when_it_is_turned_off(service: Service) -> None:
    left: list[int] = []
    on = [True, False, True, True]  # (Off once is a settings file that is just being written.)
    ended = threading.Event()
    thread = threading.Thread(target=watch, args=(service, ended, 0.02, left.append),
                              kwargs={"enabled": lambda: on.pop(0) if len(on) > 1 else on[0]})
    thread.start()
    try:
        time.sleep(0.5)
        assert not left and on == [True]
        on[0] = False
        thread.join(10)
        assert left == [0]
    finally:
        ended.set()
        thread.join(5)


def test_the_server_leaves_though_a_run_is_held_up(service: Service, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("helab_agent.server.CLOSE_WAIT", 0.3)
    gate, left = threading.Event(), list[int]()
    monkeypatch.setattr(service, "close", lambda: gate.wait(30))
    started = time.monotonic()
    watch(service, threading.Event(), 0.02, left.append, lambda: False)
    gate.set()
    assert left == [0] and time.monotonic() - started < 10


def test_a_reply_that_cant_be_cleaned_isnt_sent(service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(value: Any) -> Any:
        raise HeadlessError("offline", "HeLab works offline")
    monkeypatch.setattr(service, "clean", broken)

    async def story(client: Client) -> None:
        result, value = await ask(client, "list_folders")
        assert result.is_error and value == {"state": "failed", "error": "failed", "message": "This result can't be sent."}
    talk(make_server(service, CallLog(tmp_path / "logs"), "0"), MODES[0], story)
    assert "list_folders" in "".join(file.read_text(encoding="utf-8") for file in (tmp_path / "logs").iterdir())


def server_command(site: Path, *words: str) -> tuple[list[str], dict[str, str]]:
    here = [item for item in registry.installed() if item.id == "agent"]
    if not here:  # (HeLab runs from its folder, as on CI: installed with "pip install -e .", it has the plugin itself.)
        package(site, "helab-agent-test", "agent = helab_agent.plugin:PLUGIN", code="")
        (site / "helab_agent.plugin.py").unlink()
    turn_on(here[0].key if here else "agent@helab-agent-test")
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT), str(site)))}
    return [sys.executable, "-m", "helab", "agent", *words], environment


@pytest.mark.parametrize("mode", MODES)
def test_the_command_answers_on_its_standard_streams(tmp_path: Path, mode: str) -> None:
    root, uuid = drive(tmp_path / "drive")
    run = f"{allow_only(root / 'open', uuid)}/run a"
    command, environment = server_command(tmp_path / "site", "serve")

    async def story(client: Client) -> None:
        _, value = await ask(client, "run_analysis", run=run, analysis="helab.counts_per_shot")
        assert value["state"] == "completed" and value["run"]["shots_used"] == 12
    talk(stdio_client(StdioServerParameters(command=command[0], args=command[1:], env=environment, cwd=str(ROOT))), mode, story)


@pytest.mark.parametrize("where", ["runs", "loads"])
@pytest.mark.parametrize("how", ["closed", "killed"])
def test_nothing_outlives_the_client(tmp_path: Path, how: str, where: str) -> None:
    """The client closes the streams, or the server is killed, during a script that never returns, or never loads."""
    import psutil
    root, uuid = drive(tmp_path / "drive")
    scripts, forever = mine(tmp_path / "scripts", "while True: pass\n" + SCRIPT if where == "loads" else
                            SCRIPT.replace("    return", "    while True: pass\n    return"))
    run = f"{allow_only(root / 'open', uuid, scripts=(scripts,))}/run a"
    command, environment = server_command(tmp_path / "site", "serve")
    server = subprocess.Popen(command, env=environment, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert server.stdin is not None and server.stdout is not None

        def say(**message: Any) -> None:
            assert server.stdin is not None
            server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
            server.stdin.flush()

        def call(number: int, tool: str, **given: Any) -> None:
            say(id=number, method="tools/call", params={"name": tool, "arguments": given})
        say(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        assert b"serverInfo" in server.stdout.readline()
        say(method="notifications/initialized")
        call(2, "run_analysis", run=run, analysis=forever)
        children: list[psutil.Process] = []
        limit = time.monotonic() + 40
        while time.monotonic() < limit and not any(child.is_running() and child.cpu_times().user > 4 for child in children):
            time.sleep(0.2)
            children = psutil.Process(server.pid).children(recursive=True)
        assert len(children) >= 2
        started = time.monotonic()
        if how == "closed":
            server.stdin.close()
            assert server.wait(20) == 0
        else:
            server.kill()
            server.wait(20)
        _, left = psutil.wait_procs(children, timeout=10)
        assert not left and time.monotonic() - started < 15
    finally:
        server.kill()
        server.wait(20)


@needs_whole
def test_a_text_that_cant_be_sent_doesnt_end_the_server(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    run = f"{allow_only(root / 'open', uuid)}/run a"
    source = SCRIPT.replace("    return", "    print('half \\ud800 pair')\n    return")

    async def story(client: Client) -> None:
        await ask(client, "save_script", name="half", source=source)
        assert "half ? pair" in (await ask(client, "run_analysis", run=run, analysis="agent:half"))[1]["printed"]
        assert (await ask(client, "list_folders"))[1]["folders"]
    talk(make_server(service, CallLog(tmp_path / "logs"), "0"), "legacy", story)


def test_check_tries_the_barrier(tmp_path: Path) -> None:
    command, environment = server_command(tmp_path / "site", "check")
    ended = subprocess.run(command, env=environment, cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert ended.returncode == 0, ended.stdout + ended.stderr
    assert "Barrier: works" in ended.stdout and "claude mcp add" in ended.stdout

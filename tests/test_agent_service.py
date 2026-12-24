"""The agent server's work without its protocol (``helab_agent.service``), so it is tested without the extra too: what an
agent can reach, what a reply holds and leaves out, scripts it writes, jobs, pages and the log."""
from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import textwrap
import threading
import time
from typing import Any

import numpy as np
import pytest

from agent_data import SCRIPT, allow_nothing, allow_only, damage_access, drive, mine as my_scripts, needs_whole
from headless_data import snapshot
from helab.headless import barrier
from helab.headless.access import read_access
from helab.headless.errors import HeadlessError
from helab.headless.session import Headless, Limits, RunRequest
from helab.utils.constants import app_folder
from helab_agent import pages, replies, service as service_module
from helab_agent.jobs import KEPT, WAITING, Jobs
from helab_agent.log import CallLog
from helab_agent.scripts import AgentScripts, ScriptProblem
from helab_agent.service import Reply, Service, script_folder_id

COUNTS = "helab.counts_per_shot"
TIME = "helab.release_time"


@pytest.fixture(scope="module")
def headless() -> Iterator[Headless]:
    with Headless(Limits(seconds=60)) as made:
        yield made


@pytest.fixture
def service(headless: Headless, tmp_path: Path) -> Iterator[Service]:
    made = Service(app_folder(), tmp_path / "plugin", headless)
    yield made
    made.jobs.close()


@pytest.fixture
def place(tmp_path: Path) -> tuple[Path, str]:
    root, uuid = drive(tmp_path / "drive")
    return root, allow_only(root / "open", uuid)


def refused(work: Any) -> HeadlessError:
    with pytest.raises(HeadlessError) as error:
        work()
    return error.value


def test_from_folders_to_a_number(service: Service, place: tuple[Path, str]) -> None:
    root, folder = place
    before = snapshot(root)
    assert service.list_folders().value["folders"] == [{"folder": folder, "label": "Beam time", "reachable": True}]
    runs = service.list_runs(folder, "", 1).value
    assert [item["run"] for item in runs["runs"]] == [f"{folder}/run a"] and runs["this_folder"]["run"] == folder
    run = runs["runs"][0]["run"]
    assert service.check_run(run).value["shots"] == 12
    analyses = service.list_analyses("").value["analyses"]
    assert {COUNTS, TIME} <= {item["analysis"] for item in analyses}
    about = service.list_analyses(TIME).value
    assert about["origin"] == "bundled" and all(isinstance(settings, list) for settings in about["actions"].values())
    reply = service.run_analysis(run, COUNTS, "", {}, "numbers")
    value = reply.value
    assert value["state"] == "completed" and re.fullmatch("[0-9a-f]{12}", value["result_id"]) and not reply.picture
    table = next(item for item in value["outputs"] if item["kind"] == "table")
    assert table["rows"] == len(table["values"]) >= 1 and [column["name"] for column in table["columns"]]
    assert snapshot(root) == before
    # Nothing a reply says tells where the data is.
    for given in (runs, about, value, *analyses):
        assert str(root) not in replies.text_of(given) and str(root.parent) not in replies.text_of(given)


def test_nothing_is_reached_that_a_person_did_not_allow(service: Service, place: tuple[Path, str]) -> None:
    root, folder = place
    for run in ("", folder + "x", "f000000/run a", f"{folder}/../private/run b", str(root / "open" / "run a"), f"{folder}/{root}/private"):
        error = refused(lambda run=run: service.run_analysis(run, COUNTS, "", {}, "numbers"))
        assert error.code == "not_found" and str(root) not in error.message, run
    run = f"{folder}/run a"
    value = service.run_analysis(run, COUNTS, "", {}, "numbers").value
    allow_nothing()
    assert service.list_folders().value["folders"] == []
    assert refused(lambda: service.run_analysis(run, COUNTS, "", {}, "numbers")).code == "not_found"
    # Its finished result isn't given either.
    assert "took this folder off" in refused(lambda: service.get_result(value["job"], "", 1, 0)).message
    damage_access()
    assert service.list_folders().value["folders"] == [] and not service.list_scripts().value["may_write"]


def test_taking_a_folder_away_stops_its_running_job(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    scripts, slow = my_scripts(tmp_path / "scripts", SCRIPT.replace("    return", "    import time; time.sleep(60)\n    return"))
    folder = allow_only(root / "open", uuid, scripts=(scripts,))
    service.wait = 0.0
    job = service.run_analysis(f"{folder}/run a", slow, "", {}, "numbers").value
    assert job["state"] in ("waiting", "running")
    found = service.jobs.find(job["job"])
    limit = time.monotonic() + 30
    while found.state == "waiting" and time.monotonic() < limit:
        time.sleep(0.05)
    allow_nothing()
    service.recheck()
    assert found.done.wait(10) and found.error is not None and "took this folder off" in found.error.message


def test_a_wrong_request_is_explained(service: Service, place: tuple[Path, str]) -> None:
    run = f"{place[1]}/run a"
    assert "is not a setting" in (message := refused(lambda: service.run_analysis(run, COUNTS, "", {"wrong": 1}, "numbers")).message) \
        or "wrong" in message
    assert refused(lambda: service.run_analysis(run, "helab.no_such", "", {}, "numbers")).code in ("bad_request", "not_found")
    assert refused(lambda: service.run_analysis(run, COUNTS, "", {}, "film")).code == "bad_request"
    assert refused(lambda: service.list_analyses("helab.no_such")).code == "not_found"
    assert refused(lambda: service.get_result("j0", "", 1, 0)).code == "not_found"
    job = service.run_analysis(run, COUNTS, "", {}, "numbers").value["job"]
    error = refused(lambda: service.get_result(job, "no such", 1, 0))
    assert error.code == "not_found" and error.details["tables"]
    assert refused(lambda: service.get_result(job, error.details["tables"][0], 99, 0)).message == "There are pages 1 to 1."


def test_a_picture_and_a_page(service: Service, place: tuple[Path, str]) -> None:
    run = f"{place[1]}/run a"
    assert service.run_analysis(run, COUNTS, "", {}, "picture").picture.startswith(b"\x89PNG")
    value = service.run_analysis(run, COUNTS, "", {}, "interactive").value
    page = service.pages / value["page"]["file"]
    text = page.read_text(encoding="utf-8")
    assert value["result_id"] in text and "run a" in text and str(place[0]) not in text
    script = re.search(r'<script src="([^"]+)">', text)
    assert script is not None and (service.pages / script[1]).stat().st_size > 1_000_000
    assert "https://" not in text.split("</head>")[0]


def test_a_page_holds_text_as_text_and_none_is_ever_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pages, "MOST_PAGES", 3)
    evil = "</script><script>alert(1)</script>"
    answer = {"analysis": {"id": "a", "title": evil, "version": "1", "file_sha256": "0" * 64, "origin": "agent"}, "run": {"name": evil, "shots": "1"},
              "action": "Run", "settings": {"x": evil}, "constants": [], "result_id": "0123456789ab", "data_sha256": "1" * 64, "notes": [evil]}
    figure = {"name": "f", "meaning": evil, "figure": {"data": [{"type": "scatter", "name": evil}], "layout": {}}}
    (tmp_path / "mine.html").write_text("kept")
    names = [pages.save_page(tmp_path, answer, [figure]) for _ in range(3)]
    text = (tmp_path / names[-1]).read_text(encoding="utf-8")
    assert evil not in text and "wrote: not one of HeLab" in text.replace("an AI agent wrote", "wrote")
    data = re.search(r'id="figures">(.*?)</script>', text, re.DOTALL)
    assert data is not None and json.loads(data[1])[0]["data"][0]["name"] == evil
    before = {item.name: item.read_bytes() for item in tmp_path.iterdir()}
    with pytest.raises(ValueError):
        pages.save_page(tmp_path, {**answer, "result_id": "../../0123"}, [figure])
    with pytest.raises(pages.PagesFull, match="3 pages already"):
        pages.save_page(tmp_path, answer, [figure])
    assert {item.name: item.read_bytes() for item in tmp_path.iterdir()} == before and {"mine.html", *names} <= set(before)


@needs_whole
def test_an_agent_writes_a_script_reads_its_mistake_and_mends_it(service: Service, place: tuple[Path, str]) -> None:
    run = f"{place[1]}/run a"
    first = service.save_script("atoms", SCRIPT.replace("t_seconds", "t_secondz"), "first try").value
    assert first["saved"] == "agent:atoms@1" and first["loads"] is True and first["actions"]
    error = refused(lambda: service.run_analysis(run, "agent:atoms", "", {}, "numbers"))
    assert error.code == "failed" and "t_secondz" in error.message + str(error.details) and "atoms.py" in error.details["traceback"]
    broken = service.save_script("atoms", "def (", "").value
    assert broken["loads"] is False and "atoms.py" in str(broken["details"])
    third = service.save_script("atoms", SCRIPT, "fixed").value
    value = service.run_analysis(run, "agent:atoms", "", {}, "numbers").value
    assert third["saved"] == "agent:atoms@3" and value["analysis"]["origin"] == "agent" and value["asked"] == "agent:atoms"
    assert value["analysis"]["file_sha256"] == third["sha256"]
    counts = service.run_analysis(run, COUNTS, "", {}, "numbers").value
    own = [row[1] for row in value["outputs"][0]["values"]]
    bundled = next(item for item in counts["outputs"] if item["name"] == "counts")
    assert own == [row[[column["name"] for column in bundled["columns"]].index("counts")] for row in bundled["values"]]
    assert sum(own) == counts["run"]["events"]
    listed = service.list_scripts().value["scripts"]
    assert listed[0]["versions"] == 3 and (listed[0]["newest"]["version"], listed[0]["newest"]["note"]) == (3, "fixed")
    assert [item["note"] for item in service.list_scripts("atoms").value["versions"]] == ["fixed", "", "first try"]
    assert refused(lambda: service.list_scripts("other")).code == "not_found"
    assert service.read_script("atoms", 1, 0).value["source"].count("t_secondz") == 1
    # The switch in Settings › Plugins stops saving and running.
    from helab.headless.access import write_access
    write_access(app_folder(), replace(read_access(app_folder()), write_scripts=False))
    for work in (lambda: service.save_script("atoms", SCRIPT, ""), lambda: service.run_analysis(run, "agent:atoms", "", {}, "numbers")):
        assert "switched off" in refused(work).message


@needs_whole
def test_the_examples_given_to_agents_work(service: Service, place: tuple[Path, str]) -> None:
    run = f"{place[1]}/run a"
    example = service.read_script("example", 0, 0).value["source"]
    saved = service.save_script("width", example, "").value
    assert saved["loads"], saved
    assert [item["name"] for item in saved["actions"]["Width"]][-1] == "axis"
    reply = service.run_analysis(run, "agent:width", "", {"axis": "x"}, "picture")
    table, mean = reply.value["outputs"][:2]
    assert table["rows"] == 12 and table["columns"][1]["unit"] == "m" and reply.picture
    assert 0.004 < mean["value"] < 0.006  # (5 mm along x, with a halo of 20 mm beside it.)
    source = Path(service_module.__file__).with_name("server.py").read_text(encoding="utf-8")
    short = source.partition("In short:\n\n")[2].partition("\n\nFor settings")[0]
    assert service.save_script("short", textwrap.dedent(short), "").value["loads"]
    value = service.run_analysis(run, "agent:short", "", {}, "numbers").value
    assert value["outputs"][0]["rows"] == 12


def test_where_the_system_cant_close_it_in_no_agents_script_is_kept_or_run(
        service: Service, place: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows: low integrity doesn't keep a script from network drives, where raw data can be."""
    service.scripts.save("earlier", SCRIPT)
    monkeypatch.setattr("helab.headless.barrier.can_be_whole", lambda: False)
    for work in (lambda: service.save_script("new", SCRIPT, ""), lambda: service.list_analyses("agent:earlier"),
                 lambda: service.run_analysis(f"{place[1]}/run a", "agent:earlier", "", {}, "numbers")):
        error = refused(work)
        assert error.code == "barrier" and "network drives" in error.message
    listed = service.list_scripts().value
    assert listed["may_write"] is False and "Windows" in listed["why_not"] and service.scripts.names() == ["earlier"]
    assert service.run_analysis(f"{place[1]}/run a", COUNTS, "", {}, "numbers").value["state"] == "completed"


def test_the_compute_process_itself_refuses_an_unread_script_there(headless: Headless, tmp_path: Path) -> None:
    """Whoever asks: the process that would run it looks at the barrier it has."""
    root, _ = drive(tmp_path / "drive")
    scripts, _ = my_scripts(tmp_path / "scripts")
    request = RunRequest(str(root / "open" / "run a"), "", folder=str(scripts), unread=True)
    if barrier.can_be_whole():
        assert headless.run(request).answer["run"]["shots_used"] == 12
    else:
        assert refused(lambda: headless.run(request)).code == "barrier"
        assert refused(lambda: headless.catalogue(str(scripts), unread=True)).code == "barrier"
        assert headless.run(replace(request, unread=False)).answer["run"]["shots_used"] == 12
    assert not barrier.Barrier("low integrity level", writes=True).whole and barrier.Barrier("x", writes=True, reads=True).whole


def test_a_persons_script_folder_runs_only_when_ticked(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    mine = tmp_path / "my scripts"
    mine.mkdir()
    (mine / "mine.py").write_text(SCRIPT, encoding="utf-8")
    name = f"{script_folder_id(str(mine))}:quick.mine.atoms"
    folder = allow_only(root / "open", uuid)
    assert refused(lambda: service.run_analysis(f"{folder}/run a", name, "", {}, "numbers")).code == "not_found"
    folder = allow_only(root / "open", uuid, scripts=(mine,))
    listed = service.list_analyses("").value
    assert name in {item["analysis"] for item in listed["analyses"]} and str(mine) not in replies.text_of(listed)
    assert service.list_analyses(name).value["origin"] == "yours"
    value = service.run_analysis(f"{folder}/run a", name, "", {}, "numbers").value
    assert value["analysis"]["origin"] == "yours" and value["outputs"][0]["rows"] == 12
    assert sorted(item.name for item in mine.iterdir()) == ["mine.py"]


def test_scripts_are_kept_by_version_and_name_no_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scripts = AgentScripts(tmp_path / "scripts")
    for name in ("", "../x", "a/b", "A", "1a", "a" * 41, "example", "con", "nul", "com1", "con.py", "a\n"):
        with pytest.raises(ScriptProblem):
            scripts.save(name, "x = 1")
        assert scripts.versions(name) == []
    assert not (tmp_path / "scripts").exists()
    for source in ("", "  \n", "x" * 200_001):
        with pytest.raises(ScriptProblem):
            scripts.save("a", source)
    first = scripts.save("a", "x = 1\r\n", "n" * 900)
    assert (first.number, len(first.note)) == (1, 500)
    assert (first.folder / "a.py").read_bytes() == b"x = 1\r\n"
    (scripts.folder / "a" / "1" / "note.json").write_text("{")  # (Damaged: not offered, its number not used again.)
    assert scripts.names() == [] and scripts.save("a", "x = 2").number == 2
    assert scripts.find("a").number == 2
    with pytest.raises(ScriptProblem):
        scripts.find("a", 1)
    monkeypatch.setattr("helab_agent.scripts.MOST_VERSIONS", 2)
    with pytest.raises(ScriptProblem, match="another name"):
        scripts.save("a", "x = 3")
    monkeypatch.setattr("helab_agent.scripts.MOST_NAMES", 1)
    with pytest.raises(ScriptProblem, match="new version"):
        scripts.save("b", "x = 3")


def test_jobs_run_in_order_and_the_oldest_results_go() -> None:
    jobs, gate = Jobs(lambda result: 100 * 2 ** 20 if result == "big" else 0), threading.Event()
    order: list[int] = []
    try:
        def holding(cancel: threading.Event, progress: Any) -> None:
            progress({"read": 1})
            gate.wait(10)
            order.append(0)

        def noting(number: int) -> Any:
            return lambda cancel, progress: order.append(number)
        first = jobs.add(holding)
        limit = time.monotonic() + 10
        while first.state != "running" and time.monotonic() < limit:
            time.sleep(0.01)
        rest = [jobs.add(noting(number)) for number in range(1, WAITING + 1)]
        assert refused(lambda: jobs.add(lambda cancel, progress: None)).details["jobs"] == [job.id for job in rest]
        jobs.stop(rest[1])
        assert rest[1].done.is_set() and rest[1].error is not None and rest[1].error.code == "cancelled"
        gate.set()
        assert rest[-1].done.wait(10) and order == [0, 1, 3, 4] and first.progress == {"read": 1}
        broken = jobs.add(lambda cancel, progress: 1 // 0)
        assert broken.done.wait(10) and broken.error is not None and "ZeroDivision" not in broken.error.message
        big = [jobs.add(lambda cancel, progress: "big") for _ in range(3)]
        assert big[-1].done.wait(10)
        assert refused(lambda: jobs.find(big[0].id)).code == "not_found" and jobs.find(big[1].id) is big[1]
        # A long run isn't dropped for jobs that were cancelled while it ran.
        gate.clear()
        long = jobs.add(lambda cancel, progress: gate.wait(10))
        for _ in range(KEPT + 2):
            jobs.stop(jobs.add(lambda cancel, progress: None))
        gate.set()
        assert long.done.wait(10) and jobs.find(long.id) is long
        for _ in range(KEPT + 2):
            assert jobs.add(lambda cancel, progress: 1).done.wait(10)
        assert refused(lambda: jobs.find(big[1].id)).code == "not_found"
    finally:
        gate.set()
        jobs.close()
    assert refused(lambda: jobs.add(lambda cancel, progress: None)).code == "cancelled"


def table(rows: int, columns: int) -> tuple[dict[str, Any], dict[str, Any]]:
    arrays = {f"c{number}": np.linspace(0, 1, rows) / 3 * 1e-7 + number for number in range(columns)}
    return ({"kind": "table", "name": "t", "meaning": "", "rows": rows,
             "columns": [{"name": name, "unit": "s", "meaning": "", "array": name} for name in arrays]}, arrays)


@pytest.mark.parametrize(("rows", "columns"), [(3, 2), (5000, 2), (5000, 60), (40, 400)])
def test_pages_hold_every_row_once_and_stay_short(rows: int, columns: int) -> None:
    item, arrays = table(rows, columns)
    first = replies.output_page(item, arrays, 1)
    given = [first] + [replies.output_page(item, arrays, page) for page in range(2, first["pages"] + 1)]
    assert sum(len(page["values"]) for page in given) == rows
    assert all(len(replies.text_of(replies.fitted(page))) <= replies.MOST for page in given)
    assert columns > 100 or not any("cut" in replies.fitted(page) for page in given)
    assert given[-1]["values"][-1][0] == pytest.approx(float(arrays["c0"][-1]), rel=1e-7)


def test_numbers_that_are_none_are_counted_and_a_grid_says_its_order() -> None:
    arrays = {"x": np.array([1.0, 2.0, 3.0]), "y": np.array([5.0, 6.0]), "z": np.array([[1, np.nan, 3], [np.inf, 5, 6.123456789]])}
    grid = {"kind": "grid", "name": "g", "meaning": "", "shape": [2, 3],
            **{axis: {"name": axis, "unit": "m", "meaning": "", "array": axis} for axis in "xyz"}}
    page = replies.output_page(grid, arrays, 1)
    assert page["z_rows"] == [[1.0, None, 3.0], [None, 5.0, 6.1234568]] and page["not_a_number"] == 2
    json.loads(replies.text_of(page))


def test_the_first_reply_stays_short_whatever_came_out() -> None:
    outputs: list[dict[str, Any]] = []
    arrays: dict[str, Any] = {}
    for number in range(20):
        item, own = table(3000, 8)
        outputs.append({**item, "name": f"t{number}", "columns": [{**column, "array": f"{number}{column['array']}"} for column in item["columns"]]})
        arrays |= {f"{number}{name}": values for name, values in own.items()}
    outputs.append({"kind": "value", "name": "v", "meaning": "", "type": "json", "unit": "", "value": "x" * 100_000})
    answer = {"outputs": outputs, "notes": ["n" * 5000] * 50, "printed": "p" * 9000,
              "run": {"left_out": {"raw_without_txy": list(range(5000))}, "with_unreadable_rows": []}}
    overview = {"state": "completed", **replies.overview(answer, arrays)}
    first = overview["outputs"][0]
    assert "page" not in first and len(first["values"]) == 10 and "10 of 3,000 rows" in first["shown"] and "from page 1" in first["shown"]
    long: dict[str, Any] = {"a": ["b" * 90_000], "m": {str(number): "c" for number in range(90_000)}}
    for reply in (overview, replies.error_reply(HeadlessError("failed", "m" * 9000, long)), {"state": "completed", "job": "j1", "deep": [[[long]]]},
                  {"state": "completed", **{f"n{number}": 1 for number in range(90_000)}}):
        assert len(replies.text_of(replies.fitted(reply))) <= replies.MOST and replies.fitted(reply)["state"] in ("completed", "failed")


def test_a_reply_that_fits_is_left_alone_and_any_text_can_be_sent() -> None:
    reply = {"a": [1, 2.5, None, True, "é"]}
    assert replies.fitted(reply) == reply and "cut" in replies.fitted({"a": "x" * 40_000})
    assert json.loads(replies.text_of({"v": "a\ud800b"})) == {"v": "a?b"}


@pytest.mark.parametrize(("values", "told"), [
    (np.array([1766000123.4, 1766000124.4]), [1766000123.4, 1766000124.4]), (np.array([1 / 3, 1.0]), [0.33333333, 1.0]),
    (np.array([1 / 3]), [0.33333333]), (np.array([np.nan, np.inf]), [None, None]), (np.array([3, 2 ** 60 + 1]), [3, 2 ** 60 + 1]),
    (np.array([True, False]), [True, False]), (np.array([b"a", b"\xff"]), ["a", "\ufffd"]), (np.array([0.5], dtype=np.longdouble), [0.5]),
    (np.array([], dtype=float), [])])
def test_a_column_keeps_what_tells_its_values_apart(values: Any, told: list[Any]) -> None:
    given = replies.plain(values)
    assert given == told and [type(value) for value in given] == [type(value) for value in told]
    json.dumps(given)


@needs_whole
def test_replies_say_no_place_and_quote_no_line_of_a_persons_script(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "SECRETPARENT")
    mine = tmp_path / "my scripts"
    mine.mkdir()
    (mine / "bad.py").write_text(f"GAIN = open({str(tmp_path / 'private gain.txt')!r}).read()  # secret comment\n", encoding="utf-8")
    (mine / "mine.py").write_text(SCRIPT.replace("    return", "    raise ValueError('went wrong')  # secret comment\n    return"), encoding="utf-8")
    run = f"{allow_only(root / 'open', uuid, scripts=(mine,))}/run a"
    spy = SCRIPT.replace("    return", "    import os, sys, tempfile\n    print(os.getcwd(), __file__, sys.prefix, tempfile.gettempdir())\n    return")
    service.save_script("spy", spy, "")
    key = """from helab.analysis.outputs import ResultValue
from helab.scripts.base import DatasetAnalysis
class Key(DatasetAnalysis):
    def get_metadata(self): return self.create_metadata("Key", "", "Agent", __file__, "key", "1")
    def get_actions(self): return ["Run"]
    def compute(self, action_name, context): return context.view.identity
    def result_outputs(self, action_name, data): return [ResultValue("key", data.root_key), ResultValue("all", repr(data))]
    def render(self, result, parent=None): raise RuntimeError
"""
    service.save_script("key", key, "")
    told: list[Any] = [service.list_analyses("").value]
    listed = next(item["analysis"] for item in told[0]["analyses"] if item["analysis"].startswith("scripts-"))
    missing = refused(lambda: service.run_analysis(run, listed.split(":")[0] + ":no.such", "", {}, "numbers"))
    assert missing.code == "bad_request" and "bad.py" in json.dumps(missing.details["errors"])
    told.append({"message": missing.message, **missing.details})
    error = refused(lambda: service.run_analysis(run, f"{script_folder_id(str(mine))}:quick.mine.atoms", "", {}, "numbers"))
    told += [error.to_json(), service.run_analysis(run, "agent:spy", "", {}, "numbers").value]
    found = service.run_analysis(run, "agent:key", "", {}, "numbers").value
    text = replies.text_of(service.clean([*told, found]))
    assert "went wrong" in text and "bad.py" in text and "mine.py" in text  # (What it needs is there.)
    for secret in ("secret comment", "SECRETPARENT", str(tmp_path), app_folder(), os.path.expanduser("~") + os.sep, uuid):
        assert secret not in text, secret
    assert re.fullmatch("root://[0-9a-f]{16}", next(item["value"] for item in found["outputs"] if item["name"] == "key"))


@needs_whole
def test_a_script_that_hangs_as_it_loads_can_be_stopped(service: Service, place: tuple[Path, str]) -> None:
    service.wait = 1.0
    saved = service.save_script("hangs", "import time\ntime.sleep(1000)\n" + SCRIPT, "").value
    assert saved["state"] == "running"
    started = time.monotonic()
    assert service.cancel_run(saved["job"]).value["state"] == "cancelled" and time.monotonic() - started < 5
    service.wait = 45.0
    assert service.save_script("fine", SCRIPT, "").value["loads"]


def test_a_bundled_analysis_is_never_called_the_persons(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    mine = tmp_path / "scripts"
    mine.mkdir()
    (mine / "mine.py").write_text(SCRIPT, encoding="utf-8")
    run = f"{allow_only(root / 'open', uuid, scripts=(mine,))}/run a"
    assert "no analysis" in refused(lambda: service.run_analysis(run, f"{script_folder_id(str(mine))}:{COUNTS}", "", {}, "numbers")).message


def test_a_page_that_cant_be_saved_or_drawn_leaves_the_numbers(service: Service, place: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*given: Any) -> str:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(service_module, "save_page", fail)
    value = service.run_analysis(f"{place[1]}/run a", COUNTS, "", {}, "interactive").value
    assert value["outputs"] and "page" not in value and any("No space left" in note for note in value["notes"])


def test_every_call_is_logged_and_a_full_disk_stops_nothing(tmp_path: Path) -> None:
    log = CallLog(tmp_path / "logs")
    log.write("client 1", "save_script", {"source": "x" * 9000, "name": "a\nb"}, "ok", 12, "0123456789ab")
    log.write("client 1", "list_folders", {}, "not_found", 3)
    lines = [json.loads(line) for line in next((tmp_path / "logs").iterdir()).read_text(encoding="utf-8").splitlines()]
    assert [line["tool"] for line in lines] == ["save_script", "list_folders"] and lines[0]["result_id"] == "0123456789ab"
    assert len(lines[0]["input"]["source"]) < 2100
    (tmp_path / "file").write_text("")
    CallLog(tmp_path / "file").write("c", "t", {}, "ok", 1)


def test_the_agent_package_uses_only_helabs_two_doors() -> None:
    """``helab.headless`` and ``helab.plugins`` (and where the app folder and the updater's lock are)."""
    allowed = ("helab.headless", "helab.plugins", "helab.utils.app_dirs", "helab.utils.cache_locks")
    for path in Path(service_module.__file__).parent.glob("*.py"):
        if path.name == "example.py":  # (Never imported: a script, given to agents as text.)
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [item.name for item in node.names] if isinstance(node, ast.Import) else []
            for name in names:
                if name == "helab" or name.startswith("helab."):
                    assert name.startswith(allowed), f"{path.name} imports {name}"


__all__ = ["Reply", "os"]


def test_a_traceback_is_told_without_the_lines_it_quotes() -> None:
    group = "\n".join((
        "  + Exception Group Traceback (most recent call last):", '  |   File "mine.py", line 3, in <module>', "  |     raise ExceptionGroup(",
        "  |     + SECRET", "  | ExceptionGroup: two (2 sub-exceptions)", "  +-+---------------- 1 ----------------",
        '    | Traceback (most recent call last):', '    |   File "mine.py", line 9, in f', "    |     - SECRET", "    | ValueError: 1",
        "    +------------------------------------"))
    told = service_module.without_source(group + "\n    --SECRET\n    +SECRET")
    assert "SECRET" not in told and told.count("File") == 2 and "- 1 -" in told and told.endswith("-" * 36)
    plain = 'Traceback (most recent call last):\n  File "mine.py", line 1\n    x = (1\n    + SECRET)\nValueError: went wrong'
    assert service_module.without_source(plain).splitlines()[-1] == "ValueError: went wrong" and "SECRET" not in service_module.without_source(plain)


def test_replies_dont_need_helabs_settings_or_wait_for_a_drive(service: Service, place: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    def offline() -> Any:
        raise HeadlessError("offline", "HeLab works offline")
    monkeypatch.setattr(service.headless, "_settings", offline)
    root = str(place[0])
    assert root not in str(service.clean({"at": f"{root}/open"}))
    monkeypatch.setattr(service_module, "DRIVE_WAIT", 0.2)
    gate, real = threading.Event(), os.path.realpath

    def slow(path: Any, **more: Any) -> Any:
        if str(path).startswith(root):
            gate.wait(20)
        return real(path, **more)
    monkeypatch.setattr(os.path, "realpath", slow)
    monkeypatch.setattr(os.path, "isdir", lambda path: gate.wait(20))
    try:
        started = time.monotonic()
        for _ in range(3):
            assert service.list_folders().value["folders"][0]["reachable"] is False
            assert root not in str(service.clean({"at": f"{root}/open"}))
        assert time.monotonic() - started < 3
    finally:
        gate.set()


@needs_whole
def test_a_script_that_ends_the_process_says_nothing_of_its_lines(service: Service, tmp_path: Path) -> None:
    root, uuid = drive(tmp_path / "drive")
    folder, analysis = my_scripts(tmp_path / "scripts", "import os, sys\nsys.stderr.write('SECRET line')\nsys.stderr.flush()\nos._exit(3)\n" + SCRIPT)
    allow_only(root / "open", uuid, scripts=(folder,))
    for ask in (analysis, ""):
        try:
            told = replies.text_of(service.list_analyses(ask).value)
        except HeadlessError as error:
            told = error.message + str(error.details)
        assert "SECRET" not in told and "ended by itself" in told


def test_a_place_is_taken_out_in_every_form_a_text_has_it() -> None:
    place = "C:\\Users\\tony lab"
    for text in (f"in {place}\\x", f"No such file: {place + chr(92) + 'x'!r}", "file:///C:/Users/tony%20lab/x", "C:/Users/tony lab/x",
                 "C%3A/Users/tony%20lab/x"):
        assert "tony" not in service_module.scrub(text, [place]), text


def test_looks_at_once_all_get_the_one_answer(service: Service) -> None:
    from concurrent.futures import ThreadPoolExecutor
    asked: list[int] = []

    def work() -> bool:
        asked.append(1)
        time.sleep(0.05)
        return True
    with ThreadPoolExecutor(8) as many:
        for _ in range(10):
            before = len(asked)
            assert all(many.map(lambda _: service._soon("x", work, False), range(8))) and len(asked) - before <= 3

    def wrong() -> bool:
        raise ValueError("no")
    assert service._soon("x", wrong, False) is False and service._soon("x", work, False) is True


def test_a_key_in_a_script_names_no_folder_above_the_run(service: Service, tmp_path: Path) -> None:
    if not barrier.can_be_whole():
        pytest.skip("agents' scripts don't run here")
    root, uuid = drive(tmp_path / "drive")
    (root / "open").rename(root / "Secret grant")
    folder = allow_only(root / "Secret grant", uuid)
    source = SCRIPT.replace("    return", "    import glob, sys\n    for name in glob.glob(sys.argv[-1] + '/*') + [__file__]: print(name)\n"
                            "    import os\n    base = os.environ['TMPDIR'].split('/compute-')[0]\n"
                            "    for name in glob.glob(base + '/runs/*/run.json'): print(open(name).read())\n    return")
    service.save_script("reads", source, "")
    answer = service.run_analysis(f"{folder}/run a", "agent:reads", "", {}, "numbers").value
    assert '"shots"' in answer["printed"] and "Secret" not in str(answer)

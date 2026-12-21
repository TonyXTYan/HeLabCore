"""Check the example shipped in a local HeLab build. Run with the build venv's Python."""
from __future__ import annotations

import argparse
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

import numpy as np

EXPECTED = ((1, 12, 100), (2, 24, 120), (3, 18, 110))


def check_example(app: Path, work: Path) -> None:
    """Exercise the frozen loader and the tutorial import probe outside the checkout."""
    bundle = app.parent.parent / "Frameworks" if sys.platform == "darwin" else app.parent / "_internal"
    example = bundle / "helab/resources/examples/Synthetic shots"
    guide = bundle / "helab/manual/getting-started"
    assert "HeLab-example.zip" in (guide / "example.html").read_text(encoding="utf-8")
    env = dict(os.environ, HELAB_TEST_SETTINGS_FILE=str(work / "settings.ini"), QT_QPA_PLATFORM="offscreen")
    for key, folder in (("HELAB_APP_DIR_OVERRIDE", "app"), ("HELAB_DIR_CACHES_OVERRIDE", "caches"),
                        ("HELAB_DIR_TEMPS_OVERRIDE", "temps"), ("MPLCONFIGDIR", "mpl")):
        (work / folder).mkdir()
        env[key] = str(work / folder)

    scripts = work / "Shared scripts"
    scripts.mkdir()
    with ZipFile(guide / "HeLab-example.zip") as archive:
        for shot, _, _ in EXPECTED:
            name = f"d_txy_forc{shot}.txt"
            assert archive.read(f"HeLab-example/Synthetic shots/{name}").decode() == (example / name).read_text()
        (scripts / "mean_t.py").write_bytes(archive.read("HeLab-example/scripts/mean_t.py"))

    # Never change the bundled files' timestamps to get past the normal settling check.
    newest = max(p.stat().st_mtime for p in example.glob("d_txy_forc*.txt"))
    time.sleep(max(0.0, min(6.0, newest + 5.1 - time.time())))
    output = work / "shots"
    output.mkdir()
    request, response = work / "request.json", work / "load.jsonl"
    request.write_text(json.dumps({"operation": "load", "path": str(example), "output": str(output)}),
                       encoding="utf-8")
    subprocess.run([app, "--helab-io-helper", request, response], cwd=work, env=env, check=True, timeout=120)
    events = [json.loads(line) for line in response.read_text(encoding="utf-8").splitlines()]
    assert events[-1]["kind"] == "done", events[-1]
    assert len(list(output.glob("*.npy"))) == len(EXPECTED)
    for shot, count, mean_ms in EXPECTED:
        data = np.load(output / f"{shot}.npy", allow_pickle=False)
        assert data.shape == (count, 3), (shot, data.shape)
        np.testing.assert_allclose(data[:, 0].mean() * 1000, mean_ms, rtol=0, atol=0.001)
    print("Frozen loader verified (shot, events, mean ms)", EXPECTED)

    # A successful folder probe alone can hide a Python import error. Instrument
    # only the scratch copy so the probe also confirms the documented action.
    with (scripts / "mean_t.py").open("a", encoding="utf-8") as script:
        script.write("\nfrom pathlib import Path\n"
                     "if 'Plot' in MeanArrivalTime().get_actions():\n"
                     "    Path('plot-action').touch()\n")
    for trial in ("cold", "warm"):
        response = work / f"{trial}.jsonl"
        subprocess.run([app, "--helab-script-probe", scripts, response], cwd=work, env=env, check=True, timeout=120)
        events = [json.loads(line) for line in response.read_text(encoding="utf-8").splitlines()]
        done = next(event for event in events if event["kind"] == "done")
        print(trial, done)
        assert done["loaded"] and done["seconds"] < 10, done
        assert (work / "plot-action").exists(), "The example's Plot action could not be imported"
        (work / "plot-action").unlink()

    # Run the two editable templates inside the frozen probe, including the
    # real rendering backend. A neighbouring file must never be imported.
    sources = runpy.run_path(str(Path(__file__).resolve().parents[1] / "helab/scripts/templates.py"))
    (scripts / "unselected.py").write_text("from pathlib import Path\nPath('unselected').touch()\n")
    for key, symbol in (("CLASS", "MeanArrivalTime"), ("FUNCTION", "mean_time")):
        name = f"quick_{key}.py"
        (scripts / name).write_text(sources[key] + f"""
from pathlib import Path
import numpy as np
from helab.analysis.dataset_view import build_view
from helab.analysis.parameters import effective
from helab.analysis.results import AnalysisContext, AnalysisResult
from helab.utils.folder_cache import Dataset

data = {{i: np.load(f"shots/{{i}}.npy", allow_pickle=False) for i in (1, 2, 3)}}
view = build_view(Dataset("example", "synthetic", data, {{}}, 0))
script = {symbol}()
for first, expected in ((1, [100, 120, 110]), (2, [120, 110])):
    params = effective(script.parameters("Plot"), {{"first_shot": first}})
    ctx = AnalysisContext("example", "Plot", view, params, script.get_metadata().identity())
    result = AnalysisResult.of(ctx, "completed", script.compute("Plot", ctx))
    pane = script.render(result)
    curve, = pane.listDataItems()
    x, y = curve.getData()
    np.testing.assert_array_equal(x, list(range(first, 4)))
    np.testing.assert_allclose(y, expected, atol=0.001, rtol=0)
    pane.close()
Path("{key}.ok").touch()
""", encoding="utf-8")
        response = work / f"{key}.jsonl"
        subprocess.run([app, "--helab-script-probe", scripts, response, json.dumps([name])],
                       cwd=work, env=env, check=True, timeout=120)
        assert not (work / "unselected").exists()
        assert (work / f"{key}.ok").exists(), f"{key} template failed to draw the example"
        print("Frozen Quick Script verified", key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    with TemporaryDirectory(prefix="helab-example-") as scratch:
        check_example(parser.parse_args().executable.resolve(), Path(scratch))

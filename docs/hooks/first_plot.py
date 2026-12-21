"""Build the downloadable example from the bundled shots and the actual script tutorial."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
from typing import Any
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
GUIDE = "getting-started/example.md"


def example_zip() -> bytes:
    """Only the reviewed files below, even if a developer added local files beside them."""
    guide = (ROOT / "docs" / GUIDE).read_text(encoding="utf-8")
    tutorial = (ROOT / "docs/how-to/write-a-script.md").read_text(encoding="utf-8")
    script = tutorial.split("## A complete example\n", 1)[1].split("```python\n", 1)[1].split("\n```", 1)[0]
    profile = json.loads((ROOT / "helab/convert/builtin_profiles/matlab-2019.json").read_text(encoding="utf-8"))
    profile.update(name="tutorial-detector", tag="", calibrated=False,
                   notes="Uncalibrated example for practising profile import. The synthetic shots are already TXY.")
    shots = ROOT / "helab/resources/examples/Synthetic shots"
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        def add(name: str, text: str) -> None:
            archive.writestr(ZipInfo("HeLab-example/" + name), text.encode("utf-8"))

        add("README.md", guide)
        add("scripts/mean_t.py", script + "\n")
        add("profiles/tutorial-detector.json", json.dumps(profile, indent=2) + "\n")
        add("reference.csv", "shot_id,events,mean_t_ms\n1,12,100\n2,24,120\n3,18,110\n")
        for shot in (1, 2, 3):
            name = f"d_txy_forc{shot}.txt"
            add("Synthetic shots/" + name, (shots / name).read_text(encoding="utf-8"))
    return output.getvalue()


def on_files(files: Any, config: Any) -> None:
    """Include the same archive in the web manual and its offline copy."""
    from mkdocs.structure.files import File
    files.append(File.generated(config, "getting-started/HeLab-example.zip", content=example_zip()))


def on_page_markdown(markdown: str, page: Any, config: Any, files: Any) -> str:
    if page.file.src_uri == GUIDE:
        title, body = markdown.split("\n", 1)
        return title + "\n\n[Download the example ZIP](HeLab-example.zip) · Extract it before use.\n" + body
    return markdown


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the same synthetic example ZIP as the manual.")
    parser.add_argument("destination", type=Path, help="New ZIP file to create")
    destination = parser.parse_args().destination
    content = example_zip()
    try:
        with destination.open("xb") as stream:
            stream.write(content)
    except OSError as error:
        parser.error(str(error))
    print(destination)

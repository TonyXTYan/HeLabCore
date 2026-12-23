"""Interactive pages: a run's figures as a page a person opens in a browser, with zoom and values on hover.

Kept in the plugin's own folder (``results/``) until the person removes them: HeLab deletes none, and makes no more once
there are ``MOST_PAGES``. Plotly's JavaScript comes from the plotly package
HeLab already has and is copied there once, so a page needs no network, and its policy lets it load nothing from
elsewhere."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import hashlib
import html
import json
from pathlib import Path
import re
import secrets
import shutil
from typing import Any

MOST_PAGES = 500
PAGE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{12}(-\d+)?\.html")
POLICY = "default-src 'none'; script-src 'self' 'unsafe-inline' file:; style-src 'unsafe-inline'; img-src data: blob:"
TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width">
<title>{title}</title>
<style>
body {{ font: 15px/1.45 system-ui, sans-serif; margin: 1.5rem auto; max-width: 70rem; padding: 0 1rem; }}
.figure {{ height: 30rem; margin: 1.5rem 0 0.25rem; }} .meaning {{ color: #555; margin: 0 0 1.5rem; }}
dl {{ display: grid; grid-template-columns: max-content 1fr; gap: 0.2rem 1rem; }} dt {{ font-weight: 600; }} dd {{ margin: 0; }}
</style>
<script src="{script}"></script></head>
<body><h1>{title}</h1>{origin}
<dl>{facts}</dl>
{figures}
<script type="application/json" id="figures">{data}</script>
<script>
JSON.parse(document.getElementById("figures").textContent).forEach(function (figure, number) {{
  Plotly.newPlot("figure" + number, figure.data, Object.assign({{margin: {{t: 40}}}}, figure.layout), {{responsive: true, displaylogo: false}});
}});
</script></body></html>
"""


class PagesFull(Exception):
    """The results folder holds as many pages as it may."""


def _plotly(folder: Path) -> str:
    """The name of Plotly's JavaScript in ``folder``, copied there unless it is. Named by its content: a page keeps the
    one it was made with, and the packaged app holds no version of its packages."""
    import importlib.util
    spec = importlib.util.find_spec("plotly")  # (Its folder; nothing of it is imported.)
    assert spec is not None and spec.submodule_search_locations
    source = Path(list(spec.submodule_search_locations)[0]) / "package_data" / "plotly.min.js"
    name = f"plotly-{hashlib.sha256(source.read_bytes()).hexdigest()[:12]}.min.js"
    if not (folder / name).is_file():
        temporary = folder / f".{name}.{secrets.token_hex(4)}"
        shutil.copyfile(source, temporary)
        temporary.replace(folder / name)
    return name


def save_page(folder: Path, answer: Mapping[str, Any], figures: Sequence[Mapping[str, Any]], now: datetime | None = None) -> str:
    """Write the page of a finished run's ``figures`` and give its file's name. ``PagesFull`` at ``MOST_PAGES``."""
    if re.fullmatch("[0-9a-f]{12}", str(answer["result_id"])) is None:
        raise ValueError("not a result's ID")  # (It names the file.)
    folder.mkdir(parents=True, exist_ok=True)
    if sum(1 for item in folder.iterdir() if PAGE.fullmatch(item.name)) >= MOST_PAGES:
        raise PagesFull(f"the results folder holds {MOST_PAGES} pages already. The person can delete those they don't need: "
                        "Settings › Plugins › Open results folder")
    script = _plotly(folder)
    analysis, run = answer["analysis"], answer["run"]

    def text(value: object) -> str:
        return html.escape(str(value))
    facts = {"Run": f"{run['name']} · shots {run['shots']}", "Analysis": f"{analysis['id']} · {answer['action']} · version "
             f"{analysis['version']} · file SHA-256 {str(analysis['file_sha256'])[:16]}",
             "Settings": ", ".join(f"{name} = {value}" for name, value in answer["settings"].items()) or "none",
             "Constants": ", ".join(f"{item['name']} = {item['value']} {item['unit']} ({item['from']})" for item in answer["constants"])
             or "none used", "Result ID": answer["result_id"], "Numbers SHA-256": answer["data_sha256"],
             "Notes": " · ".join(answer["notes"]) or "none"}
    origin = "" if analysis["origin"] == "bundled" else (
        "<p><strong>" + text("From a script an AI agent wrote: not one of HeLab's analyses." if analysis["origin"] == "agent"
                             else "From a script in one of your folders.") + "</strong></p>")
    # (``<`` as an escape, so nothing in the data can end the script element.)
    data = json.dumps([figure["figure"] for figure in figures], allow_nan=False).replace("<", "\\u003c")
    page = TEMPLATE.format(
        policy=html.escape(POLICY), title=text(f"{analysis['title']} · {run['name']}"), script=text(script), origin=origin, data=data,
        facts="".join(f"<dt>{text(name)}</dt><dd>{text(value)}</dd>" for name, value in facts.items()),
        figures="\n".join(f'<div class="figure" id="figure{number}"></div><p class="meaning">{text(figure["meaning"])}</p>'
                          for number, figure in enumerate(figures)))
    base = f"{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}-{answer['result_id']}"
    name, number = f"{base}.html", 2
    while (folder / name).exists():
        name, number = f"{base}-{number}.html", number + 1
    (folder / name).write_text(page, encoding="utf-8", errors="replace")
    return name

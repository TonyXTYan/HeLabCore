"""A finished run as a reply an agent can read: plain values, rounded far below what they can mean, about ``CHARACTERS`` at
most and never over ``MOST``, whatever a script returned."""
from __future__ import annotations

from collections.abc import Mapping
import json
import math
from typing import Any

from helab.headless.errors import HeadlessError

CHARACTERS = 24_000
MOST = 32_000
CELL = 500
ROWS = 500
OVERVIEW = 12_000  # (Of table numbers in a run's first reply.)
HEAD = 10
TEXT = 4_000


def text_of(reply: Mapping[str, Any]) -> str:
    """The reply as it is sent. (A half of a surrogate pair, which a script's text can hold, can't be: it becomes ``?``.)"""
    text = json.dumps(reply, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8", "replace").decode("utf-8")


def fitted(reply: Mapping[str, Any]) -> dict[str, Any]:
    """The reply, its long texts and lists shortened, and that said, when it would be over ``MOST``."""
    if len(text_of(reply)) <= MOST:
        return dict(reply)
    for text, items in ((2_000, 200), (500, 100), (200, 50), (80, 20), (40, 8), (20, 4)):
        short = {**_shortened(reply, text, items, 0), "cut": f"This reply was too long. Every text is cut at {text} characters, every "
                 f"list and mapping at {items} items."}
        if len(text_of(short)) <= MOST:
            return short
    return {name: reply[name] for name in ("state", "job", "result_id", "error") if name in reply} | {
        "cut": "This reply was far too long to give. Let the script return less."}


def _shortened(value: Any, text: int, items: int, depth: int) -> Any:
    if isinstance(value, str):
        return cut(value, text)
    if depth > 12:
        return None
    if isinstance(value, Mapping):
        return {cut(str(name), text): _shortened(item, text, items, depth + 1) for name, item in list(value.items())[:max(items, 30 if depth < 1 else 0)]}
    if isinstance(value, (list, tuple)):
        return [_shortened(item, text, items, depth + 1) for item in value[:items]]
    return value


def digits(values: Any) -> int:
    """How many significant figures tell a column's values apart: 8, and more for large values close together (times of
    day in s: 10 figures of 1.7e9 are 1 s), at most 17, which is all of a double."""
    import numpy as np
    if values.dtype.kind != "f" or not values.size:
        return 8
    finite = values[np.isfinite(values)].astype(float)
    largest = float(np.max(np.abs(finite), initial=0.0))
    spread = float(np.ptp(finite)) if finite.size else 0.0
    return 8 if not largest or not spread else int(min(17, max(8, math.ceil(math.log10(largest) - math.log10(spread)) + 6)))


def plain(values: Any, part: slice = slice(None)) -> list[Any]:
    """A part of a column as JSON has it, rounded as the whole column needs (so its pages agree); NaN and infinity are None,
    a long text is cut."""
    kind = values.dtype.kind
    if kind == "f":
        figures = digits(values)

        def rounded(value: Any) -> Any:
            if isinstance(value, list):
                return [rounded(item) for item in value]
            return float(f"{value:.{figures}g}") if math.isfinite(value) else None
        found: list[Any] = rounded(values[part].astype(float).tolist())
        return found
    if kind in "SU":
        return [cut(value.decode("utf-8", "replace") if isinstance(value, bytes) else value, CELL) for value in values[part].tolist()]
    listed: list[Any] = values[part].tolist()
    return listed


def cut(text: str, most: int = TEXT) -> str:
    """``text``, shortened to ``most`` characters."""
    return text if len(text) <= most else f"{text[:most]}… ({len(text) - most:,} characters more)"


def _page_rows(columns: list[Any]) -> int:
    """How many rows make a page: a fixed number for a table, so its pages don't move."""
    width = sum(min(CELL, column.dtype.itemsize // (4 if column.dtype.kind == "U" else 1)) + 3 if column.dtype.kind in "SU"
                else digits(column) + 9 for column in columns)
    return max(1, min(ROWS, (CHARACTERS - 4_000) // max(1, width)))


def _heads(columns: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{name: column[name] for name in ("name", "unit", "meaning") if column[name] or name == "name"} for column in columns]


def _count_nulls(rows: list[list[Any]]) -> dict[str, int]:
    nulls = sum(value is None for row in rows for value in row)
    return {"not_a_number": nulls} if nulls else {}


def output_page(item: Mapping[str, Any], arrays: Mapping[str, Any], page: int) -> dict[str, Any]:
    """One page of an output's numbers."""
    if item["kind"] == "value":
        if len(text_of({"value": item["value"]})) > CHARACTERS - 2_000:
            raise HeadlessError("too_large", "This value is too long for a reply. Let the script return a table, or less.")
        return dict(item)
    if item["kind"] == "grid":
        x, y, z = (arrays[item[axis]["array"]] for axis in ("x", "y", "z"))
        if len(x) > 700:
            raise HeadlessError("too_large", f"This grid has {len(x):,} bins along x: too many for a reply. Ask for a picture, "
                                             "or for fewer bins.")
        width = digits(z.ravel()) + 9
        size = max(1, min(ROWS, (CHARACTERS - 4_000 - 17 * len(x)) // (width * (len(x) + 1))))
        pages = max(1, -(-len(y) // size))
        _in_range(page, pages)
        part = slice((page - 1) * size, page * size)
        rows = plain(z, part)
        return {"kind": "grid", "name": item["name"], "meaning": item["meaning"], "x": _heads([item["x"]])[0],
                "y": _heads([item["y"]])[0], "z": _heads([item["z"]])[0], "shape": item["shape"], "page": page, "pages": pages,
                "x_values": plain(x), "y_values": plain(y, part),
                "z_rows": rows, "order": "z_rows[i][j] is at y_values[i], x_values[j]", **_count_nulls(rows)}
    columns = [arrays[column["array"]] for column in item["columns"]]
    size = _page_rows(columns)
    pages = max(1, -(-item["rows"] // size))
    _in_range(page, pages)
    rows = [list(row) for row in zip(*(plain(column, slice((page - 1) * size, page * size)) for column in columns), strict=True)]
    return {"kind": "table", "name": item["name"], "meaning": item["meaning"], "rows": item["rows"], "page": page, "pages": pages,
            "columns": _heads(item["columns"]), "values": rows, **_count_nulls(rows)}


def _in_range(page: int, pages: int) -> None:
    if not 1 <= page <= pages:
        raise HeadlessError("bad_request", f"There are pages 1 to {pages}.")


def overview(answer: Mapping[str, Any], arrays: Mapping[str, Any]) -> dict[str, Any]:
    """What was run and what came out: small tables whole, the first rows of larger ones, grids by their shape."""
    left = OVERVIEW
    outputs = []
    for item in answer["outputs"]:
        if item["kind"] == "table":
            first = output_page(item, arrays, 1)
            if first["pages"] > 1 or len(text_of(first)) > left:
                head, pages = first["values"][:HEAD if left > 0 else 0], first["pages"]
                first = {name: value for name, value in first.items() if name not in ("page", "pages", "not_a_number")} | {
                    "values": head, "shown": f"only the first {len(head)} of {item['rows']:,} rows. get_result with this table gives them "
                    f"all, from page 1 to {pages}"}
            left -= len(text_of(first))
            outputs.append(first)
        elif item["kind"] == "grid":
            outputs.append({"kind": "grid", "name": item["name"], "meaning": item["meaning"], "shape": item["shape"],
                            **{axis: _heads([item[axis]])[0] for axis in ("x", "y", "z")}, "shown": "ask with get_result and table"})
        elif item["kind"] == "value" and len(text_of(item)) > min(TEXT, max(left, 200)):
            outputs.append({name: value for name, value in item.items() if name != "value"}
                           | {"shown": "it is long: ask with get_result and table"})
        else:
            left -= len(text_of(item)) if item["kind"] == "value" else 0
            outputs.append(dict(item))
    reply = {name: value for name, value in answer.items() if name not in ("outputs", "notes", "printed")}
    reply["outputs"] = outputs
    reply["notes"] = [cut(note, 600) for note in answer["notes"][:20]]
    if answer.get("printed"):
        reply["printed"] = cut(answer["printed"], 2_000)
    run = dict(reply["run"])
    run["left_out"] = dict(run["left_out"])
    for place, name in ((run["left_out"], "raw_without_txy"), (run, "with_unreadable_rows")):
        if len(place[name]) > 100:
            place[name] = {"count": len(place[name]), "first": place[name][:100]}
    return {**reply, "run": run}


def error_reply(error: HeadlessError) -> dict[str, Any]:
    """A failure as a reply."""
    details = {name: cut(value) if isinstance(value, str) else value for name, value in error.details.items()}
    reply = {"state": "failed", "error": error.code, "message": cut(error.message, 1_000), **({"details": details} if details else {})}
    return reply

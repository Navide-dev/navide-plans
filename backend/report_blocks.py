"""Report blocks: structured figures a plan document carries as data.

An agent fills a ``plan-blocks`` JSON island with typed blocks (kpi, flow,
timeline, line, bars, cards, shots, evidence, callout); this module validates
them and renders each section of blocks into static HTML and inline SVG
between ``<!--rb:slot NAME ...-->`` and ``<!--/rb:slot NAME-->`` markers.

The output never contains a script, an event handler or an external resource:
every text is HTML-escaped, every attribute value the renderer writes is either
escaped text or a number it computed, colours are CSS variables (so the light
and dark themes both work), and images are only ``data:`` URIs. It runs under
the preview's ``default-src 'none'`` policy unchanged.

The ``plan-meta`` island is never read or written here, and a document without
a ``plan-blocks`` island is never touched.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import re
from datetime import datetime
from typing import Any, Callable

RENDERER_VERSION = "1.0"
BLOCK_TYPES = ("kpi", "flow", "timeline", "line", "bars", "cards", "shots", "evidence", "callout")
FIGURE_TYPES = frozenset({"flow", "timeline", "line", "bars", "shots"})
TONES = ("danger", "warn", "ok", "info", "muted", "accent")
TEMPLATES = ("investigation", "proposal", "release")
LONG_TEXT_CHARS = 120
FLOW_WRAP_DEFAULT = 4
IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

BLOCK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SECTION_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
ASSET_RE = re.compile(r"^assets/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*$")
DATA_URI_RE = re.compile(r"^data:image/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$")
PLAN_BLOCKS_RE = re.compile(
    r"<script\b[^>]*\s(?:id=\"plan-blocks\"|id='plan-blocks')[^>]*>([\s\S]*?)</script>",
    re.IGNORECASE,
)
PLAN_META_CLOSE_RE = re.compile(
    r"<script\b[^>]*\s(?:id=\"plan-meta\"|id='plan-meta')[^>]*>[\s\S]*?</script>[ \t]*\n?",
    re.IGNORECASE,
)
RB_CSS_RE = re.compile(r"<style\b[^>]*\bid=\"rb-css\"[^>]*>[\s\S]*?</style>[ \t]*\n?", re.IGNORECASE)
SLOT_RE = re.compile(
    r"<!--rb:slot (?P<name>[a-z][a-z0-9-]{0,31})(?: sha=(?P<sha>[0-9a-f]*))?-->"
    r"(?P<body>[\s\S]*?)<!--/rb:slot (?P=name)-->"
)
ERROR_RE = re.compile(r"<!--rb:error-->[\s\S]*?<!--/rb:error-->\n?")
HEADER_CLOSE_RE = re.compile(r"</header>[ \t]*\n?", re.IGNORECASE)
GOALS_SECTION_RE = re.compile(r"<section>\s*<h2>Goals</h2>[\s\S]*?</section>\s*", re.IGNORECASE)

E = html.escape

# Fields each block type accepts (besides id, type, section, title, caption).
COMMON_FIELDS = {"id", "type", "section", "title", "caption"}
TYPE_FIELDS: dict[str, set[str]] = {
    "kpi": {"items"},
    "callout": {"text", "tone"},
    "flow": {"nodes", "edges", "note", "noteTone", "wrap", "nodeWidth"},
    "timeline": {"events"},
    "line": {"x", "y", "series", "bands", "markers", "width", "height"},
    "bars": {"items", "unit", "max", "total", "width"},
    "cards": {"items"},
    "shots": {"mode", "items"},
    "evidence": {"items"},
}

# The three report templates: which sections they lay out (after the header's
# "top" slot), and what a document built from them must show at the top.
TEMPLATE_SECTIONS: dict[str, list[tuple[str, str]]] = {
    "investigation": [
        ("what", "Timeline · 發生了什麼"),
        ("cause", "Cause · 根因"),
        ("fixes", "Fixes · 要修的"),
        ("evidence", "Evidence · 證據"),
    ],
    "proposal": [
        ("why", "Goals · 為什麼要做"),
        ("approach", "Approach · 做法"),
        ("releases", "Releases · 分版與工時"),
    ],
    "release": [
        ("changes", "Changes · 改動"),
        ("shots", "Screenshots · 截圖報告"),
        ("status", "Verification · 驗證狀態"),
        ("evidence", "Evidence · 證據"),
    ],
}
TEMPLATE_TOP_HINT = {
    "investigation": "最上方放 kpi 數字列＋flow 連鎖圖（必填）",
    "proposal": "最上方放 flow 架構圖＋kpi 數字列",
    "release": "最上方放 kpi（改動數／CI／VM／鏡像）＋發版 timeline",
}
TEMPLATE_EYEBROW = {
    "investigation": "調查報告",
    "proposal": "提案書",
    "release": "發版報告書",
}


class BlocksError(ValueError):
    """The plan-blocks island is not valid JSON or not the expected shape."""


# ---------------------------------------------------------------- validation


class _Report:
    def __init__(self) -> None:
        self.errors: list[dict[str, str]] = []
        self.warnings: list[dict[str, str]] = []

    def error(self, path: str, message: str, fix: str) -> None:
        self.errors.append({"path": path, "message": message, "fix": fix})

    def warn(self, code: str, path: str, message: str) -> None:
        self.warnings.append({"code": code, "path": path, "message": message})


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_text(value: Any) -> bool:
    return isinstance(value, str)


def _text_or_num(value: Any) -> bool:
    return _is_text(value) or _is_num(value)


def _check_tone(report: _Report, path: str, value: Any) -> None:
    if value is not None and value not in TONES:
        report.error(path, f"unknown tone {value!r}", f"use one of: {', '.join(TONES)}")


def _check_text(report: _Report, path: str, value: Any, *, required: bool = False) -> None:
    if value is None:
        if required:
            report.error(path, "missing", "give a string")
        return
    if not _is_text(value):
        report.error(path, "must be a string", "give a string")


def _check_list(report: _Report, path: str, value: Any, *, required: bool = True) -> list[Any]:
    if value is None and not required:
        return []
    if not isinstance(value, list) or (required and not value):
        report.error(path, "must be a non-empty array", "give an array with at least one item")
        return []
    return value


def _check_record(report: _Report, path: str, value: Any) -> bool:
    if not isinstance(value, dict):
        report.error(path, "must be an object", "give an object")
        return False
    return True


def _check_long(report: _Report, path: str, value: Any) -> None:
    if isinstance(value, str) and len(value) > LONG_TEXT_CHARS:
        report.warn(
            "long-paragraph",
            path,
            f"{len(value)} characters; keep text under {LONG_TEXT_CHARS} or split it into cards or evidence",
        )


def parse_x(value: Any) -> float | None:
    """A line-chart x value as a number: a number, or a time string."""
    if _is_num(value):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    for fmt, prefix in (
        ("%Y-%m-%d %H:%M", ""),
        ("%Y-%m-%d", ""),
        ("%Y-%m-%d %H:%M", "2000-"),
        ("%Y-%m-%d", "2000-"),
        ("%Y-%m-%d %H:%M", "2000-01-01 "),
    ):
        try:
            parsed = datetime.strptime(prefix + text, fmt)
        except ValueError:
            continue
        return (parsed - datetime(2000, 1, 1)).total_seconds()
    return None


def _check_x(report: _Report, path: str, value: Any) -> None:
    if parse_x(value) is None:
        report.error(
            path,
            f"not a number or a time: {value!r}",
            'use a number or a time like "11-29 00:36", "2026-11-29 00:36", "2026-11-29" or "00:36"',
        )


def _check_block(report: _Report, path: str, block: Any, seen: set[str]) -> None:
    if not _check_record(report, path, block):
        return
    block_type = block.get("type")
    if block_type not in BLOCK_TYPES:
        report.error(f"{path}.type", f"unknown block type {block_type!r}", f"use one of: {', '.join(BLOCK_TYPES)}")
        return
    block_id = block.get("id")
    if not isinstance(block_id, str) or not BLOCK_ID_RE.match(block_id):
        report.error(f"{path}.id", "missing or invalid id", "give a short id of letters, digits, - or _ (max 64)")
    elif block_id in seen:
        report.error(f"{path}.id", f"duplicate id {block_id!r}", "give every block its own id")
    else:
        seen.add(block_id)
    section = block.get("section")
    if section is not None and (not isinstance(section, str) or not SECTION_RE.match(section)):
        report.error(f"{path}.section", f"invalid section {section!r}", "use a lowercase name like top, what or evidence")
    for key in ("title", "caption"):
        _check_text(report, f"{path}.{key}", block.get(key))
    _check_long(report, f"{path}.caption", block.get("caption"))
    for key in sorted(set(block) - COMMON_FIELDS - TYPE_FIELDS[block_type]):
        report.warn("unknown-field", f"{path}.{key}", f"{block_type} ignores {key!r}")
    CHECKERS[block_type](report, path, block)


def _check_kpi(report: _Report, path: str, block: dict[str, Any]) -> None:
    for i, item in enumerate(_check_list(report, f"{path}.items", block.get("items"))):
        p = f"{path}.items[{i}]"
        if not _check_record(report, p, item):
            continue
        if not _text_or_num(item.get("value")):
            report.error(f"{p}.value", "missing", 'give the number to show, e.g. "104" or 30.6')
        _check_text(report, f"{p}.label", item.get("label"), required=True)
        _check_tone(report, f"{p}.tone", item.get("tone"))


def _check_callout(report: _Report, path: str, block: dict[str, Any]) -> None:
    _check_text(report, f"{path}.text", block.get("text"), required=True)
    _check_long(report, f"{path}.text", block.get("text"))
    _check_tone(report, f"{path}.tone", block.get("tone"))


def _check_flow(report: _Report, path: str, block: dict[str, Any]) -> None:
    ids: set[str] = set()
    nodes = _check_list(report, f"{path}.nodes", block.get("nodes"))
    for i, node in enumerate(nodes):
        p = f"{path}.nodes[{i}]"
        if not _check_record(report, p, node):
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            report.error(f"{p}.id", "missing", "give each node an id the edges can name")
        elif node_id in ids:
            report.error(f"{p}.id", f"duplicate node id {node_id!r}", "give every node its own id")
        else:
            ids.add(node_id)
        _check_text(report, f"{p}.title", node.get("title"), required=True)
        _check_text(report, f"{p}.sub", node.get("sub"))
        for j, line in enumerate(_check_list(report, f"{p}.lines", node.get("lines"), required=False)):
            _check_text(report, f"{p}.lines[{j}]", line, required=True)
        for key in ("col", "row"):
            value = node.get(key)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 50):
                report.error(f"{p}.{key}", "must be an integer from 0 to 49", "give a grid position, or leave it out")
        _check_tone(report, f"{p}.tone", node.get("tone"))
    placed = [isinstance(n, dict) and ("col" in n or "row" in n) for n in nodes]
    if any(placed) and not all(placed):
        report.error(f"{path}.nodes", "some nodes have col/row and some do not", "give col and row to every node, or to none")
    edges = block.get("edges")
    if edges is not None:
        for i, edge in enumerate(_check_list(report, f"{path}.edges", edges, required=False)):
            p = f"{path}.edges[{i}]"
            if not _check_record(report, p, edge):
                continue
            for key in ("from", "to"):
                if edge.get(key) not in ids:
                    report.error(f"{p}.{key}", f"no node with id {edge.get(key)!r}", "name an id from nodes")
            _check_text(report, f"{p}.label", edge.get("label"))
    _check_text(report, f"{path}.note", block.get("note"))
    _check_long(report, f"{path}.note", block.get("note"))
    _check_tone(report, f"{path}.noteTone", block.get("noteTone"))
    wrap = block.get("wrap")
    if wrap is not None and (not isinstance(wrap, int) or isinstance(wrap, bool) or not 1 <= wrap <= 12):
        report.error(f"{path}.wrap", "must be an integer from 1 to 12", "give the number of nodes per row")
    width = block.get("nodeWidth")
    if width is not None and (not _is_num(width) or not 100 <= width <= 400):
        report.error(f"{path}.nodeWidth", "must be a number from 100 to 400", "leave it out for the default 190")


def _check_timeline(report: _Report, path: str, block: dict[str, Any]) -> None:
    for i, event in enumerate(_check_list(report, f"{path}.events", block.get("events"))):
        p = f"{path}.events[{i}]"
        if not _check_record(report, p, event):
            continue
        _check_text(report, f"{p}.t", event.get("t"), required=True)
        _check_text(report, f"{p}.title", event.get("title"), required=True)
        _check_text(report, f"{p}.detail", event.get("detail"))
        _check_long(report, f"{p}.detail", event.get("detail"))
        _check_tone(report, f"{p}.tone", event.get("tone"))


def _check_line(report: _Report, path: str, block: dict[str, Any]) -> None:
    x = block.get("x")
    if _check_record(report, f"{path}.x", x):
        _check_x(report, f"{path}.x.min", x.get("min"))
        _check_x(report, f"{path}.x.max", x.get("max"))
        lo, hi = parse_x(x.get("min")), parse_x(x.get("max"))
        if lo is not None and hi is not None and hi <= lo:
            report.error(f"{path}.x.max", "must be after x.min", "swap min and max")
        for i, tick in enumerate(_check_list(report, f"{path}.x.ticks", x.get("ticks"), required=False)):
            _check_x(report, f"{path}.x.ticks[{i}]", tick)
    y = block.get("y")
    if _check_record(report, f"{path}.y", y):
        for key in ("min", "max"):
            if not _is_num(y.get(key)):
                report.error(f"{path}.y.{key}", "must be a number", "give the axis range")
        if _is_num(y.get("min")) and _is_num(y.get("max")) and y["max"] <= y["min"]:
            report.error(f"{path}.y.max", "must be greater than y.min", "swap min and max")
        _check_text(report, f"{path}.y.unit", y.get("unit"))
        for i, tick in enumerate(_check_list(report, f"{path}.y.ticks", y.get("ticks"), required=False)):
            if not _is_num(tick):
                report.error(f"{path}.y.ticks[{i}]", "must be a number", "give tick values on the y axis")
    for i, series in enumerate(_check_list(report, f"{path}.series", block.get("series"))):
        p = f"{path}.series[{i}]"
        if not _check_record(report, p, series):
            continue
        _check_text(report, f"{p}.name", series.get("name"), required=True)
        _check_tone(report, f"{p}.tone", series.get("tone"))
        for j, point in enumerate(_check_list(report, f"{p}.points", series.get("points"))):
            if not isinstance(point, list) or len(point) != 2 or not _is_num(point[1]):
                report.error(f"{p}.points[{j}]", "must be [x, y] with a numeric y", 'write ["11-29 00:40", 0.07]')
                continue
            _check_x(report, f"{p}.points[{j}][0]", point[0])
    for i, band in enumerate(_check_list(report, f"{path}.bands", block.get("bands"), required=False)):
        p = f"{path}.bands[{i}]"
        if _check_record(report, p, band):
            _check_x(report, f"{p}.from", band.get("from"))
            _check_x(report, f"{p}.to", band.get("to"))
            _check_text(report, f"{p}.label", band.get("label"))
            _check_tone(report, f"{p}.tone", band.get("tone"))
    for i, marker in enumerate(_check_list(report, f"{path}.markers", block.get("markers"), required=False)):
        p = f"{path}.markers[{i}]"
        if _check_record(report, p, marker):
            _check_x(report, f"{p}.x", marker.get("x"))
            if not _is_num(marker.get("y")):
                report.error(f"{p}.y", "must be a number", "give the y value of the marker")
            _check_text(report, f"{p}.label", marker.get("label"))
            _check_tone(report, f"{p}.tone", marker.get("tone"))
            if marker.get("anchor") not in (None, "start", "end"):
                report.error(f"{p}.anchor", "must be start or end", "leave it out for start")
    for key, low, high in (("width", 300, 2000), ("height", 120, 1200)):
        value = block.get(key)
        if value is not None and (not _is_num(value) or not low <= value <= high):
            report.error(f"{path}.{key}", f"must be a number from {low} to {high}", "leave it out for the default")


def _check_bars(report: _Report, path: str, block: dict[str, Any]) -> None:
    for i, item in enumerate(_check_list(report, f"{path}.items", block.get("items"))):
        p = f"{path}.items[{i}]"
        if not _check_record(report, p, item):
            continue
        _check_text(report, f"{p}.label", item.get("label"), required=True)
        if not _is_num(item.get("value")) or item["value"] < 0:
            report.error(f"{p}.value", "must be a number of 0 or more", "give the bar's value")
        _check_tone(report, f"{p}.tone", item.get("tone"))
    _check_text(report, f"{path}.unit", block.get("unit"))
    if block.get("max") is not None and (not _is_num(block["max"]) or block["max"] <= 0):
        report.error(f"{path}.max", "must be a positive number", "leave it out to use the largest value")
    total = block.get("total")
    if total is not None and _check_record(report, f"{path}.total", total):
        if not _is_num(total.get("value")) or total["value"] < 0:
            report.error(f"{path}.total.value", "must be a number of 0 or more", "give the limit line's value")
        _check_text(report, f"{path}.total.label", total.get("label"))
    width = block.get("width")
    if width is not None and (not _is_num(width) or not 300 <= width <= 2000):
        report.error(f"{path}.width", "must be a number from 300 to 2000", "leave it out for the default")


def _check_cards(report: _Report, path: str, block: dict[str, Any]) -> None:
    for i, card in enumerate(_check_list(report, f"{path}.items", block.get("items"))):
        p = f"{path}.items[{i}]"
        if not _check_record(report, p, card):
            continue
        _check_text(report, f"{p}.id", card.get("id"))
        _check_text(report, f"{p}.title", card.get("title"), required=True)
        _check_text(report, f"{p}.status", card.get("status"))
        _check_tone(report, f"{p}.tone", card.get("tone"))
        for j, field in enumerate(_check_list(report, f"{p}.fields", card.get("fields"), required=False)):
            if not isinstance(field, list) or len(field) != 2 or not all(_text_or_num(v) for v in field):
                report.error(f"{p}.fields[{j}]", "must be [key, value]", 'write ["owner", "agent"]')


def _check_shots(report: _Report, path: str, block: dict[str, Any]) -> None:
    mode = block.get("mode")
    if mode not in (None, "single", "compare"):
        report.error(f"{path}.mode", "must be single or compare", "leave it out for single")
    items = _check_list(report, f"{path}.items", block.get("items"))
    if mode == "compare" and len(items) < 2:
        report.error(f"{path}.items", "compare needs two screenshots", "give a before and an after item")
    for i, item in enumerate(items):
        p = f"{path}.items[{i}]"
        if not _check_record(report, p, item):
            continue
        src = item.get("src")
        if not isinstance(src, str) or not (ASSET_RE.match(src) or DATA_URI_RE.match(src)):
            report.error(
                f"{p}.src",
                "must be an assets/ path or a data:image base64 URI",
                "save the screenshot under assets/ next to the plan and write assets/<name>.png",
            )
        elif ASSET_RE.match(src) and not src.lower().endswith(tuple(IMAGE_MIME)):
            report.error(f"{p}.src", "not an image file", f"use one of: {', '.join(IMAGE_MIME)}")
        for key in ("tag", "caption"):
            _check_text(report, f"{p}.{key}", item.get(key))
        _check_tone(report, f"{p}.tone", item.get("tone"))
        for j, box in enumerate(_check_list(report, f"{p}.boxes", item.get("boxes"), required=False)):
            q = f"{p}.boxes[{j}]"
            if not _check_record(report, q, box):
                continue
            for key in ("x", "y", "w", "h"):
                if not _is_num(box.get(key)) or not 0 <= box[key] <= 100:
                    report.error(f"{q}.{key}", "must be a percentage from 0 to 100", "measure the box as % of the image")
            _check_text(report, f"{q}.label", box.get("label"))


def _check_evidence(report: _Report, path: str, block: dict[str, Any]) -> None:
    for i, item in enumerate(_check_list(report, f"{path}.items", block.get("items"))):
        p = f"{path}.items[{i}]"
        if not _check_record(report, p, item):
            continue
        _check_text(report, f"{p}.id", item.get("id"))
        _check_text(report, f"{p}.title", item.get("title"), required=True)
        _check_text(report, f"{p}.source", item.get("source"))
        _check_text(report, f"{p}.code", item.get("code"))
        for j, line in enumerate(_check_list(report, f"{p}.lines", item.get("lines"), required=False)):
            _check_text(report, f"{p}.lines[{j}]", line, required=True)
        if item.get("open") is True:
            report.warn("evidence-open", f"{p}.open", "evidence should stay folded; print and PDF expand it")


CHECKERS: dict[str, Callable[[_Report, str, dict[str, Any]], None]] = {
    "kpi": _check_kpi,
    "callout": _check_callout,
    "flow": _check_flow,
    "timeline": _check_timeline,
    "line": _check_line,
    "bars": _check_bars,
    "cards": _check_cards,
    "shots": _check_shots,
    "evidence": _check_evidence,
}


def check_blocks(blocks: Any, template: str = "") -> dict[str, Any]:
    """Validate ``blocks`` without writing anything.

    Errors name the JSON path, what is wrong and how to fix it; warnings are
    the report rules (a figure at the top, short text, folded evidence, and
    what the chosen template expects).
    """
    report = _Report()
    if template not in ("", *TEMPLATES):
        report.error("template", f"unknown template {template!r}", f"use one of: {', '.join(TEMPLATES)}, or leave it out")
    if not isinstance(blocks, list):
        report.error("blocks", "must be an array", "give an array of blocks")
        return {"ok": False, "errors": report.errors, "warnings": report.warnings}
    seen: set[str] = set()
    for i, block in enumerate(blocks):
        _check_block(report, f"blocks[{i}]", block, seen)
    if not report.errors:
        _check_rules(report, blocks, template)
    return {"ok": not report.errors, "errors": report.errors, "warnings": report.warnings}


def _check_rules(report: _Report, blocks: list[dict[str, Any]], template: str) -> None:
    top = [b for b in blocks if section_of(b) == "top"]
    first_figure = next((b for b in top if b["type"] not in ("kpi", "callout")), None)
    if first_figure is None or first_figure["type"] not in FIGURE_TYPES:
        report.warn(
            "no-top-figure",
            "blocks",
            "the first block at the top must be a figure: flow, timeline, line, bars or shots (kpi may sit around it)",
        )
    types_at_top = {b["type"] for b in top}
    if template == "investigation":
        for needed in ("kpi", "flow"):
            if needed not in types_at_top:
                report.warn(f"missing-{needed}", "blocks", f"an investigation report puts a {needed} block at the top")
        if not any(b["type"] == "evidence" for b in blocks):
            report.warn("missing-evidence", "blocks", "an investigation report ends with an evidence block")
    elif template == "proposal":
        if "flow" not in types_at_top:
            report.warn("missing-flow", "blocks", "a proposal puts an architecture flow block at the top")
        if not any(b["type"] == "shots" and b.get("mode") == "compare" for b in blocks):
            report.warn("missing-compare", "blocks", "a proposal shows at least one before/after shots block (mode compare)")
    elif template == "release":
        for needed in ("kpi", "timeline"):
            if needed not in types_at_top:
                report.warn(f"missing-{needed}", "blocks", f"a release report puts a {needed} block at the top")
    if template:
        known = {"top", *(name for name, _ in TEMPLATE_SECTIONS[template])}
        for i, block in enumerate(blocks):
            if section_of(block) not in known:
                report.warn(
                    "unknown-section",
                    f"blocks[{i}].section",
                    f"the {template} template has sections: {', '.join(sorted(known))}",
                )


def section_of(block: dict[str, Any]) -> str:
    section = block.get("section")
    return section if isinstance(section, str) and section else "top"


# ---------------------------------------------------------------- text layout


def _tone(value: Any) -> str:
    return value if value in TONES else "info"


def _num(value: float) -> str:
    """A coordinate as compact, locale-independent text."""
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def text_width(text: str, size: float) -> float:
    """Estimated rendered width: CJK and full-width glyphs take one em."""
    width = 0.0
    for ch in text:
        code = ord(ch)
        wide = code >= 0x2E80 or 0x1100 <= code <= 0x115F
        width += size * (1.0 if wide else 0.58)
    return width


_TOKEN_RE = re.compile(r"[A-Za-z0-9_.,:%+\-/()]+ ?|\s|.")


def wrap_text(text: str, size: float, max_width: float) -> list[str]:
    """Break ``text`` into lines that fit ``max_width``; Latin words stay whole."""
    lines: list[str] = []
    current = ""
    for token in _TOKEN_RE.findall(text):
        if text_width(current + token, size) > max_width and current.strip():
            lines.append(current.rstrip())
            current = token.lstrip()
        else:
            current += token
    if current.strip():
        lines.append(current.rstrip())
    return lines or [""]


def _svg_open(width: float, height: float, label: str, block_id: str) -> str:
    marker = f"rb-arrow-{block_id}"
    return (
        f'<svg class="rb-svg" viewBox="0 0 {_num(width)} {_num(height)}" role="img" '
        f'aria-label="{E(label)}" style="max-width:{_num(width)}px">'
        f'<defs><marker id="{E(marker)}" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0,0 L10,5 L0,10 z" class="rb-arrowhead"/></marker></defs>'
    )


def _figure(block: dict[str, Any], inner: str, *, scroll: bool) -> str:
    title = f'<div class="rb-title">{E(block["title"])}</div>' if block.get("title") else ""
    caption = f'<p class="rb-cap">{E(block["caption"])}</p>' if block.get("caption") else ""
    cls = "rb-fig rb-scroll" if scroll else "rb-fig"
    return f'<div class="{cls}">{title}{caption}<div class="rb-body">{inner}</div></div>'


# ---------------------------------------------------------------- blocks


def _render_kpi(block: dict[str, Any], _ctx: "_Context") -> str:
    cells = "".join(
        f'<div class="rb-kpi-cell t-{_tone(item.get("tone"))}"><div class="rb-kpi-v">{E(str(item["value"]))}</div>'
        f'<div class="rb-kpi-l">{E(item["label"])}</div></div>'
        for item in block["items"]
    )
    title = f'<div class="rb-title">{E(block["title"])}</div>' if block.get("title") else ""
    return f'{title}<div class="rb-kpi">{cells}</div>'


def _render_callout(block: dict[str, Any], _ctx: "_Context") -> str:
    title = f'<b class="rb-callout-t">{E(block["title"])}</b>' if block.get("title") else ""
    return f'<div class="rb-callout t-{_tone(block.get("tone"))}">{title}{E(block["text"])}</div>'


def _flow_layout(block: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = [dict(node) for node in block["nodes"]]
    if nodes and all("col" not in n and "row" not in n for n in nodes):
        per_row = block.get("wrap") or FLOW_WRAP_DEFAULT
        for i, node in enumerate(nodes):
            node["col"], node["row"] = i % per_row, i // per_row
    for node in nodes:
        node.setdefault("col", 0)
        node.setdefault("row", 0)
    return nodes


def _render_flow(block: dict[str, Any], ctx: "_Context") -> str:
    nodes = _flow_layout(block)
    cols = max(n["col"] for n in nodes) + 1
    rows = max(n["row"] for n in nodes) + 1
    node_w = float(block.get("nodeWidth") or 190)
    gap, row_gap, pad = 46.0, 48.0, 16.0
    inner = node_w - 24

    def lines_of(node: dict[str, Any]) -> list[tuple[str, str]]:
        out = [("t", line) for line in wrap_text(node["title"], 14.5, inner)]
        if node.get("sub"):
            out += [("s", line) for line in wrap_text(node["sub"], 12, inner)]
        for text in node.get("lines") or []:
            out += [("l", line) for line in wrap_text(text, 12.5, inner)]
        return out

    content = {n["id"]: lines_of(n) for n in nodes}
    heights = {key: 22 + sum(20 if kind == "t" else 18 for kind, _ in lines) for key, lines in content.items()}
    row_h = [max([heights[n["id"]] for n in nodes if n["row"] == r] or [60]) for r in range(rows)]
    width = pad * 2 + cols * node_w + (cols - 1) * gap
    note_tone = _tone(block.get("noteTone") or "danger")
    note_lines = wrap_text(block["note"], 13.5, width - 2 * pad - 28) if block.get("note") else []
    body_h = sum(row_h) + (rows - 1) * row_gap
    height = pad * 2 + body_h + (len(note_lines) * 20 + 26 if note_lines else 0)
    pos: dict[str, tuple[float, float, float, float]] = {}
    for n in nodes:
        x = pad + n["col"] * (node_w + gap)
        y = pad + sum(row_h[: n["row"]]) + n["row"] * row_gap
        pos[n["id"]] = (x, y, node_w, row_h[n["row"]])

    marker = f"url(#rb-arrow-{ctx.block_id})"
    out = [_svg_open(width, height, block.get("title") or "flow", ctx.block_id)]
    edges = block.get("edges")
    if edges is None:
        edges = [{"from": a["id"], "to": b["id"]} for a, b in zip(nodes, nodes[1:])]
    extra_bottom = 0.0
    for edge in edges:
        x1, y1, w1, h1 = pos[edge["from"]]
        x2, y2, w2, h2 = pos[edge["to"]]
        cls = "rb-edge dashed" if edge.get("dashed") else "rb-edge"
        anchor = "middle"
        if abs(y1 - y2) < 1 and x2 > x1:
            sx, sy, tx, ty = x1 + w1, y1 + h1 / 2, x2, y2 + h2 / 2
            path = f"M{_num(sx)},{_num(sy)} L{_num(tx - 2)},{_num(ty)}"
            lx, ly = (sx + tx) / 2, sy - 7
        elif abs(y1 - y2) < 1:
            sx, sy, tx, ty = x1 + w1 / 2, y1 + h1, x2 + w2 / 2, y2 + h2
            by = max(sy, ty) + row_gap * 0.6
            path = f"M{_num(sx)},{_num(sy)} C{_num(sx)},{_num(by)} {_num(tx)},{_num(by)} {_num(tx)},{_num(ty + 2)}"
            lx, ly = (sx + tx) / 2, by + 14
            extra_bottom = max(extra_bottom, by + 18 - (pad + body_h))
        elif y2 > y1:
            sx, sy, tx, ty = x1 + w1 / 2, y1 + h1, x2 + w2 / 2, y2
            my = sy + (ty - sy) / 2
            if abs(sx - tx) < 1:
                path = f"M{_num(sx)},{_num(sy)} L{_num(tx)},{_num(ty - 2)}"
            else:
                path = f"M{_num(sx)},{_num(sy)} L{_num(sx)},{_num(my)} L{_num(tx)},{_num(my)} L{_num(tx)},{_num(ty - 2)}"
            lx, ly, anchor = sx + 8, my - 5, "start"
        else:
            sx, sy, tx, ty = x1 + w1 / 2, y1, x2 + w2 / 2, y2 + h2
            my = ty + (sy - ty) / 2
            path = f"M{_num(sx)},{_num(sy)} L{_num(sx)},{_num(my)} L{_num(tx)},{_num(my)} L{_num(tx)},{_num(ty + 2)}"
            lx, ly, anchor = sx + 8, my - 5, "start"
        out.append(f'<path d="{path}" class="{cls}" marker-end="{marker}"/>')
        if edge.get("label"):
            out.append(f'<text x="{_num(lx)}" y="{_num(ly)}" class="rb-elabel" text-anchor="{anchor}">{E(edge["label"])}</text>')
    for n in nodes:
        x, y, w, h = pos[n["id"]]
        tone = _tone(n.get("tone"))
        dashed = " dashed" if n.get("estimate") else ""
        out.append(f'<rect x="{_num(x)}" y="{_num(y)}" width="{_num(w)}" height="{_num(h)}" rx="10" class="rb-node t-{tone}{dashed}"/>')
        out.append(f'<rect x="{_num(x)}" y="{_num(y)}" width="5" height="{_num(h)}" rx="2" class="rb-nodebar t-{tone}"/>')
        cy = y + 22
        for kind, line in content[n["id"]]:
            cls = {"t": "rb-ntitle", "s": f"rb-nsub t-{tone}", "l": "rb-nline"}[kind]
            out.append(f'<text x="{_num(x + 14)}" y="{_num(cy)}" class="{cls}">{E(line)}</text>')
            cy += 20 if kind == "t" else 18
    if note_lines:
        ny = pad + body_h + max(extra_bottom, 0) + 14
        out.append(
            f'<rect x="{_num(pad)}" y="{_num(ny)}" width="{_num(width - 2 * pad)}" '
            f'height="{len(note_lines) * 20 + 12}" rx="8" class="rb-notebox t-{note_tone}"/>'
        )
        for i, line in enumerate(note_lines):
            out.append(f'<text x="{_num(pad + 14)}" y="{_num(ny + 21 + i * 20)}" class="rb-notetext t-{note_tone}">{E(line)}</text>')
    if extra_bottom > 0:
        height += extra_bottom
        out[0] = _svg_open(width, height, block.get("title") or "flow", ctx.block_id)
    out.append("</svg>")
    return _figure(block, "".join(out), scroll=True)


def _tick_labels(ticks: list[Any]) -> list[str]:
    """Tick text: a "date time" tick shows only its time while the date repeats."""
    labels: list[str] = []
    previous_date = None
    for tick in ticks:
        text = str(tick) if not isinstance(tick, str) else tick
        if isinstance(tick, str) and " " in tick.strip():
            day, clock = tick.strip().rsplit(" ", 1)
            labels.append(clock if day == previous_date else f"{day} {clock}")
            previous_date = day
        else:
            labels.append(text)
    return labels


def _render_line(block: dict[str, Any], ctx: "_Context") -> str:
    width = float(block.get("width") or 1000)
    height = float(block.get("height") or 300)
    left, right, top, bottom = 56.0, 24.0, 34.0, 44.0
    x0, x1 = parse_x(block["x"]["min"]), parse_x(block["x"]["max"])
    y0, y1 = float(block["y"]["min"]), float(block["y"]["max"])
    assert x0 is not None and x1 is not None

    def X(value: Any) -> float:
        parsed = parse_x(value)
        assert parsed is not None
        return left + (min(max(parsed, x0), x1) - x0) / (x1 - x0) * (width - left - right)

    def Y(value: float) -> float:
        return top + (1 - (min(max(value, y0), y1) - y0) / (y1 - y0)) * (height - top - bottom)

    out = [_svg_open(width, height, block.get("title") or "chart", ctx.block_id)]
    for band in block.get("bands") or []:
        bx1, bx2 = sorted((X(band["from"]), X(band["to"])))
        tone = _tone(band.get("tone"))
        out.append(f'<rect x="{_num(bx1)}" y="{_num(top)}" width="{_num(bx2 - bx1)}" height="{_num(height - top - bottom)}" class="rb-band t-{tone}"/>')
        if band.get("label"):
            out.append(f'<text x="{_num(bx1 + 8)}" y="{_num(top + 16)}" class="rb-bandlabel t-{tone}">{E(band["label"])}</text>')
    for tick in block["y"].get("ticks") or []:
        ty = Y(float(tick))
        out.append(f'<line x1="{_num(left)}" x2="{_num(width - right)}" y1="{_num(ty)}" y2="{_num(ty)}" class="rb-grid"/>')
        out.append(f'<text x="{_num(left - 8)}" y="{_num(ty + 4)}" class="rb-axis" text-anchor="end">{E(_num(float(tick)))}</text>')
    out.append(f'<line x1="{_num(left)}" x2="{_num(width - right)}" y1="{_num(height - bottom)}" y2="{_num(height - bottom)}" class="rb-axisline"/>')
    if block["y"].get("unit"):
        out.append(f'<text x="{_num(left - 8)}" y="{_num(top - 14)}" class="rb-axis" text-anchor="end">{E(block["y"]["unit"])}</text>')
    x_ticks = block["x"].get("ticks") or []
    for tick, label in zip(x_ticks, _tick_labels(x_ticks)):
        out.append(f'<text x="{_num(X(tick))}" y="{_num(height - bottom + 18)}" class="rb-axis" text-anchor="middle">{E(label)}</text>')
    for series in block["series"]:
        tone = _tone(series.get("tone"))
        dashed = " dashed" if series.get("estimate") else ""
        points = sorted(((X(p[0]), Y(float(p[1]))) for p in series["points"]), key=lambda p: p[0])
        joined = " ".join(f"{_num(px)},{_num(py)}" for px, py in points)
        out.append(f'<polyline points="{joined}" class="rb-series t-{tone}{dashed}"/>')
        if not series.get("estimate"):
            for px, py in points:
                out.append(f'<circle cx="{_num(px)}" cy="{_num(py)}" r="3" class="rb-dot t-{tone}"/>')
    for marker in block.get("markers") or []:
        mx, my = X(marker["x"]), Y(float(marker["y"]))
        tone = _tone(marker.get("tone"))
        anchor = marker.get("anchor") or "start"
        dx = 10 if anchor == "start" else -10
        out.append(f'<circle cx="{_num(mx)}" cy="{_num(my)}" r="6" class="rb-marker t-{tone}"/>')
        if marker.get("label"):
            out.append(f'<text x="{_num(mx + dx)}" y="{_num(my - 9)}" class="rb-mlabel" text-anchor="{anchor}">{E(marker["label"])}</text>')
    lx = left
    for series in block["series"]:
        tone = _tone(series.get("tone"))
        dashed = " dashed" if series.get("estimate") else ""
        out.append(f'<line x1="{_num(lx)}" x2="{_num(lx + 22)}" y1="{_num(height - 7)}" y2="{_num(height - 7)}" class="rb-series t-{tone}{dashed}"/>')
        out.append(f'<text x="{_num(lx + 28)}" y="{_num(height - 3)}" class="rb-axis">{E(series["name"])}</text>')
        lx += 44 + text_width(series["name"], 12)
    out.append("</svg>")
    return _figure(block, "".join(out), scroll=True)


def _render_bars(block: dict[str, Any], ctx: "_Context") -> str:
    items = block["items"]
    width = float(block.get("width") or 1000)
    unit = block.get("unit") or ""
    left = min(320.0, max(80.0, max(text_width(i["label"], 13) for i in items) + 24))
    value_w = max(text_width(f"{_num(float(i['value']))} {unit}", 12.5) for i in items) + 20
    right = max(60.0, value_w)
    row_h = 34.0
    total = block.get("total")
    height = 20 + len(items) * row_h + (36 if total else 0)
    vmax = float(block.get("max") or max([float(i["value"]) for i in items] + ([float(total["value"])] if total else [])) or 1)
    span = width - left - right
    out = [_svg_open(width, height, block.get("title") or "bars", ctx.block_id)]
    y = 10.0
    for item in items:
        bar_w = span * min(float(item["value"]), vmax) / vmax
        tone = _tone(item.get("tone"))
        out.append(f'<text x="{_num(left - 12)}" y="{_num(y + 21)}" class="rb-blabel" text-anchor="end">{E(item["label"])}</text>')
        out.append(f'<rect x="{_num(left)}" y="{_num(y + 6)}" width="{_num(max(bar_w, 2))}" height="22" rx="4" class="rb-bar t-{tone}"/>')
        value_text = f"{_num(float(item['value']))} {unit}".strip()
        out.append(f'<text x="{_num(left + bar_w + 8)}" y="{_num(y + 22)}" class="rb-bval">{E(value_text)}</text>')
        y += row_h
    if total:
        tx = left + span * min(float(total["value"]), vmax) / vmax
        out.append(f'<line x1="{_num(tx)}" x2="{_num(tx)}" y1="6" y2="{_num(y + 6)}" class="rb-limit"/>')
        if total.get("label"):
            out.append(f'<text x="{_num(tx - 6)}" y="{_num(y + 26)}" class="rb-mlabel" text-anchor="end">{E(total["label"])}</text>')
    out.append("</svg>")
    return _figure(block, "".join(out), scroll=True)


def _render_cards(block: dict[str, Any], _ctx: "_Context") -> str:
    cards = []
    for card in block["items"]:
        tone = _tone(card.get("tone"))
        fields = "".join(
            f'<div class="rb-cf"><span>{E(str(k))}</span><b>{E(str(v))}</b></div>' for k, v in card.get("fields") or []
        )
        badge = f'<span class="rb-badge t-{tone}">{E(card["status"])}</span>' if card.get("status") else ""
        card_id = f'<span class="rb-card-id t-{tone}">{E(card["id"])}</span>' if card.get("id") else "<span></span>"
        cards.append(
            f'<div class="rb-card t-{tone}"><div class="rb-card-h">{card_id}{badge}</div>'
            f'<div class="rb-card-t">{E(card["title"])}</div>{fields}</div>'
        )
    return _figure(block, f'<div class="rb-cards">{"".join(cards)}</div>', scroll=False)


def _render_timeline(block: dict[str, Any], _ctx: "_Context") -> str:
    rows = []
    for event in block["events"]:
        estimate = " estimate" if event.get("estimate") else ""
        detail = f"<span>{E(event['detail'])}</span>" if event.get("detail") else ""
        rows.append(
            f'<li class="t-{_tone(event.get("tone"))}{estimate}"><time>{E(event["t"])}</time>'
            f'<div><b>{E(event["title"])}</b>{detail}</div></li>'
        )
    return _figure(block, f'<ol class="rb-timeline">{"".join(rows)}</ol>', scroll=False)


def _render_shots(block: dict[str, Any], ctx: "_Context") -> str:
    figures = []
    for item in block["items"]:
        boxes = "".join(
            f'<div class="rb-hl" style="left:{_num(float(box["x"]))}%;top:{_num(float(box["y"]))}%;'
            f'width:{_num(float(box["w"]))}%;height:{_num(float(box["h"]))}%">'
            + (f"<span>{E(box['label'])}</span>" if box.get("label") else "")
            + "</div>"
            for box in item.get("boxes") or []
        )
        tag = f'<span class="rb-shot-tag t-{_tone(item.get("tone"))}">{E(item["tag"])}</span>' if item.get("tag") else ""
        caption = item.get("caption") or ""
        uri = ctx.image(item["src"])
        if uri is None:
            image = f'<div class="rb-shot-missing">找不到截圖：{E(item["src"])}</div>'
        else:
            image = f'<img src="{E(uri)}" alt="{E(caption or item.get("tag") or "")}">'
        figures.append(
            f'<figure class="rb-shot">{tag}<div class="rb-shot-frame">{image}{boxes}</div>'
            + (f"<figcaption>{E(caption)}</figcaption>" if caption else "")
            + "</figure>"
        )
    mode = "compare" if block.get("mode") == "compare" else "single"
    return _figure(block, f'<div class="rb-shots {mode}">{"".join(figures)}</div>', scroll=False)


def _render_evidence(block: dict[str, Any], _ctx: "_Context") -> str:
    out = []
    for item in block["items"]:
        lines = "".join(f"<li>{E(line)}</li>" for line in item.get("lines") or [])
        source = f'<div class="rb-src">來源：{E(item["source"])}</div>' if item.get("source") else ""
        code = f"<pre><code>{E(item['code'])}</code></pre>" if item.get("code") else ""
        item_id = f'<span class="rb-ev-id">{E(item["id"])}</span>' if item.get("id") else ""
        opened = " open" if item.get("open") is True else ""
        out.append(
            f'<details class="rb-ev"{opened}><summary>{item_id}{E(item["title"])}</summary>'
            f'<div class="rb-ev-body">{source}{"<ul>" + lines + "</ul>" if lines else ""}{code}</div></details>'
        )
    return _figure(block, "".join(out), scroll=False)


RENDERERS: dict[str, Callable[[dict[str, Any], "_Context"], str]] = {
    "kpi": _render_kpi,
    "callout": _render_callout,
    "flow": _render_flow,
    "timeline": _render_timeline,
    "line": _render_line,
    "bars": _render_bars,
    "cards": _render_cards,
    "shots": _render_shots,
    "evidence": _render_evidence,
}


class _Context:
    def __init__(self, block_id: str, load_asset: Callable[[str], bytes | None] | None) -> None:
        self.block_id = block_id
        self._load_asset = load_asset

    def image(self, src: str) -> str | None:
        if src.startswith("data:"):
            return src
        if self._load_asset is None:
            return None
        data = self._load_asset(src)
        if data is None:
            return None
        mime = IMAGE_MIME[src[src.rfind("."):].lower()]
        return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def render_block(block: dict[str, Any], load_asset: Callable[[str], bytes | None] | None = None) -> str:
    """One validated block as a static ``rb-block`` element."""
    block_id = block["id"]
    inner = RENDERERS[block["type"]](block, _Context(block_id, load_asset))
    return f'<div class="rb-block" data-block-id="{E(block_id)}" data-block-type="{E(block["type"])}">{inner}</div>'


# ---------------------------------------------------------------- documents


def parse_island(content: str) -> dict[str, Any] | None:
    """The plan-blocks island, or None when the document has none.

    Raises BlocksError when the island is there but unreadable.
    """
    match = PLAN_BLOCKS_RE.search(content)
    if match is None:
        return None
    try:
        data = json.loads(match.group(1).strip())
    except (ValueError, RecursionError) as error:
        raise BlocksError(f"plan-blocks is not valid JSON: {error}") from None
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), list):
        raise BlocksError('plan-blocks must be {"rendererVersion": "...", "blocks": [...]}')
    return data


def _island_markup(blocks: list[dict[str, Any]]) -> str:
    payload = {"rendererVersion": RENDERER_VERSION, "blocks": blocks}
    text = json.dumps(payload, ensure_ascii=False, indent=2).replace("<", "\\u003c")
    return f'<script type="application/json" id="plan-blocks">\n{text}\n</script>\n'


def _css_markup() -> str:
    return f'<style id="rb-css" data-renderer="{RENDERER_VERSION}">\n{COMPONENT_CSS}</style>\n'


def _sections(blocks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for block in blocks:
        grouped.setdefault(section_of(block), []).append(block)
    return grouped


def _digest(blocks: list[dict[str, Any]]) -> str:
    canonical = json.dumps(blocks, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _slot_body(name: str, blocks: list[dict[str, Any]], load_asset: Callable[[str], bytes | None] | None) -> str:
    if not blocks:
        return _placeholder(name)
    return "\n" + "\n".join(render_block(block, load_asset) for block in blocks) + "\n"


def _placeholder(name: str) -> str:
    hint = "這裡要放一張圖：flow／timeline／line／bars／shots 之一" if name == "top" else "這個區段還沒有元件"
    return f'\n<div class="rb-placeholder">{E(hint)}（在 plan-blocks 加 section="{E(name)}" 的 block）</div>\n'


def _slot_markup(name: str, blocks: list[dict[str, Any]], load_asset: Callable[[str], bytes | None] | None) -> str:
    sha = _digest(blocks) if blocks else ""
    return f"<!--rb:slot {name} sha={sha}-->{_slot_body(name, blocks, load_asset)}<!--/rb:slot {name}-->"


def _insert_head(content: str, markup: str) -> str:
    """Place ``markup`` right after the plan-meta island, else before </head>."""
    meta = PLAN_META_CLOSE_RE.search(content)
    if meta is not None:
        return content[: meta.end()] + markup + content[meta.end():]
    head = re.search(r"</head>", content, re.IGNORECASE)
    if head is not None:
        return content[: head.start()] + markup + content[head.start():]
    return markup + content


def _insert_after_header(content: str, markup: str) -> str:
    header = HEADER_CLOSE_RE.search(content)
    if header is not None:
        return content[: header.end()] + "\n" + markup + "\n" + content[header.end():]
    body = re.search(r"<body\b[^>]*>\n?", content, re.IGNORECASE)
    if body is not None:
        return content[: body.end()] + markup + "\n" + content[body.end():]
    return markup + "\n" + content


def _new_slot_markup(name: str, blocks: list[dict[str, Any]], load_asset: Callable[[str], bytes | None] | None) -> str:
    slot = _slot_markup(name, blocks, load_asset)
    if name == "top":
        return slot
    return f'<section class="rb-section" data-rb-section="{name}">\n{slot}\n</section>'


def _write_error(content: str, message: str | None) -> str:
    """Remove the error banner, and put a new one after the header when
    ``message`` is given; removing it restores the bytes it was added to."""
    content = ERROR_RE.sub("", content)
    if message is None:
        return content
    banner = (
        '<!--rb:error--><div class="rb-error"><b>plan-blocks 無法渲染，以下仍是上一版的圖</b>'
        f"<span>{E(message)}</span></div><!--/rb:error-->\n"
    )
    anchor = HEADER_CLOSE_RE.search(content) or re.search(r"<body\b[^>]*>\n?", content, re.IGNORECASE)
    at = anchor.end() if anchor is not None else 0
    return content[:at] + banner + content[at:]


def render_document(
    content: str,
    blocks: list[dict[str, Any]],
    load_asset: Callable[[str], bytes | None] | None = None,
    *,
    force: bool = False,
    write_island: bool = True,
) -> str:
    """``content`` with ``blocks`` written to its plan-blocks island and every
    section whose blocks changed re-rendered into its slot.

    A slot whose blocks are unchanged (same digest) keeps its markup, so a
    newer renderer only redraws what an author actually edited; ``force``
    redraws everything. Slots for sections that have no slot yet are added
    after the header (the top slot first). Nothing outside the island, the
    rb-css style, the slots and the error banner is ever changed.
    """
    island = _island_markup(blocks)
    match = PLAN_BLOCKS_RE.search(content)
    if match is None:
        content = _insert_head(content, island)
    elif write_island:
        end = match.end()
        if content[end:end + 1] == "\n":
            end += 1
        content = content[: match.start()] + island + content[end:]
    content = _write_error(content, None)
    grouped = _sections(blocks)
    existing = {m.group("name") for m in SLOT_RE.finditer(content)}
    changed = False

    def redraw(match: re.Match[str]) -> str:
        nonlocal changed
        name = match.group("name")
        section_blocks = grouped.get(name, [])
        sha = _digest(section_blocks) if section_blocks else ""
        if not force and match.group("sha") == sha:
            return match.group(0)
        changed = True
        return _slot_markup(name, section_blocks, load_asset)

    content = SLOT_RE.sub(redraw, content)
    missing = [name for name in grouped if name not in existing]
    if "top" in missing:
        missing.remove("top")
        missing.insert(0, "top")
    if missing:
        changed = True
        markup = "\n".join(_new_slot_markup(name, grouped[name], load_asset) for name in missing)
        top = None if "top" in missing else next((m for m in SLOT_RE.finditer(content) if m.group("name") == "top"), None)
        if top is not None:
            content = content[: top.end()] + "\n" + markup + content[top.end():]
        else:
            content = _insert_after_header(content, markup)
    css = RB_CSS_RE.search(content)
    if css is None:
        island_at = PLAN_BLOCKS_RE.search(content)
        assert island_at is not None
        end = island_at.end() + (1 if content[island_at.end():island_at.end() + 1] == "\n" else 0)
        content = content[:end] + _css_markup() + content[end:]
    elif changed or force:
        end = css.end()
        content = content[: css.start()] + _css_markup() + content[end:]
    return content


def refresh_document(
    content: str, load_asset: Callable[[str], bytes | None] | None = None
) -> str:
    """Re-render after an author edited the island by hand.

    A document without a plan-blocks island comes back unchanged, byte for
    byte. An unreadable or invalid island keeps the previous figures and shows
    an error banner instead; fixing the island removes the banner.
    """
    try:
        data = parse_island(content)
    except BlocksError as error:
        return _write_error(content, str(error))
    if data is None:
        return content
    result = check_blocks(data["blocks"])
    if not result["ok"]:
        first = result["errors"][0]
        more = f"（另有 {len(result['errors']) - 1} 個錯誤）" if len(result["errors"]) > 1 else ""
        return _write_error(content, f"{first['path']}: {first['message']} → {first['fix']}{more}")
    # The author's island text is theirs: it is never rewritten here.
    return render_document(content, data["blocks"], load_asset, write_island=False)


def apply_template(content: str, template: str) -> str:
    """Lay out a freshly filled ``_template.html`` as one of the report templates.

    The template's Goals placeholder section gives way to the report's
    sections, each with an empty slot; the top slot sits right after the header.
    The eyebrow names the report kind. Todos, Risks, Validation and Review
    Notes stay where the workspace template put them.
    """
    sections = [_slot_markup("top", [], None)]
    sections += [
        f'<section class="rb-section" data-rb-section="{name}">\n<h2>{E(heading)}</h2>\n'
        f"{_slot_markup(name, [], None)}\n</section>"
        for name, heading in TEMPLATE_SECTIONS[template]
    ]
    markup = "\n".join(sections) + "\n"
    goals = GOALS_SECTION_RE.search(content)
    if goals is not None:
        content = content[: goals.start()] + content[goals.end():]
    content = _insert_after_header(content, markup)
    content = re.sub(
        r'(<div class="eyebrow">)([^<]*)(</div>)',
        lambda m: f"{m.group(1)}{m.group(2).rsplit('·', 1)[0].strip()} · {TEMPLATE_EYEBROW[template]}{m.group(3)}"
        if "·" in m.group(2)
        else f"{m.group(1)}{TEMPLATE_EYEBROW[template]}{m.group(3)}",
        content,
        count=1,
    )
    hint = TEMPLATE_TOP_HINT[template]
    content = content.replace(
        f"<!--rb:slot top sha=-->{_placeholder('top')}<!--/rb:slot top-->",
        f'<!--rb:slot top sha=-->\n<div class="rb-placeholder">{E(hint)}</div>\n<!--/rb:slot top-->',
        1,
    )
    return content


def upsert_block(blocks: list[dict[str, Any]], block: dict[str, Any], after: str = "") -> list[dict[str, Any]]:
    """``blocks`` with ``block`` replacing the one of the same id, or inserted
    after the block named ``after`` (appended when there is none)."""
    result = [b for b in blocks if b.get("id") != block["id"]]
    replaced = len(result) != len(blocks)
    if replaced and not after:
        index = next(i for i, b in enumerate(blocks) if b.get("id") == block["id"])
        return result[:index] + [block] + result[index:]
    position = next((i + 1 for i, b in enumerate(result) if b.get("id") == after), len(result))
    return result[:position] + [block] + result[position:]


COMPONENT_CSS = """\
/* Plans report components (rb-*). Generated by the Plans plugin; edit plan-blocks, not this. */
.rb-block, .rb-section, .rb-error, .rb-placeholder {
  --rb-ink: var(--ink, #1D2530); --rb-muted: var(--muted, #5D6774); --rb-line: var(--line, #DDE1E9);
  --rb-bg: var(--bg, #F4F5F8); --rb-surface: var(--surface, #FFFFFF); --rb-surface-2: var(--surface-2, #EDEFF4);
  --rb-hl: #F5C518;
  --rb-danger: var(--danger, #C0392B); --rb-danger-bg: var(--danger-bg, #FAE9E6);
  --rb-warn: var(--st-progress, #C77400); --rb-warn-bg: var(--st-progress-bg, #FBF0DC);
  --rb-ok: var(--st-done, #2B8A3E); --rb-ok-bg: var(--st-done-bg, #E3F2E6);
  --rb-info: var(--accent, #3B5BDB); --rb-info-bg: var(--accent-soft, #E8EDFB);
  --c: var(--rb-info); --cb: var(--rb-info-bg);
}
.rb-block .t-danger { --c: var(--rb-danger); --cb: var(--rb-danger-bg); }
.rb-block .t-warn { --c: var(--rb-warn); --cb: var(--rb-warn-bg); }
.rb-block .t-ok { --c: var(--rb-ok); --cb: var(--rb-ok-bg); }
.rb-block .t-info, .rb-block .t-accent { --c: var(--rb-info); --cb: var(--rb-info-bg); }
.rb-block .t-muted { --c: var(--rb-muted); --cb: var(--rb-surface-2); }
.rb-block { margin: 0 0 22px; color: var(--rb-ink); }
.rb-fig { background: var(--rb-surface); border: 1px solid var(--rb-line); border-radius: 12px; padding: 14px 16px; }
.rb-scroll .rb-body { overflow-x: auto; }
.rb-title { font-weight: 700; font-size: 15px; margin-bottom: 4px; }
.rb-cap { color: var(--rb-muted); font-size: 13px; margin: 0 0 8px; max-width: none; }
.rb-svg { width: 100%; height: auto; display: block; font-family: inherit; }
.rb-svg text { fill: var(--rb-ink); }
.rb-node { fill: var(--rb-surface-2); stroke: var(--c); stroke-width: 1.4; }
.rb-node.dashed { stroke-dasharray: 5 4; }
.rb-nodebar { fill: var(--c); }
.rb-ntitle { font-size: 14.5px; font-weight: 700; }
.rb-svg .rb-nsub { font-size: 12px; fill: var(--c); font-weight: 600; }
.rb-svg .rb-nline { font-size: 12.5px; fill: var(--rb-muted); }
.rb-edge { fill: none; stroke: var(--rb-muted); stroke-width: 1.6; }
.rb-edge.dashed { stroke-dasharray: 5 4; }
.rb-arrowhead { fill: var(--rb-muted); }
.rb-svg .rb-elabel { font-size: 11.5px; fill: var(--rb-muted); }
.rb-notebox { fill: var(--cb); stroke: var(--c); stroke-width: 1; }
.rb-svg .rb-notetext { font-size: 13.5px; font-weight: 600; fill: var(--c); }
.rb-grid { stroke: var(--rb-line); stroke-width: 1; }
.rb-axisline { stroke: var(--rb-muted); stroke-width: 1; opacity: .6; }
.rb-svg .rb-axis { font-size: 12px; fill: var(--rb-muted); }
.rb-band { fill: var(--cb); opacity: .75; }
.rb-svg .rb-bandlabel { font-size: 12px; font-weight: 700; fill: var(--c); }
.rb-series { fill: none; stroke: var(--c); stroke-width: 2.4; stroke-linejoin: round; }
.rb-series.dashed { stroke-dasharray: 6 5; stroke-width: 2; }
.rb-dot { fill: var(--c); }
.rb-marker { fill: var(--rb-surface); stroke: var(--c); stroke-width: 2.5; }
.rb-mlabel { font-size: 12.5px; font-weight: 700; }
.rb-blabel { font-size: 13px; }
.rb-bval { font-size: 12.5px; font-weight: 700; }
.rb-bar { fill: var(--c); }
.rb-limit { stroke: var(--rb-danger); stroke-width: 1.6; stroke-dasharray: 4 4; }
.rb-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; }
.rb-kpi-cell { background: var(--rb-surface); border: 1px solid var(--rb-line); border-top: 3px solid var(--c); border-radius: 10px; padding: 10px 14px; }
.rb-kpi-v { font-size: 22px; font-weight: 800; color: var(--c); line-height: 1.3; }
.rb-kpi-l { font-size: 12.5px; color: var(--rb-muted); line-height: 1.5; }
.rb-callout { border-left: 4px solid var(--c); background: var(--cb); padding: 10px 14px; border-radius: 0 10px 10px 0; font-weight: 600; }
.rb-callout-t { display: block; color: var(--c); margin-bottom: 2px; }
.rb-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 10px; }
.rb-card { border: 1px solid var(--rb-line); border-top: 3px solid var(--c); border-radius: 10px; padding: 10px 12px; background: var(--rb-bg); }
.rb-card-h { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
.rb-card-id { font-weight: 800; color: var(--c); }
.rb-badge { font-size: 11.5px; font-weight: 700; border-radius: 99px; padding: 0 9px; background: var(--cb); color: var(--c); white-space: nowrap; }
.rb-card-t { font-weight: 700; margin: 4px 0 6px; line-height: 1.45; }
.rb-cf { display: flex; gap: 8px; font-size: 12.5px; line-height: 1.5; padding: 2px 0; border-top: 1px dashed var(--rb-line); }
.rb-cf span { color: var(--rb-muted); flex: none; min-width: 4.5em; }
.rb-cf b { font-weight: 500; }
.rb-timeline { list-style: none; padding: 0; margin: 0; max-width: none; position: relative; }
.rb-timeline li { display: grid; grid-template-columns: 92px 1fr; gap: 14px; padding: 6px 0; position: relative; margin: 0; }
.rb-timeline li::before { content: ""; position: absolute; left: 100px; top: 14px; width: 10px; height: 10px; border-radius: 50%; background: var(--c); }
.rb-timeline li.estimate::before { background: var(--rb-surface); border: 2px dashed var(--c); width: 6px; height: 6px; }
.rb-timeline li::after { content: ""; position: absolute; left: 104px; top: 26px; bottom: -8px; width: 2px; background: var(--rb-line); }
.rb-timeline li:last-child::after { display: none; }
.rb-timeline time { font-variant-numeric: tabular-nums; font-weight: 700; color: var(--c); text-align: right; font-size: 13.5px; }
.rb-timeline li > div { padding-left: 16px; }
.rb-timeline b { display: block; }
.rb-timeline span { color: var(--rb-muted); font-size: 13px; }
.rb-shots.compare { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.rb-shots.single { display: grid; gap: 12px; }
.rb-shot { margin: 0; position: relative; }
.rb-shot-frame { position: relative; border: 1px solid var(--rb-line); border-radius: 8px; overflow: hidden; }
.rb-shot-frame img { display: block; width: 100%; height: auto; }
.rb-shot-missing { padding: 28px 16px; color: var(--rb-danger); background: var(--rb-danger-bg); font-weight: 600; }
.rb-hl { position: absolute; border: 3px solid var(--rb-hl); border-radius: 6px; box-shadow: 0 0 0 2px rgba(0,0,0,.25); }
.rb-hl span { position: absolute; left: -3px; top: -24px; background: var(--rb-hl); color: #1D2530; font-size: 12px; font-weight: 800; padding: 1px 8px; border-radius: 5px 5px 5px 0; white-space: nowrap; }
.rb-shot-tag { position: absolute; z-index: 2; left: 8px; top: 8px; background: var(--c); color: #fff; font-size: 12px; font-weight: 800; padding: 1px 10px; border-radius: 99px; }
.rb-shot figcaption { font-size: 13px; color: var(--rb-muted); margin-top: 6px; }
.rb-ev { border: 1px solid var(--rb-line); border-radius: 10px; background: var(--rb-bg); margin-bottom: 8px; }
.rb-ev summary { cursor: pointer; padding: 8px 14px; font-weight: 600; }
.rb-ev-id { display: inline-block; min-width: 2.6em; color: var(--rb-info); font-weight: 800; }
.rb-ev-body { padding: 0 16px 10px; font-size: 13.5px; }
.rb-ev-body ul { max-width: none; }
.rb-src { color: var(--rb-muted); font-size: 12.5px; margin-bottom: 4px; }
.rb-placeholder { border: 2px dashed var(--rb-line); border-radius: 12px; padding: 18px; color: var(--rb-muted); text-align: center; margin: 0 0 22px; }
.rb-error { border: 1px solid var(--rb-danger); background: var(--rb-danger-bg); color: var(--rb-danger); border-radius: 10px; padding: 10px 14px; margin: 0 0 18px; }
.rb-error b { display: block; }
.rb-error span { font-family: ui-monospace, monospace; font-size: 12.5px; word-break: break-word; }
@media (max-width: 760px) { .rb-shots.compare { grid-template-columns: 1fr; } }
@media print {
  .rb-fig, .rb-card, .rb-kpi-cell, .rb-shot, .rb-ev { break-inside: avoid; }
  .rb-scroll .rb-body { overflow: visible; }
}
"""

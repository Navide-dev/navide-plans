"""Report blocks: validation, static rendering, document slots and templates."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

import pytest

import report_blocks as rb

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE = json.loads((FIXTURES / "report_blocks" / "sample_blocks.json").read_text(encoding="utf-8"))
TEMPLATE = (FIXTURES / "plan_template.html").read_text(encoding="utf-8")
GOLDEN = FIXTURES / "report_blocks" / "investigation_golden.html"


def _assets(src: str) -> bytes | None:
    path = FIXTURES / "report_blocks" / Path(src).name
    return path.read_bytes() if src.startswith("assets/") and path.is_file() else None


def _sample() -> list[dict]:
    return copy.deepcopy(SAMPLE)


def _investigation() -> str:
    return rb.render_document(rb.apply_template(TEMPLATE, "investigation"), _sample(), _assets)


def _without_islands(text: str) -> str:
    return re.sub(r'<script type="application/json" id="plan-(?:meta|blocks)">[\s\S]*?</script>', "", text)


# ---------------------------------------------------------------- golden + CSP


def test_investigation_report_matches_the_golden_snapshot() -> None:
    rendered = _investigation()
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(rendered, encoding="utf-8", newline="")
    assert rendered == GOLDEN.read_text(encoding="utf-8")


def test_every_block_type_is_in_the_sample() -> None:
    assert sorted({b["type"] for b in SAMPLE}) == sorted(rb.BLOCK_TYPES)


def test_rendered_output_has_no_script_handler_or_external_resource() -> None:
    document = _investigation()
    # Everything the renderer wrote: the slots and the component CSS.
    body = "".join(m.group(0) for m in rb.SLOT_RE.finditer(document)) + rb.RB_CSS_RE.search(document).group(0)
    assert body.count('class="rb-block"') == len(SAMPLE)
    assert "<script" not in _without_islands(document).lower()
    assert "<script" not in body.lower()
    assert not re.search(r"https?:|file:|javascript:|//[a-z0-9]", body, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", body, re.IGNORECASE)
    assert not re.search(r"<(?:iframe|object|embed|link|base|meta http-equiv|foreignObject)", body, re.IGNORECASE)
    assert not re.search(r"@import|url\((?!#rb-arrow-)", body)
    for src in re.findall(r'<img src="([^"]*)"', body):
        assert src.startswith("data:image/"), src


def test_component_css_uses_theme_variables_not_fixed_colours() -> None:
    rules = re.sub(r"--rb-[a-z0-9-]+:[^;]+;", "", rb.COMPONENT_CSS)
    # Only the highlight label text and the tag text keep a fixed colour.
    assert set(re.findall(r"#[0-9A-Fa-f]{3,8}\b", rules)) <= {"#1D2530", "#fff"}


def test_text_is_escaped_everywhere() -> None:
    nasty = '<script>alert(1)</script>"onload=x \'><img src=x onerror=y>'
    blocks = [
        {"id": "k", "type": "kpi", "title": nasty, "items": [{"value": nasty, "label": nasty}]},
        {"id": "f", "type": "flow", "title": nasty, "nodes": [{"id": "a", "title": nasty, "sub": nasty, "lines": [nasty]}, {"id": "b", "title": "b"}],
         "edges": [{"from": "a", "to": "b", "label": nasty}], "note": nasty},
        {"id": "t", "type": "timeline", "events": [{"t": nasty, "title": nasty, "detail": nasty}]},
        {"id": "c", "type": "cards", "items": [{"id": nasty, "title": nasty, "status": nasty, "fields": [[nasty, nasty]]}]},
        {"id": "e", "type": "evidence", "items": [{"id": nasty, "title": nasty, "source": nasty, "lines": [nasty], "code": nasty}]},
        {"id": "o", "type": "callout", "text": nasty, "title": nasty},
        {"id": "b", "type": "bars", "unit": nasty, "items": [{"label": nasty, "value": 1}], "total": {"value": 1, "label": nasty}},
        {"id": "s", "type": "shots", "items": [{"src": "assets/x.png", "tag": nasty, "caption": nasty, "boxes": [{"x": 1, "y": 1, "w": 1, "h": 1, "label": nasty}]}]},
    ]
    assert rb.check_blocks(blocks)["ok"], rb.check_blocks(blocks)
    body = "".join(rb.render_block(b) for b in blocks)
    assert "<script" not in body and "<img src=x" not in body
    assert not re.search(r"\son[a-z]+\s*=", body.replace("&quot;onload=", "").replace(" onerror=y", ""))


# ---------------------------------------------------------------- validation


def test_sample_is_valid_for_the_investigation_template() -> None:
    result = rb.check_blocks(_sample(), "investigation")
    assert result == {"ok": True, "errors": [], "warnings": []}


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda b: b[2]["series"][0]["points"].__setitem__(3, ["later", 1]), "blocks[2].series[0].points[3][0]"),
        (lambda b: b[2]["series"][0]["points"].__setitem__(1, [1]), "blocks[2].series[0].points[1]"),
        (lambda b: b[1]["edges"].__setitem__(0, {"from": "n1", "to": "zz"}) if "edges" in b[1] else b[1].__setitem__("edges", [{"from": "n1", "to": "zz"}]), "blocks[1].edges[0].to"),
        (lambda b: b[0]["items"][0].__setitem__("tone", "red"), "blocks[0].items[0].tone"),
        (lambda b: b[6]["items"][1].__setitem__("src", "https://example.com/a.png"), "blocks[6].items[1].src"),
        (lambda b: b[6]["items"][1].__setitem__("src", "assets/../../secret.png"), "blocks[6].items[1].src"),
        (lambda b: b[6]["items"][0]["boxes"][0].__setitem__("w", 140), "blocks[6].items[0].boxes[0].w"),
        (lambda b: b[3]["items"][0].__setitem__("value", "22GB"), "blocks[3].items[0].value"),
        (lambda b: b[8].__setitem__("type", "table"), "blocks[8].type"),
        (lambda b: b[7].__setitem__("id", b[0]["id"]), "blocks[7].id"),
    ],
)
def test_errors_name_the_json_path_and_a_fix(mutate, path: str) -> None:
    blocks = _sample()
    mutate(blocks)
    result = rb.check_blocks(blocks)
    assert result["ok"] is False
    assert path in [error["path"] for error in result["errors"]], result["errors"]
    assert all(error["message"] and error["fix"] for error in result["errors"])


def test_not_an_array_is_an_error() -> None:
    assert rb.check_blocks({"blocks": []})["errors"][0]["path"] == "blocks"


def test_warnings_for_the_report_rules() -> None:
    blocks = [
        {"id": "k", "type": "kpi", "items": [{"value": 1, "label": "a"}]},
        {"id": "c", "type": "callout", "text": "字" * 121},
        {"id": "e", "type": "evidence", "section": "evidence", "items": [{"title": "log", "open": True}]},
    ]
    codes = {w["code"] for w in rb.check_blocks(blocks)["warnings"]}
    assert codes == {"no-top-figure", "long-paragraph", "evidence-open"}
    # A figure after the kpi satisfies the rule.
    blocks.insert(1, {"id": "t", "type": "timeline", "events": [{"t": "1", "title": "x"}]})
    assert "no-top-figure" not in {w["code"] for w in rb.check_blocks(blocks)["warnings"]}


def test_template_specific_warnings() -> None:
    timeline = [{"id": "t", "type": "timeline", "events": [{"t": "1", "title": "x"}]}]
    assert {w["code"] for w in rb.check_blocks(timeline, "investigation")["warnings"]} == {
        "missing-kpi", "missing-flow", "missing-evidence",
    }
    assert {w["code"] for w in rb.check_blocks(timeline, "proposal")["warnings"]} == {"missing-flow", "missing-compare"}
    assert {w["code"] for w in rb.check_blocks(timeline, "release")["warnings"]} == {"missing-kpi"}
    stray = [dict(timeline[0], section="appendix")]
    assert "unknown-section" in {w["code"] for w in rb.check_blocks(stray, "release")["warnings"]}
    assert rb.check_blocks(timeline, "memo")["errors"][0]["path"] == "template"


def test_unknown_fields_warn_but_do_not_fail() -> None:
    result = rb.check_blocks([{"id": "t", "type": "timeline", "colour": "red", "events": [{"t": "1", "title": "x"}]}])
    assert result["ok"] and result["warnings"][0]["code"] == "unknown-field"


# ---------------------------------------------------------------- layout


def test_text_width_counts_cjk_as_one_em() -> None:
    assert rb.text_width("中文", 10) == 20
    assert rb.text_width("ab", 10) == pytest.approx(11.6)
    lines = rb.wrap_text("記憶體與 swap 用盡 memorystatus kernel", 14, 120)
    assert all(rb.text_width(line, 14) <= 120 for line in lines if len(line) > 1)
    assert "memorystatus" in " ".join(lines)


def _viewbox(markup: str) -> tuple[float, float]:
    width, height = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', markup).groups()
    return float(width), float(height)


def test_flow_wraps_after_four_nodes_unless_told_otherwise() -> None:
    nodes = [{"id": f"n{i}", "title": f"step {i}"} for i in range(6)]
    wrapped = rb.render_block({"id": "f", "type": "flow", "nodes": nodes})
    single_row = rb.render_block({"id": "f", "type": "flow", "nodes": nodes, "wrap": 6})
    wide_w, wide_h = _viewbox(single_row)
    narrow_w, narrow_h = _viewbox(wrapped)
    assert narrow_w < wide_w and narrow_h > wide_h
    assert wrapped.count('class="rb-edge"') == 5


def test_line_chart_draws_estimates_dashed_without_dots() -> None:
    block = next(b for b in _sample() if b["type"] == "line")
    markup = rb.render_block(block)
    assert markup.count('class="rb-series t-warn dashed"') == 2  # the series and its legend swatch
    assert markup.count('class="rb-dot') == sum(len(s["points"]) for s in block["series"] if not s.get("estimate"))
    # A tick repeats only the time while the date stays the same.
    assert ">11-28 22:00<" in markup and ">11-29 00:00<" in markup and ">02:00<" in markup


def test_shots_inline_assets_and_flag_missing_ones() -> None:
    block = next(b for b in _sample() if b["type"] == "shots")
    markup = rb.render_block(block, _assets)
    assert markup.count('<img src="data:image/png;base64,') == 2
    missing = rb.render_block(block, lambda _src: None)
    assert "找不到截圖：assets/after.png" in missing


# ---------------------------------------------------------------- documents


def test_document_without_blocks_is_never_touched() -> None:
    assert rb.refresh_document(TEMPLATE) == TEMPLATE
    handwritten = TEMPLATE.replace("</header>", "</header><svg><text>hand drawn</text></svg>")
    assert rb.refresh_document(handwritten) == handwritten


def test_render_is_idempotent_and_keeps_plan_meta() -> None:
    first = _investigation()
    assert rb.render_document(first, _sample(), _assets) == first
    assert rb.refresh_document(first, _assets) == first
    meta = re.search(r'<script type="application/json" id="plan-meta">[\s\S]*?</script>', TEMPLATE).group(0)
    assert meta in first


def test_island_is_the_source_and_round_trips() -> None:
    document = _investigation()
    island = rb.parse_island(document)
    assert island == {"rendererVersion": rb.RENDERER_VERSION, "blocks": SAMPLE}
    assert "</script" not in json.dumps(island)  # "<" is escaped inside the island


def test_only_the_changed_section_is_redrawn() -> None:
    document = _investigation()
    # Simulate a figure an older renderer drew: same blocks, different markup.
    marked = document.replace('<div class="rb-kpi">', '<div class="rb-kpi" data-old="1">', 1)
    blocks = _sample()
    blocks[-1]["items"][0]["title"] = "macOS 暫停紀錄（更新）"
    updated = rb.render_document(marked, blocks, _assets)
    assert 'data-old="1"' in updated  # top slot untouched
    assert "macOS 暫停紀錄（更新）" in updated
    assert rb.render_document(marked, blocks, _assets, force=True).count('data-old="1"') == 0


def test_hand_edited_island_is_rendered_and_keeps_its_formatting() -> None:
    document = _investigation()
    island = re.search(r'<script type="application/json" id="plan-blocks">[\s\S]*?</script>', document).group(0)
    data = rb.parse_island(document)
    data["blocks"][0]["items"][0]["value"] = "00:37"
    hand = '<script type="application/json" id="plan-blocks">' + json.dumps(data, ensure_ascii=False) + "</script>"
    edited = document.replace(island, hand)
    refreshed = rb.refresh_document(edited, _assets)
    assert hand in refreshed
    assert '<div class="rb-kpi-v">00:37</div>' in refreshed
    assert rb.refresh_document(refreshed, _assets) == refreshed


@pytest.mark.parametrize("bad_island", ['{"blocks": [', '{"blocks": [{"id": "x", "type": "kpi", "items": []}]}', "[]"])
def test_broken_island_keeps_the_last_figures_and_shows_an_error(bad_island: str) -> None:
    document = _investigation()
    island = re.search(r'(<script type="application/json" id="plan-blocks">)[\s\S]*?(</script>)', document)
    broken = document[: island.start()] + island.group(1) + bad_island + island.group(2) + document[island.end():]
    refreshed = rb.refresh_document(broken, _assets)
    assert '<div class="rb-error">' in refreshed
    assert refreshed.count('class="rb-block"') == document.count('class="rb-block"')
    assert rb.refresh_document(refreshed, _assets) == refreshed  # one banner, not a growing pile
    repaired = refreshed.replace(island.group(1) + bad_island + island.group(2), island.group(0))
    fixed = rb.refresh_document(repaired, _assets)
    assert '<div class="rb-error">' not in fixed


def test_blocks_added_to_a_plain_plan_go_after_the_header() -> None:
    blocks = [
        {"id": "t", "type": "timeline", "events": [{"t": "1", "title": "x"}]},
        {"id": "e", "type": "evidence", "section": "evidence", "items": [{"title": "log"}]},
    ]
    document = rb.render_document(TEMPLATE, blocks)
    header_end = document.index("</header>")
    top = document.index("<!--rb:slot top")
    evidence = document.index("<!--rb:slot evidence")
    goals = document.index("<h2>Goals</h2>")
    assert header_end < top < evidence < goals
    assert document.index('id="plan-meta"') < document.index('id="plan-blocks"') < document.index('id="rb-css"')
    # Removing every block leaves placeholders, never a stale figure.
    emptied = rb.render_document(document, [])
    assert 'class="rb-block"' not in emptied and emptied.count('class="rb-placeholder"') == 2


@pytest.mark.parametrize("template", rb.TEMPLATES)
def test_templates_lay_out_their_sections(template: str) -> None:
    document = rb.render_document(rb.apply_template(TEMPLATE, template), [])
    names = re.findall(r"<!--rb:slot ([a-z-]+) sha=", document)
    assert names == ["top", *(name for name, _ in rb.TEMPLATE_SECTIONS[template])]
    assert "<h2>Goals</h2>" not in document  # replaced by the report's sections
    assert 'data-todo-id="phase-a"' in document and "<h2>Review Notes</h2>" in document
    assert rb.TEMPLATE_EYEBROW[template] in document
    assert rb.TEMPLATE_TOP_HINT[template] in document


def test_upsert_replaces_in_place_or_inserts_after() -> None:
    blocks = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert [b["id"] for b in rb.upsert_block(blocks, {"id": "b", "x": 1})] == ["a", "b", "c"]
    assert [b["id"] for b in rb.upsert_block(blocks, {"id": "d"}, "a")] == ["a", "d", "b", "c"]
    assert [b["id"] for b in rb.upsert_block(blocks, {"id": "c"}, "a")] == ["a", "c", "b"]
    assert [b["id"] for b in rb.upsert_block(blocks, {"id": "d"})] == ["a", "b", "c", "d"]

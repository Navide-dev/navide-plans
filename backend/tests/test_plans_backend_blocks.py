"""plans.create with template/blocks, plans.set_block, plans.remove_block,
plans.check_blocks, and the redraw after a hand edit of the plan-blocks island."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from test_navide_plans_backend_wire import (  # noqa: F401 - backend_process is a fixture
    CLIENT_META,
    EVENT_FILTER_KEY,
    RUNTIME,
    _read,
    _send,
    backend_process,
)
from test_plans_backend_direct_io import _RootOnlyHost, _call, _value, _workspace

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE = json.loads((FIXTURES / "report_blocks" / "sample_blocks.json").read_text(encoding="utf-8"))
META_RE = re.compile(r'<script type="application/json" id="plan-meta">[\s\S]*?</script>')


def _template_root(tmp_path: Path) -> tuple[Path, _RootOnlyHost]:
    root = _workspace(tmp_path, "mine")
    plans = root / ".agent-team" / "plans"
    (plans / "_template.html").write_text(
        (FIXTURES / "plan_template.html").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (plans / "assets").mkdir()
    (plans / "assets" / "after.png").write_bytes((FIXTURES / "report_blocks" / "after.png").read_bytes())
    return root, _RootOnlyHost({"instance-1": root})


def _blocks(text: str) -> list[dict[str, Any]]:
    island = re.search(r'id="plan-blocks">([\s\S]*?)</script>', text)
    assert island is not None
    return json.loads(island.group(1))["blocks"]


def test_create_with_a_template_and_blocks_renders_the_report(
    backend_process: subprocess.Popen[bytes], tmp_path: Path
) -> None:
    root, host = _template_root(tmp_path)
    created = _value(_call(backend_process, host, "plans.create", {
        "name": "Mac 卡死調查", "overview": "一句話", "todos": [], "template": "investigation", "blocks": SAMPLE,
    }))
    assert created["warnings"] == []
    text = (root / created["rel_path"]).read_text(encoding="utf-8")
    assert _blocks(text) == SAMPLE
    assert text.count('class="rb-block"') == len(SAMPLE)
    assert text.count('<img src="data:image/png;base64,') == 2  # the assets/ shot is inlined
    meta = json.loads(META_RE.search(text).group(0).split(">", 1)[1].rsplit("<", 1)[0])
    assert set(meta) == {"schemaVersion", "name", "overview", "stage", "approvedAt", "todos", "reviewNotes"}
    assert meta["schemaVersion"] == 1


def test_create_without_blocks_is_unchanged(backend_process: subprocess.Popen[bytes], tmp_path: Path) -> None:
    root, host = _template_root(tmp_path)
    created = _value(_call(backend_process, host, "plans.create", {"name": "Plain", "overview": "", "todos": []}))
    assert "warnings" not in created
    text = (root / created["rel_path"]).read_text(encoding="utf-8")
    assert "plan-blocks" not in text and "rb-" not in text


def test_create_with_invalid_blocks_writes_nothing(backend_process: subprocess.Popen[bytes], tmp_path: Path) -> None:
    root, host = _template_root(tmp_path)
    before = sorted(p.name for p in (root / ".agent-team" / "plans").iterdir())
    result = _value(_call(backend_process, host, "plans.create", {
        "name": "Bad", "overview": "", "todos": [], "blocks": [{"id": "k", "type": "kpi", "items": []}],
    }))
    assert result["ok"] is False and result["errors"][0]["path"] == "blocks[0].items"
    assert sorted(p.name for p in (root / ".agent-team" / "plans").iterdir()) == before


def test_check_blocks_validates_without_a_file(backend_process: subprocess.Popen[bytes], tmp_path: Path) -> None:
    _root, host = _template_root(tmp_path)
    result = _value(_call(backend_process, host, "plans.check_blocks", {
        "blocks": [{"id": "t", "type": "timeline", "events": [{"t": "1", "title": "x"}]}], "template": "release",
    }))
    assert result["ok"] is True and [w["code"] for w in result["warnings"]] == ["missing-kpi"]


def test_set_and_remove_block_keep_plan_meta_byte_for_byte(
    backend_process: subprocess.Popen[bytes], tmp_path: Path
) -> None:
    root, host = _template_root(tmp_path)
    created = _value(_call(backend_process, host, "plans.create", {
        "name": "Release", "overview": "", "todos": [{"id": "t1", "content": "Ship"}], "template": "release",
    }))
    target = root / created["rel_path"]
    meta_before = META_RE.search(target.read_text(encoding="utf-8")).group(0)
    rel_path = created["rel_path"]

    kpi = {"id": "kpi", "type": "kpi", "items": [{"value": 12, "label": "改動"}]}
    timeline = {"id": "tl", "type": "timeline", "events": [{"t": "11-29 14:00", "title": "凍結"}]}
    assert _value(_call(backend_process, host, "plans.set_block", {"rel_path": rel_path, "block": timeline}))["ok"]
    result = _value(_call(backend_process, host, "plans.set_block", {"rel_path": rel_path, "block": kpi}))
    assert result["ok"] and result["warnings"] == []
    text = target.read_text(encoding="utf-8")
    assert [b["id"] for b in _blocks(text)] == ["tl", "kpi"]
    assert "rb-placeholder" in text  # the other release sections are still empty
    assert META_RE.search(text).group(0) == meta_before

    bad = _value(_call(backend_process, host, "plans.set_block", {
        "rel_path": rel_path, "block": {"id": "x", "type": "line", "x": {"min": 0, "max": 1}, "y": {}, "series": []},
    }))
    assert bad["ok"] is False and {e["path"] for e in bad["errors"]} >= {"blocks[2].y.min", "blocks[2].series"}
    assert target.read_text(encoding="utf-8") == text

    missing_after = _value(_call(backend_process, host, "plans.set_block", {"rel_path": rel_path, "block": kpi, "after": "nope"}))
    assert missing_after["ok"] is False and missing_after["errors"][0]["path"] == "after"

    removed = _value(_call(backend_process, host, "plans.remove_block", {"rel_path": rel_path, "block_id": "tl"}))
    assert removed["ok"] and removed["removed"] is True
    text = target.read_text(encoding="utf-8")
    assert [b["id"] for b in _blocks(text)] == ["kpi"] and "凍結" not in text
    assert META_RE.search(text).group(0) == meta_before
    again = _value(_call(backend_process, host, "plans.remove_block", {"rel_path": rel_path, "block_id": "tl"}))
    assert again == {"ok": True, "rel_path": rel_path, "removed": False}


def _listen(process: subprocess.Popen[bytes]) -> None:
    _send(process, {
        "jsonrpc": "2.0", "id": "subscription-1", "method": "subscriptions/listen",
        "params": {"_meta": CLIENT_META, "notifications": {EVENT_FILTER_KEY: ["plans.changed"]}, "runtime": RUNTIME},
    })
    acknowledged = watching = False
    while not (acknowledged and watching):
        frame = _read(process)
        acknowledged = acknowledged or frame.get("method") == "notifications/subscriptions/acknowledged"
        watching = watching or (frame.get("method") == "navide/host/call" and frame["params"]["operation"] == "watch")


def _changed(process: subprocess.Popen[bytes], host: _RootOnlyHost, rel_path: str) -> list[str]:
    """Send a change event; serve the bridge calls it causes until the child
    goes quiet. Returns the filesystem operations it asked for."""
    _send(process, {
        "jsonrpc": "2.0", "method": "navide/host/event",
        "params": {
            "origin": {"kind": "subscription", "requestId": "subscription-1"},
            "event": "filesystem.changed",
            "payload": {"changes": [{"path": rel_path, "kind": "modified"}]},
        },
    })
    seen: list[str] = []
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            frame = _read(process, timeout=0.5)
        except Exception:
            break
        if frame.get("method") == "navide/host/call":
            assert frame["params"]["origin"] == {"kind": "subscription", "requestId": "subscription-1"}
            seen.append(frame["params"]["operation"])
            host(process, frame, "instance-1")
    return seen


def test_hand_edit_of_the_island_is_redrawn_and_settles(
    backend_process: subprocess.Popen[bytes], tmp_path: Path
) -> None:
    root, host = _template_root(tmp_path)
    created = _value(_call(backend_process, host, "plans.create", {
        "name": "Investigation", "overview": "", "todos": [], "template": "investigation", "blocks": SAMPLE,
    }))
    target = root / created["rel_path"]
    _listen(backend_process)
    text = target.read_text(encoding="utf-8")
    edited = text.replace('"value": "00:36"', '"value": "00:37"', 1)
    assert edited != text
    target.write_text(edited, encoding="utf-8")

    assert _changed(backend_process, host, created["rel_path"]) == ["resolve_root"]
    redrawn = target.read_text(encoding="utf-8")
    assert '<div class="rb-kpi-v">00:37</div>' in redrawn
    assert '"value": "00:37"' in redrawn  # the author's island text is kept
    # The write's own change event finds nothing left to do.
    assert _changed(backend_process, host, created["rel_path"]) == ["resolve_root"]
    assert target.read_text(encoding="utf-8") == redrawn


def test_change_event_never_rewrites_a_plan_without_blocks(
    backend_process: subprocess.Popen[bytes], tmp_path: Path
) -> None:
    root, host = _template_root(tmp_path)
    old = root / ".agent-team" / "plans" / "old_aaaaaa.html"
    # A hand-written report with its own SVG, as plans were written before blocks.
    old.write_bytes((FIXTURES / "plan_template.html").read_bytes().replace(b"</header>", b"</header><svg></svg>"))
    digest = hashlib.sha256(old.read_bytes()).hexdigest()
    mtime = old.stat().st_mtime_ns
    _listen(backend_process)
    _changed(backend_process, host, ".agent-team/plans/old_aaaaaa.html")
    _changed(backend_process, host, ".agent-team/plans/_template.html")
    assert hashlib.sha256(old.read_bytes()).hexdigest() == digest and old.stat().st_mtime_ns == mtime

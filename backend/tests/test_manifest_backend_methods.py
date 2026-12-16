"""The manifest's backend.methods/events are the Host's allowlists (Navide
0.2.52 projects them instead of its own hard-coded list), so they must name
exactly the methods this backend dispatches and the events it emits."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
MANIFEST = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
SOURCE = (ROOT / "backend" / "plans_backend.py").read_text(encoding="utf-8")


def _dispatched() -> set[str]:
    names = set(re.findall(r'(?:if|elif) name == "(plans\.[a-z_.]+)"', SOURCE))
    for group in re.findall(r"elif name in \{([^}]*)\}", SOURCE):
        names.update(re.findall(r'"(plans\.[a-z_.]+)"', group))
    return names


def test_manifest_methods_are_exactly_the_dispatched_methods() -> None:
    declared = MANIFEST["backend"]["methods"]
    assert len(declared) == len(set(declared))
    assert set(declared) == _dispatched()


def test_manifest_events_are_the_emitted_events() -> None:
    assert MANIFEST["backend"]["events"] == ["plans.changed"]
    assert '"plans.changed"' in SOURCE


def test_the_manifest_needs_navide_0_2_58() -> None:
    # Underscored backend names are accepted from Navide 0.2.52 on, and the
    # top-level agentInstructions field from 0.2.53 on. The plan management
    # agent tools (plan_delete ...) are first-party names only from 0.2.58 on:
    # an older Navide refuses a manifest that declares them, and skips a
    # version it cannot meet.
    assert MANIFEST["engines"]["navide"] == ">=0.2.58"
    assert MANIFEST["apiVersion"] == "^1.5.0"


def test_agent_instructions_are_plain_text_within_the_limit() -> None:
    text = MANIFEST["agentInstructions"]
    assert isinstance(text, str) and text.strip()
    assert len(text.encode("utf-16-le")) // 2 <= 4000
    assert all(ch in "\n\t" or (ord(ch) >= 0x20 and not 0x7F <= ord(ch) <= 0x9F) for ch in text)
    for name in ("plan_create", "plan_update_stage", "plan_update_todo", "plan_set_block", "_spec.md"):
        assert name in text


def test_agent_tools_are_the_plan_tools_on_declared_methods() -> None:
    # Navide 0.2.52 lets navide.plans declare the plan_* core tool names; the
    # core still serves them and its tests keep their schemas equal to these.
    # Navide 0.2.58 adds the plan management tools, which the core runs
    # through its change gate before forwarding them here.
    tools = MANIFEST["backend"]["agentTools"]
    assert sorted(tool["name"] for tool in tools) == sorted([
        "plan_list", "plan_read", "plan_create", "plan_update_stage", "plan_update_todo",
        "plan_add_note", "plan_add_todo", "plan_set_block", "plan_remove_block", "plan_check_blocks",
        "plan_delete", "plan_set_archived", "plan_rename", "plan_edit_note", "plan_delete_note",
        "plan_edit_todo", "plan_delete_todo",
    ])
    assert {tool["method"] for tool in tools} <= set(MANIFEST["backend"]["methods"])

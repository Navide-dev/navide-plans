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


def test_declared_methods_need_navide_0_2_52() -> None:
    # Underscored backend names are accepted from Navide 0.2.52 on.
    assert MANIFEST["engines"]["navide"] == ">=0.2.52"

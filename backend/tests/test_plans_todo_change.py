"""plans.todo_edit / plans.todo_delete: an agent's todo edit and delete (Navide
0.2.58), with the same island and row changes as the review toolbar's."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def child():
    source = Path(__file__).resolve().parents[1] / "plans_backend.py"
    spec = importlib.util.spec_from_file_location("plans_todo_child", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REL = ".agent-team/plans/a_123abc.html"


def plan(todos):
    meta = {"schemaVersion": 1, "name": "P", "stage": "draft", "todos": todos, "reviewNotes": []}
    rows = "\n".join(
        f'  <li data-status="{t["status"]}" data-todo-id="{t["id"]}"><span class="st">{t["status"]}</span> '
        f'<span>{t["content"]}</span></li>'
        for t in todos
    )
    return (
        '<script id="plan-meta" type="application/json">' + json.dumps(meta) + "</script>\n"
        '<ul class="todos">\n' + rows + "\n</ul>\n"
    )


TODOS = [
    {"id": "t1", "content": "First", "status": "pending"},
    {"id": "t2", "content": "Second", "status": "done", "owner": "user"},
]


@pytest.fixture
def io(child, monkeypatch):
    writes = []
    monkeypatch.setattr(child, "_read_text", lambda *args, **kwargs: (plan([dict(t) for t in TODOS]), 5.0))
    monkeypatch.setattr(child, "_write", lambda origin, path, content, mtime: writes.append((path, content, mtime)))
    return writes


def test_edit_changes_the_text_in_the_island_and_the_row(child, io):
    out = child._todo_change({}, {"rel_path": REL, "todo_id": "t2", "content": "  Second <b>  "}, "edit")
    assert out == {"id": "t2", "content": "Second <b>", "status": "done", "owner": "user"}
    [(path, content, mtime)] = io
    assert path == REL and mtime == 5.0
    assert child._parse_plan_meta(content)["todos"][1]["content"] == "Second <b>"
    assert '<span class="st">done</span> <span>Second &lt;b&gt;</span>' in content
    assert "<span>First</span>" in content


def test_delete_removes_the_entry_and_its_row(child, io):
    out = child._todo_change({}, {"rel_path": REL, "todo_id": "t1"}, "delete")
    assert out == {"ok": True, "deleted": "t1"}
    [(_, content, _)] = io
    assert [t["id"] for t in child._parse_plan_meta(content)["todos"]] == ["t2"]
    assert 'data-todo-id="t1"' not in content and 'data-todo-id="t2"' in content


@pytest.mark.parametrize(
    ("args", "action"),
    [
        ({"rel_path": REL, "todo_id": "t9", "content": "x"}, "edit"),
        ({"rel_path": REL, "todo_id": "t1", "content": "   "}, "edit"),
        ({"rel_path": REL, "todo_id": "t1"}, "edit"),
        ({"rel_path": REL, "todo_id": "t1", "content": "x"}, "delete"),
        ({"rel_path": REL, "todo_id": "t9"}, "delete"),
    ],
)
def test_bad_arguments_change_nothing(child, io, args, action):
    with pytest.raises(child.BridgeFailure, match="INVALID_ARGUMENT"):
        child._todo_change({}, args, action)
    assert io == []


def test_a_conflict_is_retried_once_on_fresh_bytes(child, monkeypatch):
    reads = iter([(plan([dict(t) for t in TODOS]), 1.0), (plan([dict(t) for t in TODOS]), 2.0)])
    writes = []
    monkeypatch.setattr(child, "_read_text", lambda *args, **kwargs: next(reads))

    def write(origin, path, content, mtime):
        writes.append(mtime)
        if len(writes) == 1:
            raise child.BridgeFailure("CONFLICT")

    monkeypatch.setattr(child, "_write", write)
    child._todo_change({}, {"rel_path": REL, "todo_id": "t1"}, "delete")
    assert writes == [1.0, 2.0]

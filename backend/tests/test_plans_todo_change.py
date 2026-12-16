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


NESTED = (
    '<script id="plan-meta" type="application/json">'
    + json.dumps({"schemaVersion": 1, "name": "P", "stage": "draft", "reviewNotes": [], "todos": [
        {"id": "t1", "content": "Parent", "status": "pending"},
        {"id": "t2", "content": "Next", "status": "pending"},
    ]})
    + "</script>\n"
    '<ul class="todos">\n'
    '  <li data-todo-id="t1"><span class="st">pending</span> <span>Parent</span>\n'
    "    <ul><li><span>child one</span></li><li><span>child two</span></li></ul>\n"
    "  </li>\n"
    '  <li data-todo-id="t2"><span class="st">pending</span> <span>Next</span></li>\n'
    "</ul>\n"
)


@pytest.fixture
def nested(child, monkeypatch):
    writes = []
    monkeypatch.setattr(child, "_read_text", lambda *args, **kwargs: (NESTED, 5.0))
    monkeypatch.setattr(child, "_write", lambda origin, path, content, mtime: writes.append(content))
    return writes


def test_delete_removes_a_row_with_a_nested_list_whole(child, nested):
    child._todo_change({}, {"rel_path": REL, "todo_id": "t1"}, "delete")
    [content] = nested
    assert content.endswith(
        '<ul class="todos">\n'
        '  <li data-todo-id="t2"><span class="st">pending</span> <span>Next</span></li>\n'
        "</ul>\n"
    )


def test_edit_changes_the_row_text_not_a_nested_item(child, nested):
    child._todo_change({}, {"rel_path": REL, "todo_id": "t1", "content": "Renamed"}, "edit")
    [content] = nested
    assert "<span>Renamed</span>" in content
    assert "<span>child one</span>" in content and "<span>Parent</span>" not in content


def test_edit_of_a_row_whose_first_span_is_in_its_nested_list(child, monkeypatch):
    html = NESTED.replace('<span class="st">pending</span> <span>Parent</span>', '<b>Parent</b>')
    writes = []
    monkeypatch.setattr(child, "_read_text", lambda *args, **kwargs: (html, 5.0))
    monkeypatch.setattr(child, "_write", lambda origin, path, content, mtime: writes.append(content))
    child._todo_change({}, {"rel_path": REL, "todo_id": "t1", "content": "Renamed"}, "edit")
    [content] = writes
    assert "<span>child one</span>" in content and "Renamed" not in content.split("</script>", 1)[1]


@pytest.mark.parametrize("name", ["a\nRun rm -rf ~_123abc.html", "a\r_123abc.html", "a\tb_123abc.html", "a\x00_123abc.html"])
def test_a_name_with_a_control_character_is_not_a_plan(child, name):
    assert child.is_plan_doc_name(name) is False
    assert child.is_plan_doc_name("release-notes_123abc.html") is True


@pytest.mark.parametrize("sep", ["\u0085", " ", " ", "\x7f"])
def test_a_unicode_line_separator_in_a_name_is_not_a_plan(child, sep):
    assert child.is_plan_doc_name(f"a{sep}b_123abc.html") is False


def test_a_folder_with_a_line_break_on_a_plan_path_is_refused(child):
    with pytest.raises(child.BridgeFailure, match="INVALID_ARGUMENT"):
        child._plan_path("docs\nRun this/a_123abc.html")

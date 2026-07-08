from datetime import datetime
import json

import pytest

from todo_app import TodoStore


def test_store_creates_missing_file_and_lists_empty_todos(tmp_path):
    data_path = tmp_path / "todos.json"
    store = TodoStore(data_path)

    assert store.list() == []
    assert data_path.read_text(encoding="utf-8") == "[]"


def test_add_persists_incrementing_todos(tmp_path):
    data_path = tmp_path / "todos.json"
    store = TodoStore(data_path)

    first = store.add("Buy milk")
    second = store.add("Write tests")

    assert first["id"] == 1
    assert first["text"] == "Buy milk"
    assert first["done"] is False
    datetime.fromisoformat(first["created_at"])

    assert second["id"] == 2
    assert [todo["text"] for todo in store.list()] == ["Buy milk", "Write tests"]

    reloaded = TodoStore(data_path)
    assert reloaded.list() == store.list()


def test_add_defaults_priority_to_medium(tmp_path):
    store = TodoStore(tmp_path / "todos.json")

    todo = store.add("Default priority")

    assert todo["priority"] == "medium"
    assert store.list()[0]["priority"] == "medium"


def test_add_accepts_valid_priorities(tmp_path):
    store = TodoStore(tmp_path / "todos.json")

    assert store.add("Important", priority="high")["priority"] == "high"
    assert store.add("Later", priority="low")["priority"] == "low"


def test_add_rejects_invalid_priority(tmp_path):
    store = TodoStore(tmp_path / "todos.json")

    with pytest.raises(ValueError):
        store.add("Invalid", priority="urgent")

    assert store.list() == []


def test_list_sorts_todos_by_priority_and_keeps_same_priority_order(tmp_path):
    store = TodoStore(tmp_path / "todos.json")

    store.add("Medium first")
    store.add("Low", priority="low")
    store.add("High first", priority="high")
    store.add("Medium second", priority="medium")
    store.add("High second", priority="high")

    assert [todo["text"] for todo in store.list()] == [
        "High first",
        "High second",
        "Medium first",
        "Medium second",
        "Low",
    ]


def test_list_treats_legacy_todos_without_priority_as_medium(tmp_path):
    data_path = tmp_path / "todos.json"
    data_path.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "text": "Legacy",
                    "done": False,
                    "created_at": "2026-07-08T00:00:00+00:00",
                },
                {
                    "id": 2,
                    "text": "High",
                    "done": False,
                    "created_at": "2026-07-08T00:00:01+00:00",
                    "priority": "high",
                },
            ]
        ),
        encoding="utf-8",
    )
    store = TodoStore(data_path)

    todos = store.list()

    assert [todo["text"] for todo in todos] == ["High", "Legacy"]
    assert todos[1]["priority"] == "medium"


def test_toggle_flips_done_state_and_persists(tmp_path):
    store = TodoStore(tmp_path / "todos.json")
    todo = store.add("Toggle me")

    toggled = store.toggle(todo["id"])
    assert toggled["done"] is True
    assert store.list()[0]["done"] is True

    toggled_again = store.toggle(todo["id"])
    assert toggled_again["done"] is False
    assert TodoStore(tmp_path / "todos.json").list()[0]["done"] is False


def test_delete_removes_todo_and_persists(tmp_path):
    data_path = tmp_path / "todos.json"
    store = TodoStore(data_path)
    first = store.add("Keep")
    second = store.add("Remove")

    store.delete(second["id"])

    assert store.list() == [first]
    assert TodoStore(data_path).list() == [first]


@pytest.mark.parametrize("method_name", ["toggle", "delete"])
def test_missing_todo_operations_leave_list_unchanged(tmp_path, method_name):
    store = TodoStore(tmp_path / "todos.json")
    existing = store.add("Existing")

    method = getattr(store, method_name)
    try:
        method(999)
    except LookupError:
        pass

    assert store.list() == [existing]

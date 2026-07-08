from datetime import datetime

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

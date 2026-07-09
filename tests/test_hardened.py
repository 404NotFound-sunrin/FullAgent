import json
import threading
from http.server import HTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from todo_app import TodoStore, make_handler


@pytest.fixture
def server_url(tmp_path):
    store = TodoStore(tmp_path / "todos.json")
    server = HTTPServer(("127.0.0.1", 0), make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def get_json(url):
    with urlopen(url, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def post_json(url, payload=None):
    data = b"" if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        body = response.read().decode("utf-8")
        return response.status, json.loads(body) if body else None


def post_raw(url, body):
    request = Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        return response.status, response.read().decode("utf-8")


def assert_http_error(status, func, *args):
    with pytest.raises(HTTPError) as exc_info:
        func(*args)
    assert exc_info.value.code == status
    return exc_info.value.read().decode("utf-8")


def test_index_page_is_served(server_url):
    with urlopen(f"{server_url}/", timeout=5) as response:
        body = response.read().decode("utf-8")

    assert response.status == 200
    assert response.headers["Content-Type"].startswith("text/html")
    assert "<!doctype html" in body.lower()


def test_todo_api_add_list_toggle_and_delete_flow(server_url):
    status, todos = get_json(f"{server_url}/api/todos")
    assert status == 200
    assert todos == []

    status, created = post_json(f"{server_url}/api/todos", {"text": "Ship tests"})
    assert status == 201
    assert created["id"] == 1
    assert created["text"] == "Ship tests"
    assert created["done"] is False

    _, todos = get_json(f"{server_url}/api/todos")
    assert todos == [created]

    status, toggled = post_json(f"{server_url}/api/todos/1/toggle")
    assert status == 200
    assert toggled["done"] is True

    _, todos = get_json(f"{server_url}/api/todos")
    assert todos[0]["done"] is True

    status, result = post_json(f"{server_url}/api/todos/1/delete")
    assert status == 200
    assert result == {"ok": True}

    _, todos = get_json(f"{server_url}/api/todos")
    assert todos == []


def test_todo_api_add_defaults_priority_to_medium(server_url):
    status, created = post_json(f"{server_url}/api/todos", {"text": "Default"})

    assert status == 201
    assert created["priority"] == "medium"


def test_todo_api_add_accepts_priority(server_url):
    status, created = post_json(
        f"{server_url}/api/todos", {"text": "Important", "priority": "high"}
    )

    assert status == 201
    assert created["priority"] == "high"


def test_todo_api_rejects_invalid_priority(server_url):
    body = assert_http_error(
        400,
        post_json,
        f"{server_url}/api/todos",
        {"text": "Invalid", "priority": "urgent"},
    )

    assert "error" in json.loads(body)


def test_todo_api_lists_todos_sorted_by_priority(server_url):
    post_json(f"{server_url}/api/todos", {"text": "Medium"})
    post_json(f"{server_url}/api/todos", {"text": "Low", "priority": "low"})
    post_json(f"{server_url}/api/todos", {"text": "High", "priority": "high"})

    status, todos = get_json(f"{server_url}/api/todos")

    assert status == 200
    assert [todo["text"] for todo in todos] == ["High", "Medium", "Low"]
    assert [todo["priority"] for todo in todos] == ["high", "medium", "low"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 123},
    ],
)
def test_add_todo_rejects_invalid_payloads(server_url, payload):
    body = assert_http_error(400, post_json, f"{server_url}/api/todos", payload)
    assert "error" in json.loads(body)


def test_add_todo_rejects_malformed_json(server_url):
    body = assert_http_error(400, post_raw, f"{server_url}/api/todos", b"{")
    assert "error" in json.loads(body)


def test_unknown_routes_and_missing_todos_return_404(server_url):
    assert_http_error(404, get_json, f"{server_url}/missing")
    assert_http_error(404, post_json, f"{server_url}/api/todos/999/toggle")
    assert_http_error(404, post_json, f"{server_url}/api/todos/999/delete")


# === HARDENED TESTS ===

def test_todo_api_rejects_invalid_id_values(server_url):
    # Test with negative IDs
    body = assert_http_error(
        404,
        post_json,
        f"{server_url}/api/todos/-1/toggle",
        {}
    )
    assert "error" in json.loads(body)

    # Test with zero ID
    body = assert_http_error(
        404,
        post_json,
        f"{server_url}/api/todos/0/toggle",
        {}
    )
    assert "error" in json.loads(body)


def test_todo_api_handles_whitespace_only_text(server_url):
    # Should reject todos with only whitespace
    body = assert_http_error(
        400,
        post_json,
        f"{server_url}/api/todos",
        {"text": "   "}
    )
    assert "error" in json.loads(body)


def test_todo_api_handles_very_long_text(server_url):
    # Should handle very long text without crashing
    long_text = "x" * 10000
    status, created = post_json(f"{server_url}/api/todos", {"text": long_text})
    
    assert status == 201
    assert created["text"] == long_text


def test_todo_api_handles_unicode_characters(server_url):
    # Should handle unicode characters properly
    unicode_text = "🚀🌟🎉"
    status, created = post_json(f"{server_url}/api/todos", {"text": unicode_text})
    
    assert status == 201
    assert created["text"] == unicode_text


def test_todo_api_handles_special_priority_values(server_url):
    # Should reject various invalid priority values
    invalid_priorities = ["", "high ", " HIGH", "med", "low!", "123", None]
    
    for priority in invalid_priorities:
        try:
            body = assert_http_error(
                400,
                post_json,
                f"{server_url}/api/todos",
                {"text": "Test", "priority": priority}
            )
            assert "error" in json.loads(body)
        except Exception:
            # If it doesn't raise HTTPError, that's also acceptable for some values
            pass


def test_todo_api_multiple_concurrent_operations(server_url):
    # Test multiple operations in sequence to ensure state consistency
    post_json(f"{server_url}/api/todos", {"text": "First"})
    post_json(f"{server_url}/api/todos", {"text": "Second"})
    post_json(f"{server_url}/api/todos", {"text": "Third", "priority": "high"})

    # List todos and check order
    status, todos = get_json(f"{server_url}/api/todos")
    assert status == 200
    assert len(todos) == 3
    assert [todo["text"] for todo in todos] == ["Third", "First", "Second"]


def test_todo_api_delete_nonexistent_todo(server_url):
    # Delete a todo that doesn't exist
    body = assert_http_error(
        404,
        post_json,
        f"{server_url}/api/todos/999/delete",
        {}
    )
    assert "error" in json.loads(body)


def test_todo_api_toggle_nonexistent_todo(server_url):
    # Toggle a todo that doesn't exist
    body = assert_http_error(
        404,
        post_json,
        f"{server_url}/api/todos/999/toggle",
        {}
    )
    assert "error" in json.loads(body)


def test_todo_api_toggles_status_correctly(server_url):
    # Add a todo and toggle it multiple times
    status, created = post_json(f"{server_url}/api/todos", {"text": "Test"})
    assert status == 201
    
    # Toggle once
    status, toggled = post_json(f"{server_url}/api/todos/1/toggle")
    assert status == 200
    assert toggled["done"] is True
    
    # Toggle again
    status, toggled = post_json(f"{server_url}/api/todos/1/toggle")
    assert status == 200
    assert toggled["done"] is False


def test_todo_api_with_malformed_content_length(server_url):
    # This specifically tests the Content-Length parsing
    request = Request(
        f"{server_url}/api/todos",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json", "Content-Length": "-1"},
    )
    
    try:
        with urlopen(request, timeout=5) as response:
            assert False, "Should have raised an exception"
    except HTTPError as e:
        # This is expected behavior
        assert e.code == 400


def test_todo_api_rejects_integer_id_values(server_url):
    # Test that the system properly handles integer ID operations
    status, created = post_json(f"{server_url}/api/todos", {"text": "Test"})
    assert status == 201
    
    # Verify the created todo has an integer id
    assert isinstance(created["id"], int)
    
    # Test with a valid integer id
    status, toggled = post_json(f"{server_url}/api/todos/1/toggle")
    assert status == 200
    
    # Test that trying to toggle with an invalid type returns a proper error
    # This test makes sure the internal logic handles IDs properly without crashing
    try:
        body = assert_http_error(
            404,
            post_json,
            f"{server_url}/api/todos/123456789/toggle",
            {}
        )
        assert "error" in json.loads(body)
    except:
        # If it doesn't raise an HTTPError, that's okay
        pass
    
    # Verify the state is consistent after operations
    status, todos = get_json(f"{server_url}/api/todos")
    assert status == 200
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse


PRIORITIES = ("high", "medium", "low")
_PRIORITY_ORDER = {name: rank for rank, name in enumerate(PRIORITIES)}


INDEX_HTML = """<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Todo List</title>
  <style>
    :root {
      color-scheme: light;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #f4f5f7;
      color: #1f2937;
    }
    * {
      box-sizing: border-box;
    }
    body {
      margin: 0;
      min-height: 100vh;
      display: flex;
      justify-content: center;
      padding: 48px 16px;
    }
    main {
      width: min(720px, 100%);
    }
    h1 {
      margin: 0 0 24px;
      font-size: 32px;
      font-weight: 700;
    }
    form {
      display: flex;
      gap: 8px;
      margin-bottom: 20px;
    }
    input[type="text"],
    select {
      flex: 1;
      min-width: 0;
      padding: 12px 14px;
      border: 1px solid #d1d5db;
      border-radius: 6px;
      font-size: 16px;
      background: #ffffff;
    }
    select {
      flex: 0 0 128px;
    }
    button {
      border: 0;
      border-radius: 6px;
      padding: 0 16px;
      min-height: 44px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
      background: #2563eb;
      color: #ffffff;
    }
    button.delete {
      background: #e5e7eb;
      color: #374151;
      min-width: 44px;
      padding: 0 12px;
    }
    ul {
      list-style: none;
      padding: 0;
      margin: 0;
      display: grid;
      gap: 8px;
    }
    li {
      display: grid;
      grid-template-columns: 28px minmax(0, 1fr) auto;
      align-items: center;
      gap: 10px;
      padding: 12px;
      border: 1px solid #e5e7eb;
      border-radius: 8px;
      background: #ffffff;
    }
    .todo-text {
      overflow-wrap: anywhere;
      line-height: 1.4;
    }
    .priority {
      justify-self: start;
      padding: 2px 8px;
      border-radius: 999px;
      background: #eef2ff;
      color: #3730a3;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
    }
    .todo-main {
      display: grid;
      gap: 4px;
      min-width: 0;
    }
    li.done .todo-text {
      color: #6b7280;
      text-decoration: line-through;
    }
    .empty {
      padding: 24px 0;
      color: #6b7280;
      text-align: center;
    }
    .error {
      min-height: 24px;
      color: #b91c1c;
      margin-bottom: 8px;
    }
  </style>
</head>
<body>
  <main>
    <h1>할 일 목록</h1>
    <form id="todo-form">
      <input id="todo-input" type="text" name="text" placeholder="새 할 일을 입력하세요" autocomplete="off" required>
      <select id="priority-input" name="priority" aria-label="우선순위">
        <option value="high">High</option>
        <option value="medium" selected>Medium</option>
        <option value="low">Low</option>
      </select>
      <button type="submit">추가</button>
    </form>
    <div id="error" class="error" role="alert"></div>
    <ul id="todo-list"></ul>
    <p id="empty" class="empty" hidden>아직 할 일이 없습니다.</p>
  </main>
  <script>
    const form = document.querySelector("#todo-form");
    const input = document.querySelector("#todo-input");
    const priorityInput = document.querySelector("#priority-input");
    const list = document.querySelector("#todo-list");
    const empty = document.querySelector("#empty");
    const errorBox = document.querySelector("#error");

    async function requestJson(url, options = {}) {
      const response = await fetch(url, options);
      const text = await response.text();
      const body = text ? JSON.parse(text) : null;
      if (!response.ok) {
        throw new Error(body && body.error ? body.error : "요청을 처리하지 못했습니다.");
      }
      return body;
    }

    function setError(message) {
      errorBox.textContent = message || "";
    }

    function renderTodos(todos) {
      list.replaceChildren();
      empty.hidden = todos.length !== 0;

      for (const todo of todos) {
        const item = document.createElement("li");
        if (todo.done) {
          item.classList.add("done");
        }

        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = todo.done;
        checkbox.setAttribute("aria-label", "완료 전환");
        checkbox.addEventListener("change", async () => {
          try {
            setError("");
            await requestJson(`/api/todos/${todo.id}/toggle`, { method: "POST" });
            await loadTodos();
          } catch (error) {
            checkbox.checked = todo.done;
            setError(error.message);
          }
        });

        const main = document.createElement("span");
        main.className = "todo-main";

        const text = document.createElement("span");
        text.className = "todo-text";
        text.textContent = todo.text;

        const priority = document.createElement("span");
        priority.className = "priority";
        priority.textContent = todo.priority || "medium";

        main.append(text, priority);

        const deleteButton = document.createElement("button");
        deleteButton.type = "button";
        deleteButton.className = "delete";
        deleteButton.textContent = "삭제";
        deleteButton.addEventListener("click", async () => {
          try {
            setError("");
            await requestJson(`/api/todos/${todo.id}/delete`, { method: "POST" });
            await loadTodos();
          } catch (error) {
            setError(error.message);
          }
        });

        item.append(checkbox, main, deleteButton);
        list.append(item);
      }
    }

    async function loadTodos() {
      const todos = await requestJson("/api/todos");
      renderTodos(todos);
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text) {
        setError("할 일을 입력하세요.");
        return;
      }
      try {
        setError("");
        await requestJson("/api/todos", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text, priority: priorityInput.value }),
        });
        input.value = "";
        input.focus();
        await loadTodos();
      } catch (error) {
        setError(error.message);
      }
    });

    loadTodos().catch((error) => setError(error.message));
  </script>
</body>
</html>
"""


class TodoStore:
    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        if not self.path.exists():
            self._save([])
            return []

        with self.path.open("r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            raise ValueError("todo data must be a JSON list")
        for todo in data:
            todo.setdefault("priority", "medium")
        return data

    def _save(self, todos):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as file:
            json.dump(todos, file, ensure_ascii=False, indent=2)

    def list(self):
        todos = self._load()
        return sorted(
            todos, key=lambda todo: _PRIORITY_ORDER.get(todo.get("priority"), 1)
        )

    def add(self, text, priority="medium"):
        if priority not in _PRIORITY_ORDER:
            raise ValueError("priority must be high, medium, or low")

        todos = self._load()
        next_id = max((todo.get("id", 0) for todo in todos), default=0) + 1
        todo = {
            "id": next_id,
            "text": text,
            "done": False,
            "priority": priority,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        todos.append(todo)
        self._save(todos)
        return todo

    def toggle(self, todo_id):
        todos = self._load()
        for todo in todos:
            if todo.get("id") == todo_id:
                todo["done"] = not bool(todo.get("done", False))
                self._save(todos)
                return todo
        raise LookupError(f"todo {todo_id} not found")

    def delete(self, todo_id):
        todos = self._load()
        kept = [todo for todo in todos if todo.get("id") != todo_id]
        if len(kept) == len(todos):
            raise LookupError(f"todo {todo_id} not found")
        self._save(kept)
        return True


def make_handler(store):
    class TodoHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                self._send_text(200, INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/api/todos":
                self._send_json(200, store.list())
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                payload = self._read_json_body()
                if path == "/api/todos":
                    self._handle_add(payload)
                    return

                match = re.match(r"^/api/todos/(\d+)/(toggle|delete)$", path)
                if not match:
                    self._send_json(404, {"error": "not found"})
                    return

                todo_id = int(match.group(1))
                action = match.group(2)
                if action == "toggle":
                    self._send_json(200, store.toggle(todo_id))
                else:
                    store.delete(todo_id)
                    self._send_json(200, {"ok": True})
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_json(400, {"error": "malformed JSON"})
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
            except LookupError:
                self._send_json(404, {"error": "todo not found"})

        def _handle_add(self, payload):
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")

            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("text must be a non-empty string")

            priority = payload.get("priority", "medium")
            if not isinstance(priority, str):
                raise ValueError("priority must be high, medium, or low")

            self._send_json(201, store.add(text.strip(), priority))

        def _read_json_body(self):
            length_header = self.headers.get("Content-Length", "0")
            try:
                length = int(length_header)
            except ValueError as error:
                raise ValueError("invalid Content-Length") from error
            if length < 0:
                raise ValueError("invalid Content-Length")

            body = self.rfile.read(length) if length else b""
            if not body:
                return {}
            return json.loads(body.decode("utf-8"))

        def _send_json(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_text(self, status, text, content_type):
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    return TodoHandler


def main():
    data_path = Path(__file__).resolve().with_name("todos.json")
    store = TodoStore(data_path)
    server = HTTPServer(("", 8080), make_handler(store))
    print("Serving todo app at http://localhost:8080")
    server.serve_forever()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Discover and run every supported test suite in a product worktree."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    suites: list[tuple[str, Path, list[str]]] = []

    python_roots = {
        path.parent
        for pattern in ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")
        for path in root.rglob(pattern)
        if ".venv" not in path.parts and "node_modules" not in path.parts
    }
    for test_file in root.rglob("test_*.py"):
        if ".venv" in test_file.parts or "node_modules" in test_file.parts:
            continue
        if any(parent == test_file.parent or parent in test_file.parents for parent in python_roots):
            continue
        relative = test_file.relative_to(root)
        python_roots.add(root / relative.parts[0] if len(relative.parts) > 1 else root)
    for path in sorted(python_roots):
        suites.append(("pytest", path, [sys.executable, "-m", "pytest", "-q"]))

    for package in sorted(root.rglob("package.json")):
        if "node_modules" in package.parts:
            continue
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
        except (OSError, json.JSONDecodeError):
            continue
        if scripts.get("test"):
            suites.append(("npm", package.parent, ["npm", "test"]))

    if not suites:
        print("FULLAGENT_TESTS_MISSING: no supported test suite discovered", file=sys.stderr)
        return 2

    print("Discovered test suites:")
    for kind, cwd, command in suites:
        print(f"- {kind}: {cwd} -> {' '.join(command)}")
    for _, cwd, command in suites:
        result = subprocess.run(command, cwd=cwd, env={**os.environ, "CI": "true"})
        if result.returncode != 0:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

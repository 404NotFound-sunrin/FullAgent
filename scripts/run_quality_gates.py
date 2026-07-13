#!/usr/bin/env python3
"""Run deterministic release gates advertised by a product repository."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


SKIP_DIRS = {
    ".git", ".venv", "node_modules", "dist", "build", "coverage",
    "runs", "worktrees", "__pycache__", ".pytest_cache",
}
SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".java",
    ".kt", ".go", ".rs", ".rb", ".php", ".cs", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".html", ".css", ".scss", ".sql", ".sh",
}


def run(label: str, command: list[str], cwd: Path) -> int:
    print(f"\n== {label}: {cwd} -> {' '.join(command)}")
    return subprocess.run(command, cwd=cwd, env={**os.environ, "CI": "true"}).returncode


def package_gates(root: Path) -> list[tuple[str, list[str], Path]]:
    gates: list[tuple[str, list[str], Path]] = []
    for package in sorted(root.rglob("package.json")):
        if any(part in SKIP_DIRS for part in package.parts):
            continue
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
        except (OSError, json.JSONDecodeError):
            continue
        runner = "npm"
        if (package.parent / "pnpm-lock.yaml").exists() and shutil.which("pnpm"):
            runner = "pnpm"
        elif (package.parent / "yarn.lock").exists() and shutil.which("yarn"):
            runner = "yarn"
        for name in (
            "lint", "typecheck", "check", "test:integration", "test:e2e", "build",
        ):
            if name in scripts:
                command = [runner, "run", name] if runner == "npm" else [runner, name]
                gates.append((f"{package.parent.relative_to(root) or '.'}:{name}", command, package.parent))
    return gates


def python_gates(root: Path) -> list[tuple[str, list[str], Path]]:
    gates: list[tuple[str, list[str], Path]] = []
    pyproject = root / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8", errors="replace") if pyproject.exists() else ""
    if ("[tool.ruff" in text or (root / "ruff.toml").exists()) and shutil.which("ruff"):
        gates.append(("ruff", ["ruff", "check", "."], root))
    if ("[tool.mypy" in text or (root / "mypy.ini").exists()) and shutil.which("mypy"):
        gates.append(("mypy", ["mypy", "."], root))
    python_files = [
        path for path in root.rglob("*.py")
        if not any(part in SKIP_DIRS for part in path.relative_to(root).parts)
    ]
    if python_files:
        gates.append(("python-compile", [sys.executable, "-m", "compileall", "-q", "."], root))
    return gates


def safety_scan(root: Path) -> list[str]:
    findings: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        if path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines = text.splitlines()
        if (
            any(line.startswith("<<<<<<< ") for line in lines)
            and any(line == "=======" for line in lines)
            and any(line.startswith(">>>>>>> ") for line in lines)
        ):
            findings.append(f"unresolved merge marker: {path.relative_to(root)}")
    return findings


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    findings = safety_scan(root)
    if findings:
        print("FULLAGENT_QUALITY_FAILED:", file=sys.stderr)
        for finding in findings:
            print(f"- {finding}", file=sys.stderr)
        return 1

    gates = package_gates(root) + python_gates(root)
    if not gates:
        print("No additional lint, typecheck, build, or compile gates discovered.")
        return 0
    for label, command, cwd in gates:
        code = run(label, command, cwd)
        if code != 0:
            print(f"FULLAGENT_QUALITY_FAILED: {label} exited {code}", file=sys.stderr)
            return code
    print("\nFULLAGENT_QUALITY_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

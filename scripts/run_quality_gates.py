#!/usr/bin/env python3
"""Run deterministic release gates advertised by a product repository."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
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
SECRET_FILENAMES = {".env", ".env.local", ".env.production", ".npmrc", ".pypirc"}
PRIVATE_KEY_MARKERS = (
    "-----BEGIN PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
    "-----BEGIN EC PRIVATE KEY-----",
)


@dataclass(frozen=True)
class Discovery:
    gates: list[tuple[str, list[str], Path]]
    findings: list[str]


def run(label: str, command: list[str], cwd: Path) -> int:
    print(f"\n== {label}: {cwd} -> {' '.join(command)}")
    return subprocess.run(command, cwd=cwd, env={**os.environ, "CI": "true"}).returncode


def package_gates(root: Path) -> Discovery:
    gates: list[tuple[str, list[str], Path]] = []
    findings: list[str] = []
    for package in sorted(root.rglob("package.json")):
        relative = package.relative_to(root)
        if package.is_symlink() or any(part in SKIP_DIRS for part in relative.parts):
            continue
        try:
            manifest = json.loads(package.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            findings.append(f"invalid package manifest: {relative}: {exc}")
            continue
        if not isinstance(manifest, dict):
            findings.append(f"invalid package manifest: {relative}: root must be an object")
            continue
        scripts = manifest.get("scripts", {})
        if not isinstance(scripts, dict):
            findings.append(f"invalid package manifest: {relative}: scripts must be an object")
            continue
        runner = "npm"
        if (package.parent / "pnpm-lock.yaml").exists():
            runner = "pnpm"
        elif (package.parent / "yarn.lock").exists():
            runner = "yarn"
        if scripts and not shutil.which(runner):
            findings.append(
                f"missing package runner: {runner} is required by {relative}"
            )
            continue
        for name in (
            "lint", "typecheck", "check", "test:integration", "test:e2e", "build",
        ):
            if name in scripts:
                command = [runner, "run", name] if runner == "npm" else [runner, name]
                gates.append((f"{package.parent.relative_to(root) or '.'}:{name}", command, package.parent))
    return Discovery(gates, findings)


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
        relative = path.relative_to(root)
        if path.is_symlink() or not path.is_file() or any(part in SKIP_DIRS for part in relative.parts):
            continue
        if path.name in SECRET_FILENAMES:
            findings.append(f"sensitive configuration file: {relative}")
            continue
        if path.suffix.lower() not in SOURCE_SUFFIXES and path.suffix.lower() not in {".pem", ".key"}:
            continue
        if path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if path.suffix.lower() in {".pem", ".key"} and any(
            marker in text for marker in PRIVATE_KEY_MARKERS
        ):
            findings.append(f"private key material: {relative}")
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
    package_discovery = package_gates(root)
    findings = safety_scan(root) + package_discovery.findings
    if findings:
        print("FULLAGENT_QUALITY_FAILED:", file=sys.stderr)
        for finding in findings:
            print(f"- {finding}", file=sys.stderr)
        return 1

    gates = package_discovery.gates + python_gates(root)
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

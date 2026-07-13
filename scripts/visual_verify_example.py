#!/usr/bin/env python3
"""Deterministic template for ``commands.visual_verifier``.

Browser evidence is revision-specific and fail-closed. This script exercises
desktop and mobile viewports, records console/network failures, and emits the
same report contract enforced by FullAgent's visual evidence validator.

This script starts the product's dev server, visits a list of pages with a
real browser (Playwright), and writes a markdown report — console errors,
failed requests, and screenshots — to ``{visual_report_file}``. Wire it into
``fullagent.json`` as ``commands.visual_verifier``. Frontend approval is
blocked unless the report is complete and ends in ``VISUAL_APPROVED``.

Requirements: `pip install playwright && playwright install chromium`

Usage:
    python3 visual_verify_example.py <worktree> <visual_report_file> \
        --start "npm run dev" --port 5173 --path / --path /admin
"""

from __future__ import annotations

import argparse
import hashlib
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def wait_for_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://localhost:{port}/", timeout=1)
            return True
        except OSError:
            time.sleep(0.5)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("worktree")
    parser.add_argument("report_file")
    parser.add_argument("--start", required=True, help="Shell command that starts the dev server")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--path", action="append", default=["/"], help="Repeatable: page path to check")
    args = parser.parse_args()

    worktree = Path(args.worktree)
    report_file = Path(args.report_file)
    screenshots_dir = report_file.parent / "visual_screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        report_file.write_text(
            "# Visual Report\n\nVISUAL_BLOCKED\n\nPlaywright is not installed in this "
            "environment. Run `pip install playwright && playwright install "
            "chromium` to enable real browser verification.\n",
            encoding="utf-8",
        )
        return 0

    server = subprocess.Popen(
        args.start, shell=True, cwd=worktree, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    revision = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=worktree, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ).stdout.strip() or "unknown"
    diff = subprocess.run(
        ["git", "diff", "--binary", "HEAD"], cwd=worktree,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ).stdout
    fingerprint = hashlib.sha256(diff).hexdigest()
    sections = [
        "# Visual Report", "", "## Revision", "", f"- HEAD: `{revision}`",
        f"- Fingerprint: {fingerprint}",
        "", "## Runtime", "", f"- Start: `{args.start}`",
        f"- URL: `http://localhost:{args.port}`", "",
    ]
    blocking: list[str] = []
    try:
        if not wait_for_port(args.port):
            sections.extend([
                "VISUAL_BLOCKED", "",
                f"Dev server never came up on port {args.port}.",
            ])
            report_file.write_text("\n".join(sections), encoding="utf-8")
            return 1

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            evidence: dict[str, list[str]] = {"Desktop": [], "Mobile": []}
            viewports = {
                "Desktop": {"width": 1440, "height": 900},
                "Mobile": {"width": 390, "height": 844},
            }
            for label, viewport in viewports.items():
                for path in args.path:
                    page = browser.new_page(viewport=viewport)
                    console_errors: list[str] = []
                    failed_requests: list[str] = []
                    page.on(
                        "console",
                        lambda msg: console_errors.append(msg.text)
                        if msg.type == "error" else None,
                    )
                    page.on(
                        "requestfailed",
                        lambda req: failed_requests.append(f"{req.method} {req.url}"),
                    )
                    url = f"http://localhost:{args.port}{path}"
                    try:
                        page.goto(url, wait_until="networkidle", timeout=15000)
                        stem = path.strip('/').replace('/', '_') or 'root'
                        screenshot_path = screenshots_dir / f"{label.lower()}-{stem}.png"
                        page.screenshot(path=str(screenshot_path))
                        evidence[label].extend([
                            f"- Viewport: {viewport['width']}x{viewport['height']}",
                            f"- Path: `{path}`",
                            f"- Screenshot: {screenshot_path.resolve()}",
                        ])
                        blocking.extend(console_errors)
                        blocking.extend(failed_requests)
                    except Exception as exc:  # noqa: BLE001 - report, don't crash the run
                        blocking.append(f"{label} {path}: {exc}")
                    finally:
                        page.close()
            browser.close()
            sections.extend(["## Desktop Evidence", "", *evidence["Desktop"], ""])
            sections.extend(["## Mobile Evidence", "", *evidence["Mobile"], ""])
            sections.extend([
                "## State Coverage", "",
                "- Base success/navigation states loaded for every configured path.",
                "- Add product-specific loading, empty, error, validation, and modal interactions here.",
                "", "## Accessibility And Motion", "",
                "- Add product-specific keyboard, focus, label, and reduced-motion assertions here.",
                "", "## Console And Network", "",
                *( [f"- {item}" for item in blocking] if blocking else ["none"] ),
                "",
            ])
    finally:
        try:
            os.killpg(os.getpgid(server.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    sections.append("VISUAL_FAILED" if blocking else "VISUAL_APPROVED")
    report_file.write_text("\n".join(sections) + "\n", encoding="utf-8")
    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Template for commands.visual_verifier — copy and adapt per product.

FullAgent's reviewer is a text-only Claude call: it reads the diff, plan, and
architecture.md, but it has never actually rendered a page. That's exactly how
a real bug slipped through once already — a CSS rule that tied in specificity
with a `[hidden]` toggle and left a loading skeleton stuck on screen forever,
while the underlying DOM/data were completely correct. A text diff read alone
cannot catch that; only actually loading the page can.

This script starts the product's dev server, visits a list of pages with a
real browser (Playwright), and writes a markdown report — console errors,
failed requests, and a screenshot per page — to {visual_report_file}. Wire it
into fullagent.json as commands.visual_verifier; it only runs when a diff
touches frontend files (fullagent.py's touches_frontend check) and never
blocks the run by itself. The reviewer prompt reads VISUAL_REPORT and treats
a broken render as blocking feedback.

Requirements: `pip install playwright && playwright install chromium`

Usage:
    python3 visual_verify_example.py <worktree> <visual_report_file> \
        --start "npm run dev" --port 5173 --path / --path /admin
"""

from __future__ import annotations

import argparse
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
            "# Visual Report\n\nSKIPPED: playwright is not installed in this "
            "environment. Run `pip install playwright && playwright install "
            "chromium` to enable real browser verification.\n",
            encoding="utf-8",
        )
        return 0

    server = subprocess.Popen(
        args.start, shell=True, cwd=worktree, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    sections = ["# Visual Report", ""]
    try:
        if not wait_for_port(args.port):
            sections.append(f"FAILED: dev server never came up on port {args.port}.")
            report_file.write_text("\n".join(sections), encoding="utf-8")
            return 1

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for path in args.path:
                # A fresh page per path keeps each path's console/request
                # listeners scoped to that navigation only.
                page = browser.new_page()
                console_errors: list[str] = []
                failed_requests: list[str] = []
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url}"))
                url = f"http://localhost:{args.port}{path}"
                sections.append(f"## {path}")
                try:
                    page.goto(url, wait_until="networkidle", timeout=15000)
                    screenshot_path = screenshots_dir / f"{path.strip('/').replace('/', '_') or 'root'}.png"
                    page.screenshot(path=str(screenshot_path))
                    sections.append(f"- Screenshot: `{screenshot_path}`")
                    sections.append(f"- Console errors: {console_errors or 'none'}")
                    sections.append(f"- Failed requests: {failed_requests or 'none'}")
                except Exception as exc:  # noqa: BLE001 - report, don't crash the run
                    sections.append(f"- FAILED to load: {exc}")
                finally:
                    page.close()
                sections.append("")
            browser.close()
    finally:
        import os
        import signal
        try:
            os.killpg(os.getpgid(server.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    report_file.write_text("\n".join(sections), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""FullAgent PM dashboard.

Serves a live web dashboard for project managers on top of the run artifacts
FullAgent already writes (runs/<run-id>/state.json and messages/*.md).

Usage:
    python3 pm_dashboard.py                 # serve ./runs on port 8787
    python3 pm_dashboard.py --port 9000
    python3 pm_dashboard.py --runs-dir ./runs
    python3 pm_dashboard.py --demo          # seed sample runs and serve them
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MODEL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
MODEL_EFFORTS = {
    "claude": {"low", "medium", "high", "max"},
    "codex": {"minimal", "low", "medium", "high", "xhigh"},
}

# Agent roster mirrors the stages in fullagent.py. `stage` matches the
# current_stage values written to state.json and the stage frontmatter in
# messages/*.md. Owners are defaults; apply_config_roles() overrides them from
# the `roles` block in fullagent.json so a role swap shows up here too.
AGENTS = [
    {"stage": "skill_detector", "name": "Skill Detector", "owner": "FullAgent", "desc": "작업 유형 분류"},
    {"stage": "brainstormer", "name": "Brainstormer", "owner": "Claude", "desc": "가정·방향 정리"},
    {"stage": "planner", "name": "Planner", "owner": "Claude", "desc": "plan.md 작성"},
    {"stage": "architect", "name": "Architect", "owner": "Claude", "desc": "모듈 구조·경계 설계"},
    {"stage": "test_writer", "name": "Test Writer", "owner": "Codex", "desc": "테스트 먼저 작성"},
    {"stage": "implementer", "name": "Implementer", "owner": "Codex", "desc": "워크트리에서 구현"},
    {"stage": "answerer", "name": "Answerer", "owner": "Claude", "desc": "팀원 질문 답변"},
    {"stage": "tester", "name": "Test Runner", "owner": "FullAgent", "desc": "테스트 명령 실행"},
    {"stage": "fixer", "name": "Fixer", "owner": "Codex", "desc": "실패 테스트 수리"},
    {"stage": "quality_gate", "name": "Quality Gate", "owner": "FullAgent", "desc": "린트·타입·빌드 검증"},
    {"stage": "visual_verifier", "name": "Visual Auditor", "owner": "Codex", "desc": "실브라우저 UI·모션 검증"},
    {"stage": "codex_reviewer", "name": "Independent Reviewer", "owner": "Codex", "desc": "독립 결함·보안 심사"},
    {"stage": "reviewer", "name": "Reviewer", "owner": "Claude", "desc": "diff 승인·거절"},
    {"stage": "review_fixer", "name": "Review Fixer", "owner": "Codex", "desc": "리뷰 피드백 반영"},
    {"stage": "judge", "name": "Judge", "owner": "Claude", "desc": "아레나 승자 선정"},
    {"stage": "splitter", "name": "Splitter", "owner": "Claude", "desc": "태스크 샤드 분할"},
    {"stage": "merge_fixer", "name": "Merge Fixer", "owner": "Codex", "desc": "머지 충돌 해결"},
    {"stage": "integrator", "name": "Integrator", "owner": "Codex", "desc": "샤드 간 통합 배선"},
]


def apply_config_roles(runs_dir: Path) -> None:
    """Override AGENTS owners from fullagent.json `roles` (e.g. "Codex Planner"
    → owner "Codex") so the dashboard follows a role swap without edits here."""
    repo = repo_root(runs_dir)
    if repo is None:
        return
    config_file = repo / "fullagent.json"
    if not config_file.exists():
        return
    try:
        roles = json.loads(config_file.read_text(encoding="utf-8")).get("roles")
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(roles, dict):
        return
    for agent in AGENTS:
        role = roles.get(agent["stage"], "")
        owner = str(role).split(" ", 1)[0] if role else ""
        if owner in {"Claude", "Codex", "FullAgent"}:
            agent["owner"] = owner


# Canonical pipeline used for progress. Sub-stages map onto it via ALIAS.
PIPELINE = [
    "skill_detector",
    "worktree",
    "brainstormer",
    "planner",
    "test_writer",
    "implementer",
    "tester",
    "reviewer",
    "done",
]
ALIAS = {
    "task": "skill_detector",
    "fixer": "tester",
    "quality_gate": "tester",
    "visual_verifier": "reviewer",
    "codex_reviewer": "reviewer",
    "diff": "reviewer",
    "review_fixer": "reviewer",
    "answerer": "implementer",
    "arena": "implementer",
    "judge": "reviewer",
    "splitter": "planner",
    "architect": "planner",
    "shard": "implementer",
    "merge": "tester",
    "merge_fixer": "tester",
    "integrator": "tester",
    "synthesizer": "tester",
    "commit": "done",
    "pr": "done",
}

FAILED_STATUSES = {
    "failed", "worktree_not_writable", "implementation_missing", "tests_missing",
    "tests_failed", "quality_failed", "review_rejected", "integration_failed", "interrupted",
    "shards_failed", "merge_failed", "timed_out", "cancelled", "budget_exhausted",
}
STALE_AFTER_SECONDS = 20 * 60


def pipeline_index(stage: str) -> int:
    stage = ALIAS.get(stage, stage)
    return PIPELINE.index(stage) if stage in PIPELINE else 0


def parse_message(path: Path, with_body: bool = False) -> dict[str, str]:
    message = {"stage": "", "role": "", "title": "", "created_at": ""}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return message
    if not lines or lines[0].strip() != "---":
        return message
    body_start = 0
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            body_start = index + 1
            break
        key, _, value = line.partition(":")
        key = key.strip()
        if key in message:
            message[key] = value.strip()
    if with_body:
        message["body"] = "\n".join(lines[body_start:]).strip()[:20000]
    return message


# Artifact files each stage produces, shown in the per-run and per-agent views.
ARTIFACT_FILES = [
    ("task.md", "태스크"),
    ("brainstorm.md", "브레인스톰"),
    ("plan.md", "계획"),
    ("architecture.md", "모듈 아키텍처"),
    ("conversation.md", "에이전트 대화"),
    ("test-plan.md", "테스트 플랜"),
    ("visual_report.md", "시각 검증"),
    ("codex-review.md", "독립 리뷰"),
    ("questions.md", "질문"),
    ("answers.md", "답변"),
    ("candidates.md", "아레나 후보"),
    ("judge.md", "심사"),
    ("diff.patch", "diff"),
    ("review.md", "리뷰"),
    ("report.md", "리포트"),
]

AGENT_ARTIFACTS = {
    "brainstormer": ["brainstorm.md"],
    "planner": ["plan.md"],
    "architect": ["architecture.md"],
    "test_writer": ["test-plan.md"],
    "implementer": ["diff.patch", "questions.md", "conversation.md"],
    "answerer": ["answers.md", "conversation.md"],
    "reviewer": ["review.md"],
    "review_fixer": ["diff.patch"],
    "fixer": ["diff.patch"],
    "quality_gate": [],
    "visual_verifier": ["visual_report.md"],
    "codex_reviewer": ["codex-review.md"],
    "judge": ["judge.md", "candidates.md"],
    "skill_detector": [],
    "tester": [],
}


def safe_run_dir(runs_dir: Path, run_id: str) -> Path | None:
    run_dir = (runs_dir / run_id).resolve()
    if run_dir.parent != runs_dir.resolve() or not (run_dir / "state.json").exists():
        return None
    return run_dir


def run_detail(runs_dir: Path, run_id: str) -> dict[str, Any]:
    run_dir = safe_run_dir(runs_dir, run_id)
    if run_dir is None:
        return {"error": "run not found"}
    try:
        state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"error": "unreadable state"}
    messages = [
        parse_message(path, with_body=True)
        for path in sorted(run_dir.glob("messages/*.md"))
    ]
    artifacts = []
    for name, label in ARTIFACT_FILES:
        path = run_dir / name
        if path.exists():
            content = path.read_text(encoding="utf-8", errors="replace")
            artifacts.append(
                {"name": name, "label": label, "size": len(content), "content": content[:60000]}
            )
    logs = []
    for path in sorted(run_dir.glob("*.log")):
        content = path.read_text(encoding="utf-8", errors="replace")
        logs.append({"name": path.name, "size": len(content), "content": content[-30000:]})
    return {
        "run_id": run_id,
        "title": state.get("title", run_id),
        "status": state.get("status", "unknown"),
        "current_stage": state.get("current_stage", ""),
        "branch": state.get("branch", ""),
        "worktree": state.get("worktree", ""),
        "models": state.get("models", {}),
        "updated_at": state.get("updated_at", ""),
        "winner": state.get("winner", ""),
        "stage_metrics": state.get("stage_metrics", {}),
        "total_cost_usd": state.get("total_cost_usd", 0),
        "total_estimated_cost_usd": state.get("total_estimated_cost_usd", 0),
        "total_tokens_in": state.get("total_tokens_in", 0),
        "total_tokens_out": state.get("total_tokens_out", 0),
        "messages": messages,
        "artifacts": artifacts,
        "logs": logs,
    }


def agent_detail(runs_dir: Path, stage: str) -> dict[str, Any]:
    agent = next((a for a in AGENTS if a["stage"] == stage), None)
    if agent is None:
        return {"error": "unknown agent"}
    activities = []
    artifacts = []
    for state_file in sorted(runs_dir.glob("*/state.json")):
        run_dir = state_file.parent
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        run_title = state.get("title", run_dir.name)
        for path in sorted(run_dir.glob("messages/*.md")):
            message = parse_message(path, with_body=True)
            if message["stage"] == stage:
                activities.append(
                    {**message, "run_id": run_dir.name, "run_title": run_title}
                )
        for name in AGENT_ARTIFACTS.get(stage, []):
            artifact = run_dir / name
            if artifact.exists():
                content = artifact.read_text(encoding="utf-8", errors="replace")
                artifacts.append(
                    {
                        "run_id": run_dir.name,
                        "run_title": run_title,
                        "name": name,
                        "size": len(content),
                        "content": content[:40000],
                    }
                )
    activities.sort(key=lambda item: item["created_at"], reverse=True)
    artifacts.sort(key=lambda item: item["run_id"], reverse=True)
    return {**agent, "activities": activities[:50], "artifacts": artifacts[:10]}


def load_runs(runs_dir: Path) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    if not runs_dir.exists():
        return runs
    for state_file in sorted(runs_dir.glob("*/state.json")):
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        run_dir = state_file.parent
        messages = [parse_message(path) for path in sorted(run_dir.glob("messages/*.md"))]
        status = state.get("status", "unknown")
        stage = state.get("current_stage", "task")
        index = pipeline_index(stage)
        updated_at = state.get("updated_at", "")
        stale = False
        pid = int(state.get("orchestrator_pid", 0) or 0)
        process_alive = False
        if pid:
            try:
                os.kill(pid, 0)
                process_alive = True
            except (OSError, ProcessLookupError):
                pass
        if status == "running" and updated_at:
            # Shard/arena parents idle while waiting on children; judge staleness
            # by the freshest child instead of the parent's own timestamp.
            freshest = updated_at
            if stage in ("shard", "arena"):
                children = state.get("shard_children", []) + state.get("arena_children", [])
                for child_id in children:
                    child_file = runs_dir / child_id / "state.json"
                    try:
                        child_updated = json.loads(
                            child_file.read_text(encoding="utf-8")
                        ).get("updated_at", "")
                        freshest = max(freshest, child_updated)
                    except (OSError, json.JSONDecodeError):
                        continue
            try:
                updated = dt.datetime.fromisoformat(freshest)
                stale = (dt.datetime.now() - updated).total_seconds() > STALE_AFTER_SECONDS
            except ValueError:
                pass
        diff_bytes = 0
        files_changed: list[str] = []
        diff_file = run_dir / "diff.patch"
        if diff_file.exists():
            diff_text = diff_file.read_text(encoding="utf-8", errors="replace")
            diff_bytes = len(diff_text)
            files_changed = sorted(
                {
                    line[6:]
                    for line in diff_text.splitlines()
                    if line.startswith("+++ b/")
                }
            )
        runs.append(
            {
                "run_id": state.get("run_id", run_dir.name),
                "title": state.get("title", run_dir.name),
                "status": status,
                "winner": state.get("winner", ""),
                "diff_bytes": diff_bytes,
                "files_changed": files_changed,
                "stale": stale,
                "orphaned": status == "running" and pid > 0 and not process_alive,
                "orchestrator_pid": pid,
                "current_stage": stage,
                "branch": state.get("branch", ""),
                "models": state.get("models", {}),
                "updated_at": updated_at,
                "progress": round(index / (len(PIPELINE) - 1), 3),
                "detected_skills": state.get("detected_skills", []),
                "questioner": state.get("questioner", ""),
                "attempts": {
                    "test": state.get("test_attempt", 0),
                    "fix": state.get("fix_attempt", 0),
                    "review": state.get("review_attempt", 0),
                    "review_fix": state.get("review_fix_attempt", 0),
                    "question": state.get("question_round", 0),
                },
                "message_count": len(messages),
                "messages": messages,
                "dashboard_file": state.get("dashboard_file", ""),
                "total_cost_usd": state.get("total_cost_usd", 0),
                "total_tokens_in": state.get("total_tokens_in", 0),
                "total_tokens_out": state.get("total_tokens_out", 0),
            }
        )
    runs.sort(key=lambda run: run.get("updated_at", ""), reverse=True)
    return runs


def agent_states(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    running = [run for run in runs if run["status"] == "running"]
    agents = []
    for agent in AGENTS:
        stage = agent["stage"]
        status, run_title = "idle", ""
        for run in running:
            current = run["current_stage"]
            if current == stage:
                status, run_title = "working", run["title"]
                break
            if current == "answerer" and run.get("questioner") == stage:
                status, run_title = "asking", run["title"]
                break
            if pipeline_index(stage) < pipeline_index(current):
                status, run_title = "done", run["title"]
            elif status == "idle":
                status, run_title = "waiting", run["title"]
        last_activity = ""
        last_at = ""
        for run in runs:
            for message in run["messages"]:
                if message["stage"] == stage and message["created_at"] >= last_at:
                    last_at = message["created_at"]
                    last_activity = f"{message['title']} · {run['title']}"
        agents.append(
            {
                **agent,
                "status": status,
                "run_title": run_title,
                "last_activity": last_activity,
                "last_activity_at": last_at,
            }
        )
    return agents


def collect_status(runs_dir: Path) -> dict[str, Any]:
    runs = load_runs(runs_dir)
    agents = agent_states(runs)
    feed = []
    for run in runs:
        for message in run["messages"]:
            feed.append({**message, "run_title": run["title"], "run_id": run["run_id"]})
    feed.sort(key=lambda message: message["created_at"], reverse=True)
    for run in runs:
        run["messages"] = run["messages"][-3:]
    return {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "runs_dir": str(runs_dir),
        "summary": {
            "total_runs": len(runs),
            "running": sum(run["status"] == "running" for run in runs),
            "approved": sum(run["status"] == "approved" for run in runs),
            "failed": sum(run["status"] in FAILED_STATUSES for run in runs),
            "agents_total": len(agents),
            "agents_working": sum(agent["status"] == "working" for agent in agents),
        },
        "agents": agents,
        "runs": runs,
        "feed": feed[:15],
    }


def seed_demo(demo_dir: Path) -> None:
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    now = dt.datetime.now()

    def iso(minutes_ago: int) -> str:
        return (now - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")

    def write_run(
        run_id: str,
        title: str,
        status: str,
        stage: str,
        minutes_ago: int,
        extra: dict[str, Any],
        messages: list[tuple[int, str, str, str]],
    ) -> None:
        run_dir = demo_dir / run_id
        (run_dir / "messages").mkdir(parents=True)
        state = {
            "run_id": run_id,
            "title": title,
            "status": status,
            "current_stage": stage,
            "branch": f"fullagent/{run_id}",
            "updated_at": iso(minutes_ago),
            **extra,
        }
        (run_dir / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for index, (age, msg_stage, role, msg_title) in enumerate(messages, start=1):
            (run_dir / "messages" / f"{index:03d}-{msg_stage}.md").write_text(
                "\n".join(
                    [
                        "---",
                        f"stage: {msg_stage}",
                        f"role: {role}",
                        f"title: {msg_title}",
                        f"created_at: {iso(age)}",
                        "---",
                        "",
                        f"# {msg_title}",
                        "",
                        "데모 메시지입니다.",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

    write_run(
        "20260708-0110-login-mvp",
        "로그인 MVP 구현",
        "running",
        "answerer",
        1,
        {
            "detected_skills": ["frontend", "backend"],
            "questioner": "implementer",
            "question_round": 1,
        },
        [
            (95, "skill_detector", "FullAgent Skill Detector", "Skills Detected"),
            (90, "brainstormer", "Codex Brainstormer", "Stage Finished"),
            (80, "planner", "Codex Planner", "Stage Finished"),
            (60, "test_writer", "Claude Test Writer", "Stage Finished"),
            (25, "implementer", "Claude Implementer", "Stage Started"),
            (2, "implementer", "Claude Implementer", "Questions Raised: Round 1"),
            (1, "answerer", "Codex Answerer", "Stage Started"),
        ],
    )
    write_run(
        "20260707-2340-search-api",
        "검색 API 추가",
        "approved",
        "done",
        140,
        {"detected_skills": ["backend"], "test_attempt": 1, "review_attempt": 1},
        [
            (300, "planner", "Codex Planner", "Stage Finished"),
            (220, "implementer", "Claude Implementer", "Stage Finished"),
            (180, "tester", "Test Runner", "Tests Passed"),
            (150, "reviewer", "Codex Reviewer", "Review Approved"),
            (140, "orchestrator", "FullAgent", "Report Written"),
        ],
    )
    write_run(
        "20260707-2110-dark-mode",
        "다크 모드 지원",
        "review_rejected",
        "done",
        420,
        {
            "detected_skills": ["frontend"],
            "test_attempt": 3,
            "fix_attempt": 2,
            "review_attempt": 3,
            "review_fix_attempt": 2,
        },
        [
            (600, "planner", "Codex Planner", "Stage Finished"),
            (540, "implementer", "Claude Implementer", "Stage Finished"),
            (500, "tester", "Test Runner", "Tests Passed"),
            (470, "reviewer", "Codex Reviewer", "Review Needs Work"),
            (450, "review_fixer", "Claude Review Fixer", "Stage Finished"),
            (420, "reviewer", "Codex Reviewer", "Review Needs Work"),
        ],
    )


PAGE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FullAgent PM 대시보드</title>
<style>
:root {
  --bg: #f7f6f3; --surface: #fcfcfb; --border: #e4e2dc;
  --text: #1f1e1b; --text-2: #5f5e5a; --text-3: #8b8a84;
  --accent: #185fa5; --accent-bg: #e6f1fb;
  --good: #0ca30c; --warning: #b87905; --critical: #d03b3b;
  --good-bg: #e9f6e9; --warning-bg: #fdf3dc; --critical-bg: #fbe9e9;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #131312; --surface: #1a1a19; --border: #33332f;
    --text: #ececea; --text-2: #b3b2ac; --text-3: #83827c;
    --accent: #85b7eb; --accent-bg: #10283d;
    --good: #4cc24c; --warning: #fab219; --critical: #e46464;
    --good-bg: #14290f; --warning-bg: #33270a; --critical-bg: #391414;
  }
}
* { box-sizing: border-box; margin: 0; }
body {
  background: var(--bg); color: var(--text);
  font: 15px/1.6 system-ui, -apple-system, "Apple SD Gothic Neo", sans-serif;
  padding: 28px 24px 48px;
}
main { max-width: 1080px; margin: 0 auto; display: grid; gap: 28px; }
header { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
h1 { font-size: 20px; font-weight: 600; }
h2 { font-size: 14px; font-weight: 600; color: var(--text-2); margin-bottom: 12px; }
#meta { font-size: 13px; color: var(--text-3); }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
.tile { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
.tile .label { font-size: 12px; color: var(--text-2); }
.tile .value { font-size: 26px; font-weight: 600; font-variant-numeric: tabular-nums; }
.tile .sub { font-size: 12px; color: var(--text-3); }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 12px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; }
.card .top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.card .name { font-weight: 600; font-size: 14px; }
.owner { font-size: 11px; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--text-2); white-space: nowrap; }
.owner.claude { background: var(--accent-bg); color: var(--accent); border-color: transparent; }
.owner.codex { background: var(--good-bg); color: var(--good); border-color: transparent; }
.card .desc { font-size: 12px; color: var(--text-3); }
.status { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; margin-top: 8px; color: var(--text-2); }
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--text-3); flex: none; }
.working .dot { background: var(--good); animation: pulse 1.4s ease-in-out infinite; }
.working .status { color: var(--good); font-weight: 600; }
.asking .dot { background: var(--warning); animation: pulse 1.4s ease-in-out infinite; }
.asking .status { color: var(--warning); font-weight: 600; }
.done .dot { background: var(--accent); }
@keyframes pulse { 50% { opacity: 0.35; } }
.activity { font-size: 12px; color: var(--text-3); margin-top: 6px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.run { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; display: grid; gap: 8px; }
.run .head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.run .title { font-weight: 600; }
.run .sub { font-size: 12px; color: var(--text-3); }
.badge { font-size: 12px; font-weight: 600; padding: 2px 10px; border-radius: 999px; }
.badge.running { background: var(--accent-bg); color: var(--accent); }
.badge.approved { background: var(--good-bg); color: var(--good); }
.badge.failed { background: var(--critical-bg); color: var(--critical); }
.badge.neutral { background: var(--bg); color: var(--text-2); border: 1px solid var(--border); }
.badge.stale { background: var(--warning-bg); color: var(--warning); }
.bar { height: 6px; border-radius: 3px; background: var(--border); overflow: hidden; }
.bar > div { height: 100%; border-radius: 3px; background: var(--accent); transition: width 0.6s; }
.run.approved .bar > div { background: var(--good); }
.run.failed .bar > div { background: var(--critical); }
.chips { display: flex; flex-wrap: wrap; gap: 6px; font-size: 12px; color: var(--text-2); }
.chips span { border: 1px solid var(--border); border-radius: 6px; padding: 1px 8px; background: var(--bg); }
.feed { display: grid; gap: 0; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }
.feed .item { display: flex; gap: 12px; padding: 10px 16px; border-top: 1px solid var(--border); font-size: 13px; align-items: baseline; }
.feed .item:first-child { border-top: none; }
.feed time { color: var(--text-3); font-size: 12px; white-space: nowrap; flex: none; width: 72px; font-variant-numeric: tabular-nums; }
.feed .who { color: var(--accent); font-weight: 600; white-space: nowrap; flex: none; }
.feed .what { color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.empty { text-align: center; color: var(--text-3); padding: 32px; border: 1px dashed var(--border); border-radius: 12px; font-size: 14px; }
[hidden] { display: none !important; }
.form { display: grid; gap: 8px; }
.form label { font-size: 13px; color: var(--text-2); font-weight: 600; margin-top: 6px; }
.form .hint { font-weight: 400; color: var(--text-3); }
.form input[type="text"], .form input[type="number"], .form select, .form textarea {
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  color: var(--text); font-size: 14px; padding: 8px 10px; width: 100%; font-family: inherit;
}
.form textarea { font-family: ui-monospace, monospace; font-size: 13px; line-height: 1.5; resize: vertical; }
.form input:focus, .form select:focus, .form textarea:focus { outline: none; border-color: var(--accent); }
.form-row { display: flex; gap: 16px; align-items: end; flex-wrap: wrap; }
.form-row > div { flex: 1; min-width: 160px; }
.form .check { display: flex; align-items: center; gap: 6px; font-weight: 400; padding: 8px 0; }
.form button.primary {
  background: var(--accent); color: var(--bg); border: none; border-radius: 8px;
  font-size: 14px; font-weight: 600; padding: 10px 22px; cursor: pointer;
}
.form button.primary:disabled { opacity: 0.5; cursor: default; }
#f-result { font-size: 13px; color: var(--text-2); }
.nav { display: flex; gap: 8px; border-bottom: 1px solid var(--border); padding-bottom: 12px; }
.nav button { background: none; border: none; border-radius: 8px; color: var(--text-2); font-size: 14px; padding: 6px 16px; cursor: pointer; }
.nav button.on { background: var(--accent-bg); color: var(--accent); font-weight: 600; }
.card, .run { cursor: pointer; }
.card:hover, .run:hover { border-color: var(--text-3); }
#overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.45); display: flex; justify-content: flex-end; z-index: 10; }
#overlay[hidden] { display: none; }
#panel { background: var(--bg); width: min(760px, 100%); height: 100%; overflow-y: auto; padding: 24px; box-shadow: -8px 0 24px rgba(0,0,0,0.2); }
#panel .head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 4px; }
#panel h2 { font-size: 17px; color: var(--text); margin: 0; }
#panel .sub { font-size: 12px; color: var(--text-3); margin-bottom: 14px; word-break: break-all; }
#panel .close { background: none; border: 1px solid var(--border); border-radius: 8px; color: var(--text-2); font-size: 13px; padding: 4px 12px; cursor: pointer; flex: none; }
.tabs { display: flex; gap: 6px; margin: 14px 0; flex-wrap: wrap; }
.tabs button { background: var(--surface); border: 1px solid var(--border); border-radius: 999px; color: var(--text-2); font-size: 13px; padding: 4px 14px; cursor: pointer; }
.tabs button.on { background: var(--accent-bg); color: var(--accent); border-color: transparent; font-weight: 600; }
.pills { display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; }
.pills button { background: var(--surface); border: 1px solid var(--border); border-radius: 6px; color: var(--text-2); font-size: 12px; padding: 2px 10px; cursor: pointer; }
.pills button.on { color: var(--accent); border-color: var(--accent); }
#panel pre { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px; font-size: 12px; line-height: 1.55; overflow-x: auto; white-space: pre-wrap; word-break: break-word; max-height: 60vh; overflow-y: auto; }
#panel details { border: 1px solid var(--border); border-radius: 10px; background: var(--surface); margin-bottom: 8px; }
#panel summary { padding: 9px 12px; font-size: 13px; cursor: pointer; color: var(--text-2); }
#panel summary b { color: var(--text); font-weight: 600; }
#panel details pre { border: none; border-top: 1px solid var(--border); border-radius: 0 0 10px 10px; margin: 0; max-height: 40vh; }
</style>
</head>
<body>
<main>
  <header>
    <h1>FullAgent PM 대시보드</h1>
    <div id="meta">불러오는 중…</div>
  </header>
  <nav class="nav">
    <button class="on" data-view="status">현황</button>
    <button data-view="deliverables">산출물</button>
    <button data-view="launch">새 작업</button>
  </nav>
  <div id="view-status" style="display:grid;gap:28px">
    <section><div class="tiles" id="tiles"></div></section>
    <section><h2>에이전트</h2><div class="grid" id="agents"></div></section>
    <section><h2>런 현황</h2><div id="runs" style="display:grid;gap:12px"></div></section>
    <section><h2>최근 활동</h2><div class="feed" id="feed"></div></section>
  </div>
  <div id="view-deliverables" hidden>
    <section><h2>산출물 — 결과물이 있는 런</h2><div id="deliverables" style="display:grid;gap:12px"></div></section>
  </div>
  <div id="view-launch" hidden>
    <section class="form">
      <h2>새 작업 — 설계·디자인을 작성해서 에이전트에게 넘기기</h2>
      <label>제품 프로젝트 이름 (필수)</label>
      <input id="f-project" type="text" placeholder="예: fastapi-blog">
      <label>태스크 요약 (한 줄, 필수)</label>
      <input id="f-task" type="text" placeholder="예: 투두리스트에 마감일 기능 추가">
      <div class="form-row">
        <div>
          <label>실행 모드</label>
          <select id="f-mode">
            <option value="default">기본 — 단일 파이프라인</option>
            <option value="fast">빠름 — 브레인스토밍 생략</option>
            <option value="arena">아레나 — N개 경쟁 후 심사</option>
            <option value="shards">샤드 — N조각 분할 병렬</option>
          </select>
        </div>
        <div id="f-count-wrap" hidden>
          <label>개수 (2–5)</label>
          <input id="f-count" type="number" min="2" max="5" value="3">
        </div>
        <div>
          <label>&nbsp;</label>
          <label class="check"><input id="f-overnight" type="checkbox"> 오버나이트 모드</label>
        </div>
      </div>
      <div class="form-row">
        <div>
          <label>Claude 모델</label>
          <input id="f-claude-model" type="text" list="claude-models" value="claude-fable-5" autocomplete="off">
          <datalist id="claude-models">
            <option value="claude-fable-5" label="fable 5">
            <option value="fable"><option value="opus"><option value="sonnet"><option value="haiku">
          </datalist>
        </div>
        <div>
          <label>Claude effort</label>
          <select id="f-claude-effort">
            <option value="low">Low</option><option value="medium">Medium</option>
            <option value="high">High</option><option value="max">Max</option>
          </select>
        </div>
        <div>
          <label>Codex 모델</label>
          <input id="f-codex-model" type="text" list="codex-models" value="gpt-5.6-sol" autocomplete="off">
          <datalist id="codex-models">
            <option value="gpt-5.6-sol" label="5.6 Sol">
            <option value="gpt-5.6-terra" label="5.6 Terra">
            <option value="gpt-5.6-luna" label="5.6 Luna">
            <option value="gpt-5.5"><option value="gpt-5.4">
          </datalist>
        </div>
        <div>
          <label>Codex effort</label>
          <select id="f-codex-effort">
            <option value="minimal">Minimal</option><option value="low">Low</option>
            <option value="medium">Medium</option><option value="high">High</option>
            <option value="xhigh">XHigh</option>
          </select>
        </div>
      </div>
      <label>설계 — brief.md <span class="hint">비워두면 태스크 요약만 전달됩니다. 승인 기준(Acceptance Criteria)과 Non-Goals가 특히 중요합니다.</span></label>
      <textarea id="f-brief" rows="16" spellcheck="false"></textarea>
      <label>디자인 — design.md <span class="hint">화면·컴포넌트·비주얼·인터랙션. 필요 없으면 비워두세요.</span></label>
      <textarea id="f-design" rows="12" spellcheck="false"></textarea>
      <div class="form-row">
        <button id="f-submit" class="primary">🚀 런 시작</button>
        <span id="f-result"></span>
      </div>
    </section>
  </div>
</main>
<div id="overlay" hidden><div id="panel"></div></div>
<script>
const STATUS_LABEL = {
  running: "진행 중", approved: "승인", failed: "실패", tests_failed: "테스트 실패",
  review_rejected: "리뷰 거절", interrupted: "중단", created: "생성됨", dry_run_ready: "드라이런",
  needs_input: "입력 필요", shards_failed: "샤드 실패", merge_failed: "머지 실패",
  worktree_not_writable: "워크트리 쓰기 실패", implementation_missing: "구현 없음",
  tests_missing: "테스트 없음", quality_failed: "품질 게이트 실패", integration_failed: "통합 실패",
};
const AGENT_LABEL = { working: "작업 중", waiting: "대기", done: "이번 런 완료", idle: "유휴", asking: "질문 대기 중" };
const STAGE_LABEL = {
  task: "태스크", skill_detector: "스킬 감지", worktree: "워크트리", brainstormer: "브레인스토밍",
  planner: "계획", architect: "모듈 설계", test_writer: "테스트 작성", implementer: "구현", answerer: "질문 답변", tester: "테스트 실행",
  fixer: "수리", diff: "diff 생성", reviewer: "리뷰", review_fixer: "리뷰 반영",
  quality_gate: "린트·타입·빌드 검증", visual_verifier: "브라우저 UI·모션 검증",
  codex_reviewer: "독립 리뷰",
  arena: "아레나 병렬 실행", judge: "심사",
  splitter: "샤드 분할", shard: "샤드 병렬 실행", merge: "통합 머지", merge_fixer: "충돌 해결",
  integrator: "통합 배선",
  commit: "커밋", pr: "PR", done: "완료",
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const badgeClass = (run) =>
  run.status === "running" ? "running" : run.status === "approved" ? "approved" :
  ["failed","worktree_not_writable","implementation_missing","tests_missing",
   "tests_failed","quality_failed","review_rejected","integration_failed","interrupted"].includes(run.status) ? "failed" : "neutral";
const relTime = (iso) => {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "방금";
  if (s < 3600) return Math.floor(s / 60) + "분 전";
  if (s < 86400) return Math.floor(s / 3600) + "시간 전";
  return Math.floor(s / 86400) + "일 전";
};

function render(data) {
  const s = data.summary;
  document.getElementById("meta").textContent =
    `${data.runs_dir} · ${relTime(data.generated_at) || "방금"} 갱신 · 3초마다 자동 새로고침`;
  document.getElementById("tiles").innerHTML = [
    { label: "전체 런", value: s.total_runs, sub: "runs/ 기준" },
    { label: "진행 중", value: s.running, sub: s.running ? "에이전트 가동 중" : "대기" },
    { label: "승인 완료", value: s.approved, sub: "리뷰 통과" },
    { label: "실패·중단", value: s.failed, sub: "확인 필요" },
    { label: "에이전트", value: `${s.agents_working}/${s.agents_total}`, sub: "작업 중 / 전체" },
  ].map((t) => `<div class="tile"><div class="label">${t.label}</div><div class="value">${t.value}</div><div class="sub">${t.sub}</div></div>`).join("");

  document.getElementById("agents").innerHTML = data.agents.map((a) => `
    <div class="card ${a.status}" data-agent="${esc(a.stage)}">
      <div class="top"><span class="name">${esc(a.name)}</span>
        <span class="owner ${a.owner.toLowerCase()}">${esc(a.owner)}</span></div>
      <div class="desc">${esc(a.desc)}</div>
      <div class="status"><span class="dot"></span>${AGENT_LABEL[a.status] || a.status}${a.status === "working" ? " · " + esc(a.run_title) : ""}</div>
      ${a.last_activity ? `<div class="activity" title="${esc(a.last_activity)}">${relTime(a.last_activity_at)} · ${esc(a.last_activity)}</div>` : ""}
    </div>`).join("");

  const runs = document.getElementById("runs");
  runs.innerHTML = data.runs.length ? data.runs.map((r) => {
    const attempts = [];
    if (r.attempts.question) attempts.push(`질문 ${r.attempts.question}라운드`);
    if (r.attempts.fix) attempts.push(`수리 ${r.attempts.fix}회`);
    if (r.attempts.review) attempts.push(`리뷰 ${r.attempts.review}회`);
    if (r.attempts.review_fix) attempts.push(`리뷰 반영 ${r.attempts.review_fix}회`);
    return `
    <div class="run ${badgeClass(r)}" data-run="${esc(r.run_id)}">
      <div class="head">
        <div><span class="title">${esc(r.title)}</span>
          <div class="sub">${esc(r.run_id)} · ${esc(r.branch)} · ${relTime(r.updated_at)} 갱신</div></div>
        <div>
          ${r.stale ? '<span class="badge stale">지연 의심</span> ' : ""}
          ${r.orphaned ? '<span class="badge failed">프로세스 종료</span> ' : ""}
          <span class="badge ${badgeClass(r)}">${STATUS_LABEL[r.status] || esc(r.status)}</span>
        </div>
      </div>
      <div class="bar"><div style="width:${Math.round(r.progress * 100)}%"></div></div>
      <div class="chips">
        <span>단계: ${STAGE_LABEL[r.current_stage] || esc(r.current_stage)}</span>
        ${r.models?.claude ? `<span>Claude ${esc(r.models.claude.name)} · ${esc(r.models.claude.effort)}</span>` : ""}
        ${r.models?.codex ? `<span>Codex ${esc(r.models.codex.name)} · ${esc(r.models.codex.effort)}</span>` : ""}
        ${attempts.map((a) => `<span>${a}</span>`).join("")}
        ${(r.detected_skills || []).map((k) => `<span>#${esc(k)}</span>`).join("")}
        <span>메시지 ${r.message_count}건</span>
      </div>
    </div>`;
  }).join("") : '<div class="empty">아직 런이 없습니다. <code>python3 fullagent.py "태스크"</code>로 시작하세요.</div>';

  const fmtBytes = (n) => n < 1024 ? n + " B" : (n / 1024).toFixed(1) + " KB";
  const deliverables = data.runs.filter((r) => r.diff_bytes > 0);
  document.getElementById("deliverables").innerHTML = deliverables.length ? deliverables.map((r) => `
    <div class="run ${badgeClass(r)}" data-run="${esc(r.run_id)}" data-jump="artifacts">
      <div class="head">
        <div><span class="title">${esc(r.title)}</span>
          <div class="sub">${esc(r.branch)}${r.winner ? " · 🏆 승자: " + esc(r.winner) : ""} · diff ${fmtBytes(r.diff_bytes)}${r.total_cost_usd ? ` · $${Number(r.total_cost_usd).toFixed(2)}` : ""} · ${relTime(r.updated_at)}</div></div>
        <span class="badge ${badgeClass(r)}">${STATUS_LABEL[r.status] || esc(r.status)}</span>
      </div>
      ${r.files_changed.length ? `<div class="chips">변경 파일: ${r.files_changed.slice(0, 8).map((f) => `<span>${esc(f)}</span>`).join("")}${r.files_changed.length > 8 ? `<span>+${r.files_changed.length - 8}개</span>` : ""}</div>` : ""}
    </div>`).join("") : '<div class="empty">아직 diff가 만들어진 런이 없습니다.</div>';

  document.getElementById("feed").innerHTML = data.feed.length ? data.feed.map((m) => `
    <div class="item"><time>${relTime(m.created_at)}</time>
      <span class="who">${esc(m.role)}</span>
      <span class="what">${esc(m.title)} — ${esc(m.run_title)}</span></div>`).join("")
    : '<div class="item"><span class="what">활동 기록이 없습니다.</span></div>';
}

const overlay = document.getElementById("overlay");
const panel = document.getElementById("panel");
let view = null;

function closePanel() { overlay.hidden = true; view = null; }
overlay.addEventListener("click", (e) => { if (e.target === overlay) closePanel(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePanel(); });

function tabsHtml(tabs) {
  return `<div class="tabs">` + tabs.map((t, i) =>
    `<button class="${i === view.tab ? "on" : ""}" data-tab="${i}">${t}</button>`).join("") + `</div>`;
}
function pillsHtml(items, selected, labelFn) {
  return `<div class="pills">` + items.map((it, i) =>
    `<button class="${i === selected ? "on" : ""}" data-pill="${i}">${esc(labelFn(it))}</button>`).join("") + `</div>`;
}
function timelineHtml(messages) {
  if (!messages.length) return '<div class="empty">기록이 없습니다.</div>';
  return messages.map((m) => `
    <details><summary><b>${esc(m.role)}</b> · ${esc(m.title)} <span style="color:var(--text-3)">· ${relTime(m.created_at)}${m.run_title ? " · " + esc(m.run_title) : ""}</span></summary>
    <pre>${esc(m.body || "(내용 없음)")}</pre></details>`).join("");
}
function stageMetricsHtml(metrics) {
  const entries = Object.entries(metrics || {});
  if (!entries.length) return '<div class="empty">아직 기록된 스테이지 지표가 없습니다.</div>';
  let totalCost = 0, totalIn = 0, totalOut = 0, hasEstimate = false;
  const rows = entries.map(([stage, m]) => {
    const tin = m.tokens_in ?? m.estimated_tokens_in ?? 0;
    const tout = m.tokens_out ?? m.estimated_tokens_out ?? 0;
    const cost = m.cost_usd ?? m.estimated_cost_usd ?? 0;
    const isEst = m.cost_usd === undefined && m.estimated_cost_usd !== undefined;
    if (isEst) hasEstimate = true;
    totalCost += cost; totalIn += tin; totalOut += tout;
    const costLabel = m.cached ? "캐시" : cost ? `$${cost.toFixed(4)}${isEst ? " (추정)" : ""}` : "—";
    return `<tr><td>${esc(stage)}</td><td>${m.duration_seconds ?? 0}s</td>
      <td>${Number(tin).toLocaleString()}</td><td>${Number(tout).toLocaleString()}</td>
      <td>${costLabel}</td><td>${m.attempts ?? "—"}</td><td>${m.fallback_used ? "예" : ""}</td></tr>`;
  }).join("");
  return `<table style="width:100%;border-collapse:collapse" class="metrics">
    <thead><tr><th style="text-align:left">스테이지</th><th>시간</th><th>입력 토큰</th><th>출력 토큰</th><th>비용</th><th>시도</th><th>폴백</th></tr></thead>
    <tbody>${rows}</tbody>
    <tfoot><tr><td><b>합계</b></td><td></td><td><b>${totalIn.toLocaleString()}</b></td>
      <td><b>${totalOut.toLocaleString()}</b></td><td><b>$${totalCost.toFixed(4)}${hasEstimate ? " (일부 추정)" : ""}</b></td><td></td><td></td></tr></tfoot>
  </table>`;
}

function drawPanel() {
  const d = view.data;
  let bodyHtml = "";
  if (view.kind === "run") {
    const tabs = ["타임라인", "산출물", "로그", "비용"];
    if (view.tab === 0) bodyHtml = timelineHtml(d.messages);
    else if (view.tab === 1) {
      bodyHtml = d.artifacts.length
        ? pillsHtml(d.artifacts, view.pill, (a) => a.label) +
          `<pre>${esc(d.artifacts[view.pill].content || "(비어 있음)")}</pre>`
        : '<div class="empty">산출물이 아직 없습니다.</div>';
    } else if (view.tab === 2) {
      bodyHtml = d.logs.length
        ? pillsHtml(d.logs, view.pill, (l) => l.name) +
          `<pre>${esc(d.logs[view.pill].content || "(비어 있음)")}</pre>`
        : '<div class="empty">로그가 아직 없습니다.</div>';
    } else {
      bodyHtml = stageMetricsHtml(d.stage_metrics);
    }
    panel.innerHTML = `
      <div class="head"><h2>${esc(d.title)} <span class="badge ${badgeClass(d)}">${STATUS_LABEL[d.status] || esc(d.status)}</span></h2>
        <button class="close">닫기 ✕</button></div>
      <div class="sub">${esc(d.run_id)} · ${esc(d.branch)} · 단계: ${STAGE_LABEL[d.current_stage] || esc(d.current_stage)}${d.models?.claude ? ` · Claude ${esc(d.models.claude.name)}/${esc(d.models.claude.effort)}` : ""}${d.models?.codex ? ` · Codex ${esc(d.models.codex.name)}/${esc(d.models.codex.effort)}` : ""}${d.winner ? " · 🏆 " + esc(d.winner) : ""}${d.total_cost_usd ? ` · 비용 $${Number(d.total_cost_usd).toFixed(2)}${d.total_estimated_cost_usd ? " (일부 추정)" : ""}` : ""}${d.total_tokens_in ? ` · 토큰 ${Number(d.total_tokens_in).toLocaleString()}/${Number(d.total_tokens_out).toLocaleString()}` : ""}</div>
      ${tabsHtml(tabs)}${bodyHtml}`;
  } else {
    const tabs = ["활동 내역", "산출물"];
    if (view.tab === 0) bodyHtml = timelineHtml(d.activities);
    else {
      bodyHtml = d.artifacts.length
        ? pillsHtml(d.artifacts, view.pill, (a) => `${a.name} · ${a.run_title}`) +
          `<pre>${esc(d.artifacts[view.pill].content || "(비어 있음)")}</pre>`
        : '<div class="empty">이 에이전트의 산출물이 아직 없습니다.</div>';
    }
    panel.innerHTML = `
      <div class="head"><h2>${esc(d.name)} <span class="owner ${d.owner.toLowerCase()}">${esc(d.owner)}</span></h2>
        <button class="close">닫기 ✕</button></div>
      <div class="sub">${esc(d.desc)} · 활동 ${d.activities.length}건</div>
      ${tabsHtml(tabs)}${bodyHtml}`;
  }
  panel.querySelector(".close").onclick = closePanel;
  panel.querySelectorAll("[data-tab]").forEach((b) =>
    b.onclick = () => { view.tab = Number(b.dataset.tab); view.pill = 0; drawPanel(); });
  panel.querySelectorAll("[data-pill]").forEach((b) =>
    b.onclick = () => { view.pill = Number(b.dataset.pill); drawPanel(); });
}

async function openDetail(kind, id, opts) {
  try {
    const data = await (await fetch(`/api/${kind}/` + encodeURIComponent(id))).json();
    if (data.error) return;
    let tab = 0, pill = 0;
    if (opts && opts.jump === "artifacts" && data.artifacts) {
      tab = 1;
      const diffIndex = data.artifacts.findIndex((a) => a.name === "diff.patch");
      pill = diffIndex >= 0 ? diffIndex : 0;
    }
    view = { kind, id, data, tab, pill };
    overlay.hidden = false;
    drawPanel();
  } catch (err) { /* 서버 재시작 중이면 무시 */ }
}

document.getElementById("runs").addEventListener("click", (e) => {
  const el = e.target.closest("[data-run]");
  if (el) openDetail("run", el.dataset.run);
});
document.getElementById("deliverables").addEventListener("click", (e) => {
  const el = e.target.closest("[data-run]");
  if (el) openDetail("run", el.dataset.run, { jump: "artifacts" });
});
document.getElementById("agents").addEventListener("click", (e) => {
  const el = e.target.closest("[data-agent]");
  if (el) openDetail("agent", el.dataset.agent);
});
let templatesLoaded = false;
document.querySelector(".nav").addEventListener("click", async (e) => {
  const button = e.target.closest("[data-view]");
  if (!button) return;
  document.querySelectorAll(".nav button").forEach((b) => b.classList.toggle("on", b === button));
  for (const name of ["status", "deliverables", "launch"]) {
    document.getElementById("view-" + name).hidden = button.dataset.view !== name;
  }
  if (button.dataset.view === "launch" && !templatesLoaded) {
    templatesLoaded = true;
    try {
      const t = await (await fetch("/api/templates")).json();
      if (!document.getElementById("f-brief").value) document.getElementById("f-brief").value = t.brief || "";
      if (!document.getElementById("f-design").value) document.getElementById("f-design").value = t.design || "";
      if (t.models?.claude) {
        document.getElementById("f-claude-model").value = t.models.claude.name || "claude-fable-5";
        document.getElementById("f-claude-effort").value = t.models.claude.effort || "low";
      }
      if (t.models?.codex) {
        document.getElementById("f-codex-model").value = t.models.codex.name || "gpt-5.6-sol";
        document.getElementById("f-codex-effort").value = t.models.codex.effort || "low";
      }
    } catch (err) { /* 템플릿 없이 진행 */ }
  }
});

document.getElementById("f-mode").addEventListener("change", (e) => {
  document.getElementById("f-count-wrap").hidden = !["arena", "shards"].includes(e.target.value);
});

document.getElementById("f-submit").addEventListener("click", async () => {
  const submit = document.getElementById("f-submit");
  const result = document.getElementById("f-result");
  const payload = {
    project: document.getElementById("f-project").value,
    task: document.getElementById("f-task").value,
    mode: document.getElementById("f-mode").value,
    count: document.getElementById("f-count").value,
    overnight: document.getElementById("f-overnight").checked,
    claude_model: document.getElementById("f-claude-model").value,
    claude_effort: document.getElementById("f-claude-effort").value,
    codex_model: document.getElementById("f-codex-model").value,
    codex_effort: document.getElementById("f-codex-effort").value,
    brief: document.getElementById("f-brief").value,
    design: document.getElementById("f-design").value,
  };
  if (!payload.project.trim()) { result.textContent = "⚠️ 제품 프로젝트 이름을 입력하세요."; return; }
  if (!payload.task.trim()) { result.textContent = "⚠️ 태스크 요약을 입력하세요."; return; }
  submit.disabled = true;
  result.textContent = "시작하는 중…";
  try {
    const res = await (await fetch("/api/launch", { method: "POST", body: JSON.stringify(payload) })).json();
    result.textContent = res.error ? "⚠️ " + res.error : "✅ " + res.message;
    if (res.ok) {
      document.getElementById("f-project").value = "";
      document.getElementById("f-task").value = "";
      setTimeout(() => document.querySelector('[data-view="status"]').click(), 1500);
    }
  } catch (err) {
    result.textContent = "⚠️ 서버 요청 실패";
  }
  submit.disabled = false;
});

async function refresh() {
  try {
    const data = await (await fetch("/api/status")).json();
    render(data);
    if (view) {
      const fresh = await (await fetch(`/api/${view.kind}/` + encodeURIComponent(view.id))).json();
      if (!fresh.error) { view.data = fresh; drawPanel(); }
    }
  } catch (err) {
    document.getElementById("meta").textContent = "서버 연결 실패 — 재시도 중…";
  }
}
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


def repo_root(runs_dir: Path) -> Path | None:
    repo = runs_dir.resolve().parent
    return repo if (repo / "fullagent.py").exists() else None


def read_templates(runs_dir: Path) -> dict[str, Any]:
    repo = repo_root(runs_dir)
    templates: dict[str, Any] = {
        "brief": "", "design": "",
        "models": {
            "claude": {"name": "sonnet", "effort": "low"},
            "codex": {"name": "gpt-5.4", "effort": "low"},
        },
    }
    if repo is None:
        return templates
    for name in templates:
        if name == "models":
            continue
        path = repo / "templates" / f"{name}.md"
        if path.exists():
            templates[name] = path.read_text(encoding="utf-8", errors="replace")
    config_file = repo / "fullagent.json"
    if config_file.exists():
        try:
            models = json.loads(config_file.read_text(encoding="utf-8")).get("models")
            if isinstance(models, dict):
                templates["models"] = models
        except (OSError, json.JSONDecodeError):
            pass
    return templates


def selected_models(payload: dict[str, Any]) -> tuple[dict[str, str], str | None]:
    selected: dict[str, str] = {}
    for provider in ("claude", "codex"):
        model = str(payload.get(f"{provider}_model") or "").strip()
        effort = str(payload.get(f"{provider}_effort") or "").strip()
        if model:
            if not MODEL_NAME_PATTERN.fullmatch(model):
                return {}, f"{provider} 모델 이름이 올바르지 않습니다."
            selected[f"{provider}_model"] = model
        if effort:
            if effort not in MODEL_EFFORTS[provider]:
                return {}, f"{provider} effort 값이 올바르지 않습니다."
            selected[f"{provider}_effort"] = effort
    return selected, None


def launch_run(runs_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    repo = repo_root(runs_dir)
    if repo is None:
        return {"error": "데모 모드에서는 런을 시작할 수 없습니다."}
    task = str(payload.get("task") or "").strip()
    project = str(payload.get("project") or "").strip()
    if not project:
        return {"error": "제품 프로젝트 이름을 입력하세요."}
    if not task:
        return {"error": "태스크 요약을 입력하세요."}
    models, model_error = selected_models(payload)
    if model_error:
        return {"error": model_error}
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    inbox = repo / "briefs" / stamp
    inbox.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        str(repo / "fullagent.py"),
        task,
        "--new-project",
        project,
    ]
    for name in ("brief", "design"):
        content = str(payload.get(name) or "").strip()
        if content:
            path = inbox / f"{name}.md"
            path.write_text(content + "\n", encoding="utf-8")
            command.extend([f"--{name}", str(path)])
    mode = payload.get("mode", "default")
    count = max(2, min(5, int(payload.get("count") or 3)))
    if mode == "arena":
        command.extend(["--candidates", str(count), "--cleanup-losers"])
    elif mode == "shards":
        command.extend(["--shards", str(count)])
    elif mode == "fast":
        command.append("--fast")
    if payload.get("overnight"):
        command.append("--overnight")
    for provider in ("claude", "codex"):
        for field in ("model", "effort"):
            key = f"{provider}_{field}"
            if key in models:
                command.extend([f"--{provider}-{field}", models[key]])
    log = open(inbox / "launch.log", "wb")
    process = subprocess.Popen(
        command, cwd=repo, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    )
    log.close()
    return {
        "ok": True,
        "message": (
            f"런 시작됨 ({'기본' if mode == 'default' else mode}, "
            f"Claude {models.get('claude_model', '기본값')}, "
            f"Codex {models.get('codex_model', '기본값')}). 몇 초 뒤 현황 탭에 나타납니다."
        ),
        "inbox": str(inbox),
        "pid": process.pid,
    }


def make_handler(runs_dir: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            path = urllib.parse.unquote(self.path.split("?")[0])
            if path == "/api/status":
                body = json.dumps(collect_status(runs_dir), ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif path.startswith("/api/run/"):
                detail = run_detail(runs_dir, path[len("/api/run/"):])
                body = json.dumps(detail, ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif path.startswith("/api/agent/"):
                detail = agent_detail(runs_dir, path[len("/api/agent/"):])
                body = json.dumps(detail, ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif path == "/api/templates":
                body = json.dumps(read_templates(runs_dir), ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif path == "/":
                body = PAGE.encode("utf-8")
                content_type = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802 (http.server API)
            if self.path.split("?")[0] != "/api/launch":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", 0))
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                payload = {}
            body = json.dumps(launch_run(runs_dir, payload), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="FullAgent PM dashboard server")
    parser.add_argument("--runs-dir", default="runs", help="FullAgent runs directory")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--demo", action="store_true", help="serve seeded demo runs")
    args = parser.parse_args()

    if args.demo:
        runs_dir = Path(tempfile.gettempdir()) / "fullagent-demo-runs"
        seed_demo(runs_dir)
    else:
        runs_dir = Path(args.runs_dir).resolve()
        apply_config_roles(runs_dir)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(runs_dir))
    print(f"FullAgent PM dashboard: http://127.0.0.1:{args.port} (runs: {runs_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

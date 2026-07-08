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
import shutil
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Agent roster mirrors the stages in fullagent.py. `stage` matches the
# current_stage values written to state.json and the stage frontmatter in
# messages/*.md.
AGENTS = [
    {"stage": "skill_detector", "name": "Skill Detector", "owner": "FullAgent", "desc": "작업 유형 분류"},
    {"stage": "brainstormer", "name": "Brainstormer", "owner": "Claude", "desc": "가정·방향 정리"},
    {"stage": "planner", "name": "Planner", "owner": "Claude", "desc": "plan.md 작성"},
    {"stage": "test_writer", "name": "Test Writer", "owner": "Codex", "desc": "테스트 먼저 작성"},
    {"stage": "implementer", "name": "Implementer", "owner": "Codex", "desc": "워크트리에서 구현"},
    {"stage": "answerer", "name": "Answerer", "owner": "Claude", "desc": "팀원 질문 답변"},
    {"stage": "tester", "name": "Test Runner", "owner": "FullAgent", "desc": "테스트 명령 실행"},
    {"stage": "fixer", "name": "Fixer", "owner": "Codex", "desc": "실패 테스트 수리"},
    {"stage": "reviewer", "name": "Reviewer", "owner": "Claude", "desc": "diff 승인·거절"},
    {"stage": "review_fixer", "name": "Review Fixer", "owner": "Codex", "desc": "리뷰 피드백 반영"},
    {"stage": "judge", "name": "Judge", "owner": "Claude", "desc": "아레나 승자 선정"},
]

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
    "diff": "reviewer",
    "review_fixer": "reviewer",
    "answerer": "implementer",
    "arena": "implementer",
    "judge": "reviewer",
    "commit": "done",
    "pr": "done",
}

FAILED_STATUSES = {"failed", "tests_failed", "review_rejected", "interrupted"}
STALE_AFTER_SECONDS = 20 * 60


def pipeline_index(stage: str) -> int:
    stage = ALIAS.get(stage, stage)
    return PIPELINE.index(stage) if stage in PIPELINE else 0


def parse_message(path: Path) -> dict[str, str]:
    message = {"stage": "", "role": "", "title": "", "created_at": ""}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return message
    if not lines or lines[0].strip() != "---":
        return message
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        key = key.strip()
        if key in message:
            message[key] = value.strip()
    return message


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
        if status == "running" and updated_at:
            try:
                updated = dt.datetime.fromisoformat(updated_at)
                stale = (dt.datetime.now() - updated).total_seconds() > STALE_AFTER_SECONDS
            except ValueError:
                pass
        runs.append(
            {
                "run_id": state.get("run_id", run_dir.name),
                "title": state.get("title", run_dir.name),
                "status": status,
                "stale": stale,
                "current_stage": stage,
                "branch": state.get("branch", ""),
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
            (90, "brainstormer", "Claude Brainstormer", "Stage Finished"),
            (80, "planner", "Claude Planner", "Stage Finished"),
            (60, "test_writer", "Codex Test Writer", "Stage Finished"),
            (25, "implementer", "Codex Implementer", "Stage Started"),
            (2, "implementer", "Codex Implementer", "Questions Raised: Round 1"),
            (1, "answerer", "Claude Answerer", "Stage Started"),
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
            (300, "planner", "Claude Planner", "Stage Finished"),
            (220, "implementer", "Codex Implementer", "Stage Finished"),
            (180, "tester", "Test Runner", "Tests Passed"),
            (150, "reviewer", "Claude Reviewer", "Review Approved"),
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
            (600, "planner", "Claude Planner", "Stage Finished"),
            (540, "implementer", "Codex Implementer", "Stage Finished"),
            (500, "tester", "Test Runner", "Tests Passed"),
            (470, "reviewer", "Claude Reviewer", "Review Needs Work"),
            (450, "review_fixer", "Codex Review Fixer", "Stage Finished"),
            (420, "reviewer", "Claude Reviewer", "Review Needs Work"),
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
</style>
</head>
<body>
<main>
  <header>
    <h1>FullAgent PM 대시보드</h1>
    <div id="meta">불러오는 중…</div>
  </header>
  <section><div class="tiles" id="tiles"></div></section>
  <section><h2>에이전트</h2><div class="grid" id="agents"></div></section>
  <section><h2>런 현황</h2><div id="runs" style="display:grid;gap:12px"></div></section>
  <section><h2>최근 활동</h2><div class="feed" id="feed"></div></section>
</main>
<script>
const STATUS_LABEL = {
  running: "진행 중", approved: "승인", failed: "실패", tests_failed: "테스트 실패",
  review_rejected: "리뷰 거절", interrupted: "중단", created: "생성됨", dry_run_ready: "드라이런",
};
const AGENT_LABEL = { working: "작업 중", waiting: "대기", done: "이번 런 완료", idle: "유휴", asking: "질문 대기 중" };
const STAGE_LABEL = {
  task: "태스크", skill_detector: "스킬 감지", worktree: "워크트리", brainstormer: "브레인스토밍",
  planner: "계획", test_writer: "테스트 작성", implementer: "구현", answerer: "질문 답변", tester: "테스트 실행",
  fixer: "수리", diff: "diff 생성", reviewer: "리뷰", review_fixer: "리뷰 반영",
  arena: "아레나 병렬 실행", judge: "심사",
  commit: "커밋", pr: "PR", done: "완료",
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const badgeClass = (run) =>
  run.status === "running" ? "running" : run.status === "approved" ? "approved" :
  ["failed","tests_failed","review_rejected","interrupted"].includes(run.status) ? "failed" : "neutral";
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
    <div class="card ${a.status}">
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
    <div class="run ${badgeClass(r)}">
      <div class="head">
        <div><span class="title">${esc(r.title)}</span>
          <div class="sub">${esc(r.run_id)} · ${esc(r.branch)} · ${relTime(r.updated_at)} 갱신</div></div>
        <div>
          ${r.stale ? '<span class="badge stale">지연 의심</span> ' : ""}
          <span class="badge ${badgeClass(r)}">${STATUS_LABEL[r.status] || esc(r.status)}</span>
        </div>
      </div>
      <div class="bar"><div style="width:${Math.round(r.progress * 100)}%"></div></div>
      <div class="chips">
        <span>단계: ${STAGE_LABEL[r.current_stage] || esc(r.current_stage)}</span>
        ${attempts.map((a) => `<span>${a}</span>`).join("")}
        ${(r.detected_skills || []).map((k) => `<span>#${esc(k)}</span>`).join("")}
        <span>메시지 ${r.message_count}건</span>
      </div>
    </div>`;
  }).join("") : '<div class="empty">아직 런이 없습니다. <code>python3 fullagent.py "태스크"</code>로 시작하세요.</div>';

  document.getElementById("feed").innerHTML = data.feed.length ? data.feed.map((m) => `
    <div class="item"><time>${relTime(m.created_at)}</time>
      <span class="who">${esc(m.role)}</span>
      <span class="what">${esc(m.title)} — ${esc(m.run_title)}</span></div>`).join("")
    : '<div class="item"><span class="what">활동 기록이 없습니다.</span></div>';
}

async function refresh() {
  try {
    const data = await (await fetch("/api/status")).json();
    render(data);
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


def make_handler(runs_dir: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            if self.path.split("?")[0] == "/api/status":
                body = json.dumps(collect_status(runs_dir), ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            elif self.path.split("?")[0] == "/":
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

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(runs_dir))
    print(f"FullAgent PM dashboard: http://127.0.0.1:{args.port} (runs: {runs_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

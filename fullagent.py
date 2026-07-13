#!/usr/bin/env python3
"""
FullAgent workflow orchestrator.

User input -> control-plane task.md -> product-repo git worktree -> planner
-> implementer -> tests -> fixer loop -> diff -> reviewer -> report
-> optional product commit/PR.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = {
    "projects_dir": "../projects",
    "worktree_dir": "../worktrees",
    "max_fix_attempts": 3,
    "max_review_attempts": 4,
    "max_question_rounds": 4,
    "max_stage_retries": 2,
    "default_timeout_seconds": 1800,
    "stage_timeouts": {},
    "child_process_timeout_seconds": 14400,
    "approval_pattern": "(?im)^\\s*APPROVED\\s*$",
    "visual_approval_pattern": "(?im)^\\s*VISUAL_APPROVED\\s*$",
    "codex_review_clear_pattern": "(?im)^\\s*CODEX_REVIEW_CLEAR\\s*$",
    "question_pattern": "(?im)^\\s*QUESTION:\\s*(.+)$",
    "models": {
        "claude": {"name": "sonnet", "effort": "medium"},
        "codex": {"name": "gpt-5.4", "effort": "high"},
    },
    "fallback": {
        "enabled": True,
        "capacity_first_retry_delay_seconds": 30,
        "capacity_retry_budget_seconds": 300,
        "claude_permission_flags": "--permission-mode acceptEdits",
    },
    "codex_quality": {
        "enabled": True,
        "write_agents_md": True,
        "use_image_inputs": True,
        "agent_skills": [
            "fullagent-product-quality", "frontend-design", "taste-skill", "stop-slop",
        ],
        "optional_search_mcp": ["WarpGrep", "@morphllm/morphmcp"],
        "frontend_visual_checks": True,
        "independent_review": False,
    },
    "commands": {
        "skill_detector": "",
        "brainstormer": "",
        "planner": "",
        "architect": "",
        "test_writer": "",
        "implementer": "",
        "answerer": "",
        "tester": "",
        "fixer": "",
        "reviewer": "",
        "review_fixer": "",
        "quality_gate": "",
        "visual_verifier": "",
        "codex_reviewer": "",
        "judge": "",
        "splitter": "",
        "merge_fixer": "",
        "integrator": "",
        "commit": "git add -A && git commit -m {quoted_title}",
        "pr": "",
    },
    "approach_hints": [
        "단순함과 가독성을 최우선으로 하라. 최소한의 코드로 요구사항을 정확히 채워라.",
        "견고함을 최우선으로 하라. 엣지 케이스, 입력 검증, 실패 시나리오를 방어적으로 처리하라.",
        "테스트 주도와 구조를 최우선으로 하라. 커버리지를 넓히고 관심사를 분리하라.",
    ],
    "roles": {
        "skill_detector": "FullAgent Skill Detector",
        "brainstormer": "Claude Brainstormer",
        "planner": "Claude Planner",
        "architect": "Claude Architect",
        "test_writer": "Codex Test Writer",
        "implementer": "Codex Implementer",
        "answerer": "Claude Answerer",
        "tester": "Test Runner",
        "fixer": "Codex Fixer",
        "reviewer": "Claude Reviewer",
        "review_fixer": "Codex Review Fixer",
        "quality_gate": "Release Quality Gate",
        "visual_verifier": "Codex Visual Auditor",
        "codex_reviewer": "Codex Independent Reviewer",
        "judge": "Claude Judge",
        "splitter": "Claude Splitter",
        "merge_fixer": "Codex Merge Fixer",
        "integrator": "Codex Integrator",
        "commit": "Git Committer",
        "pr": "GitHub Publisher",
    },
}

PLACEHOLDER_TASK_PATTERNS = [
    r"^만들고\s*싶은\s*것?\s*설명$",
    r"^뭘\s*만들고\s*싶은지\s*설명$",
    r"^describe\s+what\s+i\s+want\s+to\s+(build|make|create)$",
    r"^explain\s+what\s+i\s+want\s+to\s+(build|make|create)$",
    r"^what\s+i\s+want\s+to\s+(build|make|create)$",
    r"^(todo|tbd|placeholder)$",
    r"^\.+$",
    r"^<your real task>$",
    r"^작업\s*내용$",
    r"^태스크$",
    r"^만들고\s*싶은\s*것$",
]

IMAGE_ATTACHMENT_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic",
}

TEXT_ATTACHMENT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".rst", ".json", ".yaml", ".yml", ".toml",
    ".csv", ".tsv", ".html", ".css", ".js", ".jsx", ".ts", ".tsx", ".py",
}

FULLAGENT_AGENTS_START = "<!-- FULLAGENT:codex-quality:start -->"
FULLAGENT_AGENTS_END = "<!-- FULLAGENT:codex-quality:end -->"
MODEL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")

@dataclass(frozen=True)
class RunContext:
    control_repo: Path
    repo: Path
    run_id: str
    run_dir: Path
    worktree: Path
    task_file: Path
    brainstorm_file: Path
    plan_file: Path
    architecture_file: Path
    test_plan_file: Path
    diff_file: Path
    review_file: Path
    report_file: Path
    state_file: Path
    dashboard_file: Path
    messages_dir: Path
    snapshots_dir: Path
    title: str
    branch: str


def main() -> int:
    args = parse_args()
    control_repo = Path.cwd().resolve()

    if args.init:
        return init_project(control_repo, force=args.force)
    if args.list_runs:
        return list_runs(control_repo)

    config = load_config(control_repo / "fullagent.json")
    apply_model_overrides(config, args)

    if args.doctor:
        return doctor(control_repo, config)

    ensure_git_repo(control_repo)
    ensure_head_exists(control_repo)
    validate_config(config, args)
    repo = resolve_target_repo(control_repo, config, args)
    ensure_git_repo(repo)
    ensure_head_exists(repo)

    task = compose_task(args)
    title = args.title or summarize_title(task)

    if args.candidates and args.shards:
        raise SystemExit("--candidates and --shards cannot be combined")
    if args.candidates:
        if args.candidates < 2:
            raise SystemExit("--candidates needs at least 2")
        if args.dry_run:
            raise SystemExit("--candidates cannot be combined with --dry-run")
        return run_arena(control_repo, repo, config, args, task, title)
    if args.shards:
        if args.shards < 2:
            raise SystemExit("--shards needs at least 2")
        if args.dry_run:
            raise SystemExit("--shards cannot be combined with --dry-run")
        return run_shards(control_repo, repo, config, args, task, title)

    run_id = args.run_id or make_run_id(title)
    ctx = build_run_context(control_repo, repo, config, run_id, title)

    ctx.run_dir.mkdir(parents=True, exist_ok=False)
    ctx.messages_dir.mkdir(parents=True, exist_ok=True)
    ctx.snapshots_dir.mkdir(parents=True, exist_ok=True)
    update_state(ctx, "created", "task", {"models": config["models"]})
    write_task(ctx, task)
    add_message(ctx, "user", "User", "Hackathon Brief", task)

    if not args.overnight and not args.brief and not args.design and is_placeholder_task(args.task):
        return finish_needs_input(ctx, config, args)

    update_state(ctx, "running", "skill_detector")
    run_stage("skill_detector", ctx, config, required=False)
    auto_detect_skills(ctx, task)

    update_state(ctx, "running", "worktree")
    create_worktree(ctx)
    if not verify_worktree_writable(ctx):
        return finish(ctx, "worktree_not_writable", config, args)
    ensure_product_gitignore(ctx)
    write_codex_agents_md(ctx, config)

    status = "failed"
    try:
        if args.dry_run:
            status = "dry_run_ready"
            return finish(ctx, status, config, args)

        if not args.fast:
            update_state(ctx, "running", "brainstormer")
            run_stage("brainstormer", ctx, config, required=False)
            capture_artifact_message(ctx, "brainstormer", config, ctx.brainstorm_file)

        update_state(ctx, "running", "planner")
        run_stage("planner", ctx, config, required=True)
        require_nonempty_artifact(ctx.plan_file, "planner")
        capture_artifact_message(ctx, "planner", config, ctx.plan_file)
        snapshot_worktree(ctx, "03-plan")

        update_state(ctx, "running", "architect")
        run_stage("architect", ctx, config, required=True)
        require_nonempty_artifact(ctx.architecture_file, "architect")
        capture_artifact_message(ctx, "architect", config, ctx.architecture_file)
        snapshot_worktree(ctx, "04-architecture")

        update_state(ctx, "running", "test_writer")
        run_stage_with_answers("test_writer", ctx, config, required=False)
        capture_artifact_message(ctx, "test_writer", config, ctx.test_plan_file)
        snapshot_worktree(ctx, "05-tests")

        update_state(ctx, "running", "implementer")
        run_stage_with_answers("implementer", ctx, config, required=True)
        if not verify_meaningful_implementation(ctx):
            return finish(ctx, "implementation_missing", config, args)
        snapshot_worktree(ctx, "04-implement")

        tests_ok = run_tests_with_fixes(ctx, config)
        if not tests_ok:
            status = (
                "tests_missing"
                if read_state_value(ctx, "test_failure_kind", "") == "missing"
                else "tests_failed"
            )
            return finish(ctx, status, config, args)
        snapshot_worktree(ctx, "05-green")

        if not run_quality_gates_with_fixes(ctx, config):
            return finish(ctx, "quality_failed", config, args)

        approved = run_review_loop(ctx, config)
        if not approved:
            status = "review_rejected"
            return finish(ctx, status, config, args)

        if args.commit:
            update_state(ctx, "running", "commit")
            # Shard mode strips the managed AGENTS.md block before committing
            # shard branches; the single-run commit must do the same so the
            # orchestrator's injected context never lands in product history.
            strip_codex_agents_md(ctx.worktree)
            before_commit = git_head(ctx.worktree)
            run_stage("commit", ctx, config, required=True)
            if git_head(ctx.worktree) == before_commit:
                raise RuntimeError("commit command succeeded without creating a commit")
            snapshot_worktree(ctx, "07-commit")
        if args.pr:
            update_state(ctx, "running", "pr")
            run_stage("pr", ctx, config, required=True)

        status = "approved"
        return finish(ctx, status, config, args)
    except KeyboardInterrupt:
        status = "interrupted"
        add_message(ctx, "orchestrator", "FullAgent", "Interrupted", "Run interrupted by user.")
        return finish(ctx, status, config, args)
    except InfraInterrupted as exc:
        # Provider saturation, not a quality failure: preserve the run for resume.
        status = "infra_interrupted"
        update_state(
            ctx,
            "infra_interrupted",
            read_state_value(ctx, "current_stage", "unknown"),
            {"failure_summary": f"{type(exc).__name__}: {exc}"},
        )
        return finish(ctx, status, config, args)
    except Exception as exc:
        status = "failed"
        update_state(
            ctx,
            "failed",
            read_state_value(ctx, "current_stage", "unknown"),
            {"failure_summary": f"{type(exc).__name__}: {exc}"},
        )
        add_message(
            ctx,
            "orchestrator",
            "FullAgent",
            "Run Failed",
            f"{type(exc).__name__}: {exc}",
        )
        return finish(ctx, status, config, args)
    finally:
        if args.cleanup_worktree:
            subprocess.run(
                ["git", "worktree", "remove", str(ctx.worktree)],
                cwd=ctx.repo,
                check=False,
            )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the FullAgent workflow.")
    parser.add_argument("task", nargs="?", help="User request to save into runs/<id>/task.md.")
    parser.add_argument("--init", action="store_true", help="Create fullagent.json from the example config.")
    parser.add_argument("--force", action="store_true", help="Overwrite files created by --init.")
    parser.add_argument("--doctor", action="store_true", help="Validate git, config, prompts, and local CLIs.")
    parser.add_argument("--list-runs", action="store_true", help="List recent FullAgent runs.")
    parser.add_argument("--dry-run", action="store_true", help="Create run artifacts and worktree, then stop before agents run.")
    parser.add_argument("--brief", help="Path to a hackathon brief or PRD Markdown file.")
    parser.add_argument("--design", help="Path to a design notes file.")
    parser.add_argument("--title", help="Short title used for run and branch names.")
    parser.add_argument("--claude-model", help="Override the Claude model for this run.")
    parser.add_argument(
        "--claude-effort", choices=("low", "medium", "high", "max"),
        help="Override Claude effort for this run.",
    )
    parser.add_argument("--codex-model", help="Override the Codex model for this run.")
    parser.add_argument(
        "--codex-effort", choices=("minimal", "low", "medium", "high", "xhigh"),
        help="Override Codex reasoning effort for this run.",
    )
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument(
        "--target-repo",
        help="Existing product Git repository to modify. It must not be the FullAgent repository.",
    )
    target_group.add_argument(
        "--new-project",
        help="Create or reuse an independent product repository under projects_dir.",
    )
    parser.add_argument(
        "--overnight",
        action="store_true",
        help="Mark this run as unattended hackathon mode in task and report artifacts.",
    )
    parser.add_argument("--commit", action="store_true", help="Commit approved changes.")
    parser.add_argument("--pr", action="store_true", help="Create a PR after commit.")
    parser.add_argument(
        "--candidates",
        type=int,
        default=0,
        help="Arena mode: run N parallel candidate implementations in separate worktrees, then judge the best.",
    )
    parser.add_argument(
        "--cleanup-losers",
        action="store_true",
        help="Arena mode: remove losing candidates' worktrees and branches after judging.",
    )
    parser.add_argument(
        "--shards",
        type=int,
        default=0,
        help="Shard mode: split the task into up to N independent parts, implement each in a parallel worktree, then merge, test, and review the integrated result.",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Skip the brainstormer stage. Use when the task is already a precise spec.",
    )
    parser.add_argument("--approach", help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument(
        "--cleanup-worktree",
        action="store_true",
        help="Remove the worktree after the run finishes.",
    )
    args = parser.parse_args()
    if not (args.init or args.doctor or args.list_runs) and not args.task:
        parser.error("task is required unless --init, --doctor, or --list-runs is used")
    if (
        not (args.init or args.doctor or args.list_runs)
        and not (args.target_repo or args.new_project)
    ):
        parser.error("product repository required: use --target-repo PATH or --new-project NAME")
    if args.pr and not args.commit:
        parser.error("--pr requires --commit: a PR must not be opened without a commit")
    return args


def compose_task(args: argparse.Namespace) -> str:
    parts = ["# User Request", "", args.task.strip()]
    if getattr(args, "approach", None):
        parts.extend(
            [
                "",
                "# Approach Directive",
                "",
                args.approach.strip(),
                "",
                "You are one of several parallel candidate implementations of the same task. Follow this directive so your solution is distinct.",
            ]
        )
    if args.overnight:
        parts.extend(
            [
                "",
                "# Overnight Mode",
                "",
                "Run autonomously. Prefer explicit assumptions, tests, fixer loops, review feedback handling, and a clear morning report over stopping for clarification.",
            ]
        )
    for label, path_value in [("Hackathon Brief", args.brief), ("Design Notes", args.design)]:
        if not path_value:
            continue
        path = Path(path_value).expanduser().resolve()
        parts.extend(format_task_attachment(label, path))
    return "\n".join(parts).strip()


def format_task_attachment(label: str, path: Path) -> list[str]:
    if not path.exists():
        raise SystemExit(f"{label} file does not exist: {path}")

    suffix = path.suffix.lower()
    header = ["", f"# {label}: {path}", ""]
    if suffix in IMAGE_ATTACHMENT_SUFFIXES:
        return header + [
            f"Image attachment path: `{path}`",
            "",
            "FullAgent should pass this file to Codex visual input (`--image`) "
            "when Codex quality image inputs are enabled.",
        ]

    if suffix and suffix not in TEXT_ATTACHMENT_SUFFIXES:
        try:
            return header + [path.read_text(encoding="utf-8")]
        except UnicodeDecodeError:
            return header + [
                f"Binary attachment path: `{path}`",
                "",
                "The file is not UTF-8 text. Agents should inspect it with an "
                "appropriate tool when needed.",
            ]

    return header + [path.read_text(encoding="utf-8")]


def init_project(repo: Path, *, force: bool) -> int:
    source = repo / "fullagent.example.json"
    target = repo / "fullagent.json"
    if not source.exists():
        print("Missing fullagent.example.json", file=sys.stderr)
        return 1
    if target.exists() and not force:
        print("fullagent.json already exists. Use --force to overwrite.")
        return 0
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Created {target}")
    return 0


def doctor(repo: Path, config: dict[str, Any]) -> int:
    checks: list[tuple[str, bool, str]] = []

    git_ok = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=repo,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    head_ok = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=repo,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    checks.append(("git repository", git_ok, "run inside a git repository"))
    checks.append(("git HEAD", head_ok, "create an initial commit"))
    checks.append(("fullagent.json", (repo / "fullagent.json").exists(), "run python3 fullagent.py --init"))
    checks.append((".claude/settings.json", (repo / ".claude" / "settings.json").exists(), "Claude team settings missing"))

    for prompt in [
        "skill-detector.md",
        "codex-quality.md",
        "codex-visual-auditor.md",
        "codex-independent-reviewer.md",
        "claude-brainstormer.md",
        "claude-planner.md",
        "claude-architect.md",
        "codex-test-writer.md",
        "codex-implementer.md",
        "claude-answerer.md",
        "claude-judge.md",
        "claude-splitter.md",
        "codex-merge-fixer.md",
        "codex-integrator.md",
        "codex-fixer.md",
        "codex-review-fixer.md",
        "claude-reviewer.md",
    ]:
        path = repo / "prompts" / prompt
        checks.append((f"prompt {prompt}", path.exists(), f"missing {path}"))

    commands = config.get("commands", {})
    for stage in required_stages(argparse.Namespace(commit=False, pr=False)):
        command = commands.get(stage, "")
        checks.append((f"command {stage}", bool(command), f"set commands.{stage} in fullagent.json"))
    quality = codex_quality_config(config)
    if codex_quality_enabled(config) and quality.get("frontend_visual_checks", True):
        checks.append((
            "command visual_verifier",
            bool(commands.get("visual_verifier")),
            "frontend visual checks are enabled but commands.visual_verifier is empty",
        ))
    if codex_quality_enabled(config) and quality.get("independent_review", False):
        checks.append((
            "command codex_reviewer",
            bool(commands.get("codex_reviewer")),
            "independent review is enabled but commands.codex_reviewer is empty",
        ))

    try:
        validate_config(config, argparse.Namespace(commit=False, pr=False, dry_run=False))
        checks.append(("config settings", True, ""))
    except SystemExit as error:
        checks.append(("config settings", False, str(error)))

    for binary in configured_binaries(commands):
        checks.append((f"binary {binary}", shutil.which(binary) is not None, f"{binary} not found in PATH"))

    width = max(len(name) for name, _, _ in checks)
    failed = False
    for name, ok, hint in checks:
        marker = "ok" if ok else "FAIL"
        print(f"{marker:4} {name:<{width}}  {'' if ok else hint}")
        failed = failed or not ok
    return 1 if failed else 0


def list_runs(repo: Path) -> int:
    runs_dir = repo / "runs"
    if not runs_dir.exists():
        print("No runs yet.")
        return 0
    rows = []
    for state_file in sorted(runs_dir.glob("*/state.json"), reverse=True):
        state = json.loads(state_file.read_text(encoding="utf-8"))
        rows.append(
            (
                state.get("updated_at", ""),
                state.get("status", ""),
                state.get("current_stage", ""),
                state.get("title", state_file.parent.name),
                str(state_file.parent / "index.html"),
            )
        )
    if not rows:
        print("No runs yet.")
        return 0
    for updated, status, stage, title, dashboard in rows[:20]:
        print(f"{updated}  {status:16}  {stage:14}  {title}  {dashboard}")
    return 0


def validate_config(config: dict[str, Any], args: argparse.Namespace) -> None:
    if getattr(args, "dry_run", False):
        return
    missing = [
        stage
        for stage in required_stages(args)
        if not config.get("commands", {}).get(stage)
    ]
    if missing:
        raise SystemExit(
            "Missing required commands in fullagent.json: " + ", ".join(missing)
        )
    re.compile(config["approval_pattern"])
    re.compile(config["visual_approval_pattern"])
    re.compile(config["codex_review_clear_pattern"])
    re.compile(config["question_pattern"])
    # Attempt/round counters may legitimately be 0 (no retries allowed); only
    # timeouts must be strictly positive.
    nonnegative_int_fields = [
        "max_fix_attempts", "max_review_attempts", "max_question_rounds",
        "max_stage_retries",
    ]
    bad_fields = []
    for field in nonnegative_int_fields:
        value = config.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            bad_fields.append(f"{field}={value!r}")
    for field in ("default_timeout_seconds", "child_process_timeout_seconds"):
        value = config.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            bad_fields.append(f"{field}={value!r}")
    for stage, timeout in config.get("stage_timeouts", {}).items():
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            bad_fields.append(f"stage_timeouts.{stage}={timeout!r}")
    if bad_fields:
        raise SystemExit(
            "fullagent.json has invalid numeric settings: " + ", ".join(bad_fields)
        )
    quality = config.get("codex_quality", {})
    if not isinstance(quality, dict):
        raise SystemExit(f"codex_quality must be an object, got {type(quality).__name__}")
    bad_quality = []
    for field in ("agent_skills", "optional_search_mcp"):
        value = quality.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            bad_quality.append(f"codex_quality.{field}={value!r} (must be a list of strings)")
    for field in (
        "enabled", "write_agents_md", "use_image_inputs",
        "frontend_visual_checks", "independent_review",
    ):
        value = quality.get(field, True)
        if not isinstance(value, bool):
            bad_quality.append(f"codex_quality.{field}={value!r} (must be true/false)")
    if bad_quality:
        raise SystemExit(
            "fullagent.json has invalid codex_quality settings: " + ", ".join(bad_quality)
        )
    validate_models(config.get("models", {}))


def validate_models(models: Any) -> None:
    if not isinstance(models, dict):
        raise SystemExit("models must be an object")
    effort_choices = {
        "claude": {"low", "medium", "high", "max"},
        "codex": {"minimal", "low", "medium", "high", "xhigh"},
    }
    problems = []
    for provider, choices in effort_choices.items():
        settings = models.get(provider)
        if not isinstance(settings, dict):
            problems.append(f"models.{provider} must be an object")
            continue
        name = settings.get("name")
        effort = settings.get("effort")
        if not isinstance(name, str) or not MODEL_NAME_PATTERN.fullmatch(name):
            problems.append(f"models.{provider}.name={name!r}")
        if effort not in choices:
            problems.append(f"models.{provider}.effort={effort!r}")
    if problems:
        raise SystemExit("fullagent.json has invalid model settings: " + ", ".join(problems))


def apply_model_overrides(config: dict[str, Any], args: argparse.Namespace) -> None:
    models = config.setdefault("models", {})
    for provider in ("claude", "codex"):
        settings = models.setdefault(provider, {})
        name = getattr(args, f"{provider}_model", None)
        effort = getattr(args, f"{provider}_effort", None)
        if name is not None:
            if not MODEL_NAME_PATTERN.fullmatch(name):
                raise SystemExit(f"Invalid --{provider}-model value: {name!r}")
            settings["name"] = name
        if effort is not None:
            settings["effort"] = effort


def required_stages(args: argparse.Namespace) -> list[str]:
    stages = [
        "planner",
        "architect",
        "answerer",
        "implementer",
        "tester",
        "fixer",
        "reviewer",
        "review_fixer",
    ]
    if getattr(args, "commit", False):
        stages.append("commit")
    if getattr(args, "pr", False):
        stages.append("pr")
    return stages


def configured_binaries(commands: dict[str, str]) -> list[str]:
    binaries = set()
    for command in commands.values():
        if not command:
            continue
        try:
            first = shlex.split(command)[0].lstrip("({")
        except ValueError:
            continue
        if first and "/" not in first and first not in {"if", "test", "printf", "cat", "touch"}:
            binaries.add(first)
        for token in shlex.split(command):
            if token in {"claude", "codex", "git", "gh", "npm", "python3"}:
                binaries.add(token)
    return sorted(binaries)


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    if path.exists():
        user_config = json.loads(path.read_text(encoding="utf-8"))
        deep_merge(config, user_config)
    return config


def resolve_target_repo(
    control_repo: Path,
    config: dict[str, Any],
    args: argparse.Namespace,
) -> Path:
    if args.new_project:
        project_name = re.sub(r"[^A-Za-z0-9._-]+", "-", args.new_project).strip(".-")
        if not project_name:
            raise SystemExit("--new-project needs a usable project name")
        projects_root = (control_repo / config.get("projects_dir", "../projects")).resolve()
        target = projects_root / project_name
        initialize_target_repo(target)
    else:
        target = Path(args.target_repo).expanduser().resolve()
        if not target.exists():
            raise SystemExit(
                f"Target repository does not exist: {target}. "
                "Use --new-project NAME to create a product repository."
            )

    target_root = git_toplevel(target)
    control_root = git_toplevel(control_repo)
    if target_root == control_root:
        raise SystemExit(
            "The product repository cannot be the FullAgent repository. "
            "Use --target-repo for a separate repo or --new-project NAME."
        )
    return target_root


def initialize_target_repo(target: Path) -> None:
    if target.exists() and any(target.iterdir()):
        if not (target / ".git").exists():
            raise SystemExit(f"Project directory exists but is not a Git repository: {target}")
        return
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=target, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=FullAgent",
            "-c",
            "user.email=fullagent@local",
            "commit",
            "--allow-empty",
            "-m",
            "Initialize product repository",
        ],
        cwd=target,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def git_toplevel(path: Path) -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        raise SystemExit(f"Not a Git repository: {path}")
    return Path(result.stdout.strip()).resolve()


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> None:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value


def ensure_git_repo(repo: Path) -> None:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=repo,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        raise SystemExit("This command must be run inside a git repository.")


def ensure_head_exists(repo: Path) -> None:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=repo,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode != 0:
        raise SystemExit(
            "Git worktrees need an existing HEAD. Create an initial commit first."
        )


def summarize_title(task: str) -> str:
    words = re.findall(r"[A-Za-z0-9가-힣]+", task)
    return "-".join(words[:8]) or "task"


def is_placeholder_task(raw_task: str) -> bool:
    normalized = re.sub(r"\s+", " ", raw_task.strip())
    return any(
        re.fullmatch(pattern, normalized, flags=re.IGNORECASE)
        for pattern in PLACEHOLDER_TASK_PATTERNS
    )


def make_run_id(title: str) -> str:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    slug = re.sub(r"[^A-Za-z0-9가-힣-]+", "-", title).strip("-").lower()
    return f"{stamp}-{slug[:48] or 'task'}"


def write_task(ctx: RunContext, task: str) -> None:
    ctx.task_file.write_text(
        f"# Task\n\n{task.strip()}\n\n"
        f"Run ID: `{ctx.run_id}`\n"
        f"Created: `{dt.datetime.now().isoformat(timespec='seconds')}`\n",
        encoding="utf-8",
    )


def create_worktree(ctx: RunContext) -> None:
    ctx.worktree.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "worktree", "add", "-b", ctx.branch, str(ctx.worktree), "HEAD"], ctx.repo)
    snapshot_worktree(ctx, "02-worktree")
    add_message(
        ctx,
        "orchestrator",
        "FullAgent",
        "Worktree Created",
        f"Branch: `{ctx.branch}`\n\nWorktree: `{ctx.worktree}`",
    )


def verify_worktree_writable(ctx: RunContext) -> bool:
    probe = ctx.worktree / ".fullagent-write-probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError as exc:
        add_message(ctx, "worktree", "FullAgent", "Worktree Not Writable", str(exc))
        return False


DEFAULT_PRODUCT_IGNORES = [
    ".DS_Store", ".env", ".venv/", "__pycache__/", "*.py[cod]",
    ".pytest_cache/", "node_modules/", "dist/", "build/", "*.tsbuildinfo",
    "coverage/", ".coverage", "data/",
]


def ensure_product_gitignore(ctx: RunContext) -> None:
    path = ctx.worktree / ".gitignore"
    existing = (
        path.read_text(encoding="utf-8", errors="replace").splitlines()
        if path.exists() else []
    )
    missing = [pattern for pattern in DEFAULT_PRODUCT_IGNORES if pattern not in existing]
    if missing:
        with path.open("a", encoding="utf-8") as stream:
            if existing and existing[-1].strip():
                stream.write("\n")
            stream.write("\n".join(missing) + "\n")


def codex_quality_config(config: dict[str, Any]) -> dict[str, Any]:
    quality = config.get("codex_quality", {})
    return quality if isinstance(quality, dict) else {}


def codex_quality_enabled(config: dict[str, Any]) -> bool:
    return bool(codex_quality_config(config).get("enabled", True))


def write_codex_agents_md(ctx: RunContext, config: dict[str, Any]) -> None:
    quality = codex_quality_config(config)
    if not codex_quality_enabled(config) or not quality.get("write_agents_md", True):
        return

    path = ctx.worktree / "AGENTS.md"
    existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    block = render_codex_agents_block(ctx, config)
    managed = f"{FULLAGENT_AGENTS_START}\n{block}\n{FULLAGENT_AGENTS_END}"

    if FULLAGENT_AGENTS_START in existing and FULLAGENT_AGENTS_END in existing:
        pattern = re.compile(
            re.escape(FULLAGENT_AGENTS_START)
            + r".*?"
            + re.escape(FULLAGENT_AGENTS_END),
            flags=re.DOTALL,
        )
        updated = pattern.sub(managed, existing)
    elif existing.strip():
        updated = existing.rstrip() + "\n\n" + managed + "\n"
    else:
        updated = managed + "\n"

    path.write_text(updated, encoding="utf-8")
    update_state(ctx, "running", "codex_context", {"codex_agents_file": str(path)})
    add_message(
        ctx,
        "codex_context",
        "FullAgent Codex Context",
        "AGENTS.md Updated",
        f"Injected Codex quality context into `{path}`.",
    )


def strip_codex_agents_md(worktree: Path) -> None:
    path = worktree / "AGENTS.md"
    if not path.exists():
        return
    existing = path.read_text(encoding="utf-8", errors="replace")
    if FULLAGENT_AGENTS_START not in existing or FULLAGENT_AGENTS_END not in existing:
        return
    pattern = re.compile(
        re.escape(FULLAGENT_AGENTS_START)
        + r".*?"
        + re.escape(FULLAGENT_AGENTS_END),
        flags=re.DOTALL,
    )
    updated = pattern.sub("", existing).strip()
    if updated:
        path.write_text(updated + "\n", encoding="utf-8")
    else:
        path.unlink()


def render_codex_agents_block(ctx: RunContext, config: dict[str, Any]) -> str:
    quality = codex_quality_config(config)
    skills = quality.get("agent_skills") or []
    search_tools = quality.get("optional_search_mcp") or []
    image_paths = task_image_paths(ctx)

    lines = [
        "# FullAgent Codex Collaboration",
        "",
        "This managed block gives Codex the same pinned context every time it",
        "works in this product worktree. Preserve user-authored AGENTS.md content",
        "outside this block.",
        "",
        "## Goal Contract",
        "",
        f"- Run ID: `{ctx.run_id}`",
        f"- Task: `{ctx.task_file}`",
        f"- Plan: `{ctx.plan_file}`",
        f"- Architecture: `{ctx.architecture_file}`",
        f"- Test plan: `{ctx.test_plan_file}`",
        f"- Agent conversation: `{ctx.run_dir / 'conversation.md'}`",
        "",
        "Treat those files as the persistent goal context. Do not drift from the",
        "task, plan, or architecture as the run gets longer.",
        "",
        "## Planning Protocol",
        "",
        "- Before editing, inspect the repository and map the change to the",
        "  architecture's module boundaries.",
        "- Keep a concise implementation checklist in mind or in command output",
        "  when useful, then execute it.",
        "- If the plan, architecture, or prior conversation leaves a blocking",
        "  decision unresolved, print `QUESTION: <specific question>` and stop.",
        "",
        "## Codex Skill Policy",
        "",
    ]
    if skills:
        lines.append(
            "- Use these Codex/Agent Skills when they are installed or available: "
            + ", ".join(f"`{skill}`" for skill in skills)
            + "."
        )
    lines.extend(
        [
            "- If a named skill is unavailable, enforce its intent directly: polished",
            "  frontend implementation, production copy, restrained layout, and no",
            "  generic scaffold UI.",
        ]
    )
    if search_tools:
        lines.append(
            "- Prefer enhanced code-search MCPs when available ("
            + ", ".join(f"`{tool}`" for tool in search_tools)
            + "); otherwise use `rg`/`rg --files` first."
        )
    lines.extend(
        [
            "",
            "## Quality Gates",
            "",
            "- Follow the architecture file as a binding module map; keep entrypoints",
            "  thin and split UI, routing, domain logic, persistence, configuration,",
            "  contracts, and tests into cohesive files when those concerns exist.",
            "- For frontend work, build the actual usable screen first. Avoid landing",
            "  pages unless the task asks for one.",
            "- Verify behavior with the configured tests. For changed UI, use",
            "  Playwright/browser checks when available and fix visible layout,",
            "  console, loading, empty, and error-state problems before review.",
        ]
    )
    if image_paths:
        lines.extend(
            [
                "",
                "## Visual Inputs",
                "",
                "FullAgent detected design image attachments and passes them to Codex",
                "with `--image` when the configured command includes",
                "`{codex_image_args}`:",
            ]
        )
        lines.extend(f"- `{path}`" for path in image_paths)
    return "\n".join(lines)


def require_nonempty_artifact(path: Path, stage: str) -> None:
    if not path.exists() or not path.read_text(encoding="utf-8", errors="replace").strip():
        raise RuntimeError(f"{stage} completed without producing {path.name}")


def changed_files(ctx: RunContext, base: str = "HEAD") -> list[str]:
    changed = subprocess.run(
        ["git", "diff", "--name-only", base],
        cwd=ctx.worktree,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=ctx.worktree,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return sorted({
        line.strip()
        for output in (changed.stdout, untracked.stdout)
        for line in output.splitlines()
        if line.strip()
    })


def task_image_paths(ctx: RunContext) -> list[Path]:
    if not ctx.task_file.exists():
        return []
    text = ctx.task_file.read_text(encoding="utf-8", errors="replace")
    candidates = re.findall(r"`([^`]+)`", text)
    candidates.extend(
        match.strip(".,);]")
        for match in re.findall(r"(?<!`)((?:~|/)[^\s`]+)", text)
    )

    paths = []
    seen = set()
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.suffix.lower() not in IMAGE_ATTACHMENT_SUFFIXES:
            continue
        resolved = path.resolve()
        if resolved in seen or not resolved.exists():
            continue
        seen.add(resolved)
        paths.append(resolved)
    return paths


def codex_image_args(ctx: RunContext) -> str:
    args = []
    for image_path in task_image_paths(ctx):
        args.extend(["--image", str(image_path)])
    return " ".join(shlex.quote(arg) for arg in args)


def git_head(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout.strip()


def verify_meaningful_implementation(ctx: RunContext, base: str = "HEAD") -> bool:
    subprocess.run(
        ["git", "add", "-A", "-N"],
        cwd=ctx.worktree,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    files = changed_files(ctx, base)
    ignored = {
        "architecture.md", "plan.md", "task.md", "report.md", "review.md",
        "conversation.md", "questions.md", "answers.md",
    }
    source_suffixes = {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt",
        ".swift", ".rb", ".php", ".cs", ".c", ".cc", ".cpp", ".h", ".html",
        ".css", ".scss", ".vue", ".svelte",
    }
    product_sources = [
        name for name in files
        if Path(name).name not in ignored
        and Path(name).suffix.lower() in source_suffixes
        and "test" not in Path(name).name.lower()
        and "tests" not in Path(name).parts
    ]
    if product_sources:
        update_state(ctx, "running", "implementer", {"implementation_files": product_sources})
        warn_if_implementation_ignores_architecture(ctx, product_sources)
        return True
    add_message(
        ctx, "implementer", "FullAgent", "Implementation Missing",
        "No meaningful product source changes were found.\n\n"
        + ("\n".join(f"- {name}" for name in files) or "(empty diff)"),
    )
    return False


ARCHITECTURE_PATH_TOKEN = re.compile(r"[\w.\-/]*/[\w.\-/]+\.\w+|`([\w.\-/]+\.\w+)`")


def warn_if_implementation_ignores_architecture(
    ctx: RunContext, product_sources: list[str]
) -> None:
    """Flag (non-fatally) when none of the changed files match a path named
    in architecture.md, so review can catch an implementer that ignored the
    planned module layout instead of finding out only after merge/shard time."""
    if not ctx.architecture_file.exists():
        return
    architecture_text = ctx.architecture_file.read_text(
        encoding="utf-8", errors="replace"
    )
    tokens = {
        match.group(1) or match.group(0)
        for match in ARCHITECTURE_PATH_TOKEN.finditer(architecture_text)
    }
    tokens = {token.strip("`") for token in tokens if token}
    if not tokens:
        return
    changed = {name.lower() for name in product_sources}
    overlaps = any(
        token.lower() in changed_name or changed_name in token.lower()
        for token in tokens
        for changed_name in changed
    )
    if not overlaps:
        add_message(
            ctx, "implementer", "FullAgent", "Architecture Drift",
            "None of the changed files match a path named in architecture.md. "
            "The implementer may have ignored the planned module layout.\n\n"
            "Changed files:\n" + "\n".join(f"- {name}" for name in product_sources),
        )


CONFLICT_MARKER_PATTERN = re.compile(r"^(<<<<<<<|=======|>>>>>>>)", re.MULTILINE)


def find_conflict_marker_file(worktree: Path) -> Path | None:
    """Return the first tracked file still containing a raw merge-conflict marker."""
    for path in worktree.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if CONFLICT_MARKER_PATTERN.search(text):
            return path
    return None


def verify_integration_complete(ctx: RunContext) -> bool:
    conflict_file = find_conflict_marker_file(ctx.worktree)
    if conflict_file is not None:
        add_message(
            ctx, "integrator", "FullAgent", "Integration Incomplete",
            f"Unresolved integration seam: `{conflict_file.relative_to(ctx.worktree)}`",
        )
        return False
    for path in ctx.worktree.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "TODO(integration)" in text:
            add_message(
                ctx, "integrator", "FullAgent", "Integration Incomplete",
                f"Unresolved integration seam: `{path.relative_to(ctx.worktree)}`",
            )
            return False
    return True


def extract_questions(text: str, config: dict[str, Any]) -> list[str]:
    pattern = config.get("question_pattern", DEFAULT_CONFIG["question_pattern"])
    return [question.strip() for question in re.findall(pattern, text)]


def run_stage_with_answers(
    name: str,
    ctx: RunContext,
    config: dict[str, Any],
    *,
    required: bool,
    check: bool = True,
    extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a stage and broker blocking questions through Claude Answerer."""
    max_rounds = int(config.get("max_question_rounds", 4))
    result = run_stage(
        name, ctx, config, required=required, check=check, extra=extra
    )
    questions_file = ctx.run_dir / "questions.md"
    answers_file = ctx.run_dir / "answers.md"
    conversation_file = ctx.run_dir / "conversation.md"
    for round_number in range(1, max_rounds + 1):
        questions = extract_questions(result.stdout + "\n" + result.stderr, config)
        if not questions:
            return result
        if not config["commands"].get("answerer"):
            raise RuntimeError(
                f"{role_name(config, name)} asked a blocking question, "
                "but commands.answerer is not configured"
            )
        questions_file.write_text(
            "\n".join(
                [f"# Questions from {role_name(config, name)} (round {round_number})", ""]
                + [f"- {question}" for question in questions]
                + [""]
            ),
            encoding="utf-8",
        )
        append_conversation(
            conversation_file,
            role_name(config, name),
            round_number,
            "Questions",
            "\n".join(f"- {question}" for question in questions),
        )
        add_message(
            ctx,
            name,
            role_name(config, name),
            f"Questions Raised: Round {round_number}",
            "\n".join(f"- {question}" for question in questions),
        )
        update_state(
            ctx,
            "running",
            "answerer",
            {"question_round": round_number, "questioner": name},
        )
        run_stage("answerer", ctx, config, required=True)
        answers = (
            answers_file.read_text(encoding="utf-8", errors="replace")
            if answers_file.exists()
            else ""
        )
        append_conversation(
            conversation_file,
            role_name(config, "answerer"),
            round_number,
            "Answers",
            answers or "(no answer produced)",
        )
        capture_artifact_message(ctx, "answerer", config, answers_file)
        update_state(ctx, "running", name, {"question_round": round_number})
        result = run_stage(
            name, ctx, config, required=required, check=check, extra=extra
        )

    unresolved = extract_questions(result.stdout + "\n" + result.stderr, config)
    if unresolved:
        add_message(
            ctx,
            name,
            role_name(config, name),
            "Unresolved Questions",
            "\n".join(f"- {question}" for question in unresolved),
        )
        raise RuntimeError(
            f"{role_name(config, name)} still has unresolved questions after "
            f"{max_rounds} conversation rounds"
        )
    return result


def append_conversation(
    path: Path,
    speaker: str,
    round_number: int,
    kind: str,
    body: str,
) -> None:
    if not path.exists():
        path.write_text("# Agent Conversation\n\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"## Round {round_number}: {speaker} — {kind}\n\n"
            f"{body.strip()}\n\n"
        )


def run_tests_with_fixes(ctx: RunContext, config: dict[str, Any]) -> bool:
    max_attempts = int(config.get("max_fix_attempts", 3))
    for attempt in range(max_attempts + 1):
        update_state(ctx, "running", "tester", {"test_attempt": attempt + 1})
        tester = run_stage("tester", ctx, config, required=True, check=False)
        if tester.returncode == 0:
            add_message(
                ctx,
                "tester",
                role_name(config, "tester"),
                "Tests Passed",
                tester.stdout or "Test command completed successfully.",
            )
            return True
        if tester.returncode == 2 and "FULLAGENT_TESTS_MISSING" in tester.stderr:
            update_state(ctx, "running", "tester", {"test_failure_kind": "missing"})
            add_message(
                ctx, "tester", role_name(config, "tester"), "Tests Missing",
                tester.stderr,
            )
            return False
        if attempt == max_attempts:
            add_message(
                ctx,
                "tester",
                role_name(config, "tester"),
                "Tests Failed",
                tester.stderr or tester.stdout or "Test command failed.",
            )
            return False
        add_message(
            ctx,
            "tester",
            role_name(config, "tester"),
            f"Tests Failed: Attempt {attempt + 1}",
            tester.stderr or tester.stdout or "Test command failed.",
        )
        update_state(ctx, "running", "fixer", {"fix_attempt": attempt + 1})
        run_stage_with_answers(
            "fixer",
            ctx,
            config,
            required=True,
            extra={"attempt": str(attempt + 1)},
        )
        snapshot_worktree(ctx, f"05-fix-{attempt + 1}")
    return False


FRONTEND_SUFFIXES = {
    ".html", ".css", ".scss", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte",
}


def touches_frontend(ctx: RunContext, base: str = "HEAD") -> bool:
    return any(Path(name).suffix.lower() in FRONTEND_SUFFIXES for name in changed_files(ctx, base))


def run_quality_gates_with_fixes(ctx: RunContext, config: dict[str, Any]) -> bool:
    """Run deterministic lint/type/build gates and let Codex repair failures."""
    if not config["commands"].get("quality_gate"):
        config = {
            **config,
            "commands": {
                **config["commands"],
                "quality_gate": "python3 {control_repo}/scripts/run_quality_gates.py {worktree}",
            },
        }
    max_attempts = int(config.get("max_fix_attempts", 3))
    for attempt in range(max_attempts + 1):
        update_state(ctx, "running", "quality_gate", {"quality_attempt": attempt + 1})
        result = run_stage("quality_gate", ctx, config, required=True, check=False)
        if result.returncode == 0:
            add_message(ctx, "quality_gate", role_name(config, "quality_gate"),
                        "Quality Gates Passed", result.stdout or "All discovered gates passed.")
            return True
        if attempt == max_attempts:
            add_message(ctx, "quality_gate", role_name(config, "quality_gate"),
                        "Quality Gates Failed", result.stderr or result.stdout)
            return False
        update_state(ctx, "running", "fixer", {"quality_fix_attempt": attempt + 1})
        run_stage_with_answers(
            "fixer", ctx, config, required=True,
            extra={"attempt": f"quality-{attempt + 1}"},
        )
        snapshot_worktree(ctx, f"05-quality-fix-{attempt + 1}")
    return False


def run_visual_verifier(ctx: RunContext, config: dict[str, Any], base: str = "HEAD") -> bool:
    """Require real browser evidence for frontend changes."""
    quality = codex_quality_config(config)
    required = bool(
        codex_quality_enabled(config)
        and quality.get("frontend_visual_checks", True)
        and touches_frontend(ctx, base)
    )
    update_state(ctx, "running", "visual_verifier", {"visual_gate_required": required})
    if not required:
        update_state(ctx, "running", "visual_verifier", {"visual_gate_passed": True})
        return True
    if not config["commands"].get("visual_verifier"):
        add_message(
            ctx, "visual_verifier", role_name(config, "visual_verifier"),
            "Visual Gate Blocked",
            "Frontend changed but commands.visual_verifier is not configured.",
        )
        update_state(ctx, "running", "visual_verifier", {"visual_gate_passed": False})
        return False
    (ctx.run_dir / "visual_screenshots").mkdir(parents=True, exist_ok=True)
    update_state(ctx, "running", "visual_verifier")
    fingerprint = revision_fingerprint(ctx, base)
    result = run_stage(
        "visual_verifier", ctx, config, required=True, check=False,
        extra={"revision_fingerprint": fingerprint},
    )
    visual_report_file = ctx.run_dir / "visual_report.md"
    capture_artifact_message(ctx, "visual_verifier", config, visual_report_file)
    report = (
        visual_report_file.read_text(encoding="utf-8", errors="replace")
        if visual_report_file.exists() else ""
    )
    worktree_unchanged = revision_fingerprint(ctx, base) == fingerprint
    passed = bool(
        result.returncode == 0
        and worktree_unchanged
        and re.search(config["visual_approval_pattern"], report)
        and validate_visual_evidence(
            report, ctx.run_dir / "visual_screenshots", fingerprint
        )
    )
    if not worktree_unchanged:
        add_message(
            ctx, "visual_verifier", role_name(config, "visual_verifier"),
            "Visual Evidence Invalidated",
            "The worktree changed while browser evidence was being captured; "
            "a new acceptance revision is required.",
        )
    update_state(ctx, "running", "visual_verifier", {"visual_gate_passed": passed})
    return passed


def revision_fingerprint(ctx: RunContext, base: str = "HEAD") -> str:
    """Fingerprint the exact reviewed diff, including intent-to-add files."""
    result = subprocess.run(
        ["git", "diff", "--binary", base], cwd=ctx.worktree, text=False,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    return hashlib.sha256(result.stdout).hexdigest()


def validate_visual_evidence(
    report: str, screenshots_dir: Path, expected_fingerprint: str
) -> bool:
    required_headings = (
        "## Revision",
        "## Runtime",
        "## Desktop Evidence",
        "## Mobile Evidence",
        "## State Coverage",
        "## Accessibility And Motion",
        "## Console And Network",
    )
    if not all(heading in report for heading in required_headings):
        return False
    fingerprint_match = re.search(
        r"(?im)^\s*-\s*Fingerprint:\s*`?([0-9a-f]{64})`?\s*$", report
    )
    if not fingerprint_match or fingerprint_match.group(1) != expected_fingerprint:
        return False
    root = screenshots_dir.resolve()
    screenshots = []
    for raw in re.findall(r"(?im)^\s*-\s*Screenshot:\s*(.+?)\s*$", report):
        candidate = Path(raw.strip().strip("`")).expanduser()
        try:
            resolved = candidate.resolve()
            inside_root = resolved.is_relative_to(root)
        except (OSError, RuntimeError):
            inside_root = False
            resolved = candidate
        if inside_root and is_plausible_screenshot(resolved):
            screenshots.append(resolved)
    return len(set(screenshots)) >= 2


def is_plausible_screenshot(path: Path) -> bool:
    if not path.is_file() or path.suffix.lower() not in IMAGE_ATTACHMENT_SUFFIXES:
        return False
    try:
        if path.stat().st_size < 512:
            return False
        with path.open("rb") as stream:
            header = stream.read(12)
    except OSError:
        return False
    return bool(
        header.startswith(b"\x89PNG\r\n\x1a\n")
        or header.startswith(b"\xff\xd8\xff")
        or header.startswith((b"GIF87a", b"GIF89a"))
        or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )


def run_codex_reviewer(ctx: RunContext, config: dict[str, Any]) -> bool:
    """Run an independent read-only review before Claude's final decision."""
    required = bool(codex_quality_config(config).get("independent_review", False))
    update_state(ctx, "running", "codex_reviewer", {"codex_review_required": required})
    if not required:
        update_state(ctx, "running", "codex_reviewer", {"codex_review_clear": True})
        return True
    if not config["commands"].get("codex_reviewer"):
        add_message(
            ctx, "codex_reviewer", role_name(config, "codex_reviewer"),
            "Independent Review Blocked",
            "codex_quality.independent_review is enabled but commands.codex_reviewer is missing.",
        )
        update_state(ctx, "running", "codex_reviewer", {"codex_review_clear": False})
        return False
    result = run_stage("codex_reviewer", ctx, config, required=True, check=False)
    path = ctx.run_dir / "codex-review.md"
    capture_artifact_message(ctx, "codex_reviewer", config, path)
    review = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    clear = bool(
        result.returncode == 0
        and re.search(config["codex_review_clear_pattern"], review)
    )
    update_state(ctx, "running", "codex_reviewer", {"codex_review_clear": clear})
    return clear


def run_reviewer(ctx: RunContext, config: dict[str, Any]) -> bool:
    result = run_stage("reviewer", ctx, config, required=True, check=False)
    if result.returncode != 0:
        add_message(
            ctx, "reviewer", role_name(config, "reviewer"),
            "Reviewer Infrastructure Failure",
            result.stderr or result.stdout or "Reviewer command failed.",
        )
        raise RuntimeError(
            f"reviewer command failed with exit code {result.returncode}"
        )
    review_text = (
        ctx.review_file.read_text(encoding="utf-8", errors="replace")
        if ctx.review_file.exists() else ""
    )
    full_text = review_text + "\n" + result.stdout + "\n" + result.stderr
    # Only the reviewer's own review.md can grant approval. stdout/stderr may
    # echo the prompt instructions or quote a rejected example that itself
    # contains a standalone approval token, so they must never approve a run.
    approved = (
        result.returncode == 0
        and re.search(config["approval_pattern"], review_text) is not None
        and (
            not read_state_value(ctx, "visual_gate_required", False)
            or read_state_value(ctx, "visual_gate_passed", False)
        )
        and (
            not read_state_value(ctx, "codex_review_required", False)
            or read_state_value(ctx, "codex_review_clear", False)
        )
    )
    add_message(
        ctx,
        "reviewer",
        role_name(config, "reviewer"),
        "Review Approved" if approved else "Review Needs Work",
        full_text.strip() or "Reviewer produced no output.",
    )
    return approved


def run_review_loop(ctx: RunContext, config: dict[str, Any], diff_base: str = "HEAD") -> bool:
    """Run a closed verification loop.

    Every candidate revision gets fresh deterministic, visual, and independent
    review evidence.  In particular, a failed visual audit must not remain
    sticky after the review fixer changes the frontend.
    """
    max_attempts = int(config.get("max_review_attempts", 2))
    for attempt in range(max_attempts + 1):
        update_state(ctx, "running", "diff", {"review_attempt": attempt + 1})
        write_diff(ctx, base=diff_base)

        run_visual_verifier(ctx, config, base=diff_base)
        run_codex_reviewer(ctx, config)

        update_state(ctx, "running", "reviewer", {"review_attempt": attempt + 1})
        approved = run_reviewer(ctx, config)
        if approved:
            snapshot_worktree(ctx, "06-review-approved")
            return True

        if attempt == max_attempts:
            snapshot_worktree(ctx, "06-review-rejected")
            return False

        update_state(ctx, "running", "review_fixer", {"review_fix_attempt": attempt + 1})
        run_stage_with_answers(
            "review_fixer",
            ctx,
            config,
            required=True,
            extra={"attempt": str(attempt + 1)},
        )
        snapshot_worktree(ctx, f"06-review-fix-{attempt + 1}")

        tests_ok = run_tests_with_fixes(ctx, config)
        if not tests_ok:
            add_message(
                ctx,
                "review_fixer",
                role_name(config, "review_fixer"),
                "Review Fix Failed Tests",
                "Review feedback was applied, but the test/fixer loop could not reach green.",
            )
            return False
        if not run_quality_gates_with_fixes(ctx, config):
            add_message(
                ctx,
                "quality_gate",
                role_name(config, "quality_gate"),
                "Review Fix Failed Quality Gates",
                "Review feedback was applied, but lint/type/build gates did not reach green.",
            )
            return False
    return False


def write_diff(ctx: RunContext, base: str = "HEAD") -> None:
    subprocess.run(
        ["git", "reset"], cwd=ctx.worktree,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )
    run(["git", "add", "-A", "-N"], ctx.worktree)
    result = run(["git", "diff", "--binary", base], ctx.worktree, capture=True)
    ctx.diff_file.write_text(result.stdout, encoding="utf-8")
    add_message(
        ctx,
        "orchestrator",
        "FullAgent",
        "Diff Generated",
        f"Diff bytes: `{len(result.stdout.encode('utf-8'))}`\n\n`{ctx.diff_file}`",
    )


def finish(
    ctx: RunContext,
    status: str,
    config: dict[str, Any],
    args: argparse.Namespace,
) -> int:
    blockers = completion_blockers(ctx, status)
    report = [
        f"# FullAgent Report: {ctx.title}",
        "",
        f"- Status: `{status}`",
        f"- Run ID: `{ctx.run_id}`",
        f"- Control repository: `{ctx.control_repo}`",
        f"- Product repository: `{ctx.repo}`",
        f"- Branch: `{ctx.branch}`",
        f"- Claude model: `{config['models']['claude']['name']}` ({config['models']['claude']['effort']})",
        f"- Codex model: `{config['models']['codex']['name']}` ({config['models']['codex']['effort']})",
        f"- Worktree: `{ctx.worktree}`",
        f"- Task: `{ctx.task_file}`",
        f"- Brainstorm: `{ctx.brainstorm_file}`",
        f"- Plan: `{ctx.plan_file}`",
        f"- Architecture: `{ctx.architecture_file}`",
        f"- Agent conversation: `{ctx.run_dir / 'conversation.md'}`",
        f"- Codex context: `{ctx.worktree / 'AGENTS.md'}`",
        f"- Test plan: `{ctx.test_plan_file}`",
        f"- Diff: `{ctx.diff_file}`",
        f"- Review: `{ctx.review_file}`",
        f"- Independent Codex review: `{ctx.run_dir / 'codex-review.md'}`",
        f"- Visual evidence: `{ctx.run_dir / 'visual_report.md'}`",
        f"- Snapshots: `{ctx.snapshots_dir}`",
        f"- Dashboard: `{ctx.dashboard_file}`",
        f"- Review attempts: `{read_state_value(ctx, 'review_attempt', 0)}`",
        f"- Test fix attempts: `{read_state_value(ctx, 'fix_attempt', 0)}`",
        f"- Quality gate attempts: `{read_state_value(ctx, 'quality_attempt', 0)}`",
        f"- Visual gate required: `{read_state_value(ctx, 'visual_gate_required', False)}`",
        f"- Visual gate passed: `{read_state_value(ctx, 'visual_gate_passed', False)}`",
        f"- Independent review clear: `{read_state_value(ctx, 'codex_review_clear', False)}`",
        f"- Review fix attempts: `{read_state_value(ctx, 'review_fix_attempt', 0)}`",
        f"- Commit requested: `{args.commit}`",
        f"- PR requested: `{args.pr}`",
        "",
        "## Completion Result",
        "",
        *( ["- All required gates passed."] if not blockers else [f"- {item}" for item in blockers] ),
        "",
        "## Morning Checklist",
        "",
        "- Open the dashboard and read the final review.",
        "- Inspect `diff.patch` for product fit and scope creep.",
        "- Run the main demo path manually.",
        "- Commit or open a PR if the run was not launched with those options.",
        "",
    ]
    ctx.report_file.write_text("\n".join(report), encoding="utf-8")
    update_state(ctx, status, "done")
    write_dashboard(ctx)
    write_runs_index(ctx.control_repo)
    print(ctx.report_file)
    return 0 if status == "approved" else 1


def completion_blockers(ctx: RunContext, status: str) -> list[str]:
    """Return actionable final blockers instead of only an opaque status."""
    if status == "approved":
        return []
    blockers: list[str] = []
    failure = read_state_value(ctx, "failure_summary", "")
    if failure:
        blockers.append(f"Pipeline error: `{failure}`")
    if status in {"tests_failed", "tests_missing"}:
        blockers.append(f"Test gate did not pass (`{status}`).")
    if status == "quality_failed":
        blockers.append("Lint, typecheck, build, or static quality gate did not pass.")
    if status == "implementation_missing":
        blockers.append("Implementer produced no meaningful product source change.")
    if status == "review_rejected":
        if read_state_value(ctx, "visual_gate_required", False) and not read_state_value(
            ctx, "visual_gate_passed", False
        ):
            blockers.append("Visual browser verification did not pass with valid desktop/mobile evidence.")
        if read_state_value(ctx, "codex_review_required", False) and not read_state_value(
            ctx, "codex_review_clear", False
        ):
            blockers.append("Independent Codex review still has blocking findings.")
        blockers.append("Final Claude review did not approve the latest verified revision.")
    if not blockers:
        blockers.append(f"Pipeline ended with status `{status}`.")
    return blockers


def finish_needs_input(
    ctx: RunContext,
    config: dict[str, Any],
    args: argparse.Namespace,
) -> int:
    add_message(
        ctx,
        "orchestrator",
        "FullAgent",
        "Needs Input",
        "The task looks like a placeholder or meta-request rather than a feature "
        "spec, so FullAgent stopped before creating a worktree or running any agents.",
    )
    report = [
        f"# FullAgent Report: {ctx.title}",
        "",
        "- Status: `needs_input`",
        f"- Run ID: `{ctx.run_id}`",
        f"- Task: `{ctx.task_file}`",
        f"- Dashboard: `{ctx.dashboard_file}`",
        "",
        "## Why this stopped",
        "",
        "The task text matched a known placeholder/meta phrase (e.g. \"describe "
        "what I want to build\") instead of a real product request, so FullAgent "
        "did not create a worktree or run Skill Detector, Brainstormer, Planner, "
        "or Codex, to avoid inventing scope.",
        "",
        "## Next steps",
        "",
        "1. Copy `templates/brief.md` to `brief.md` and fill in Product Goal, "
        "Target User, Must-Have Flow, and Acceptance Criteria.",
        "2. Re-run:",
        "",
        "   ```bash",
        "   python3 fullagent.py \"<your real task>\" --brief ./brief.md",
        "   ```",
        "",
        "   Add `--design ./design.md` if you also have design notes, or "
        "`--overnight` to run unattended even on a vague task.",
        "",
    ]
    ctx.report_file.write_text("\n".join(report), encoding="utf-8")
    update_state(ctx, "needs_input", "task")
    write_dashboard(ctx)
    write_runs_index(ctx.control_repo)
    print(ctx.report_file)
    return 0


ARENA_STATUS_RANK = {
    "approved": 0,
    "review_rejected": 1,
    "tests_failed": 2,
    "failed": 3,
    "interrupted": 4,
    "infra_interrupted": 4,
}


def build_run_context(
    control_repo: Path,
    repo: Path,
    config: dict[str, Any],
    run_id: str,
    title: str,
) -> RunContext:
    run_dir = control_repo / "runs" / run_id
    worktree_root = (control_repo / config["worktree_dir"]).resolve() / repo.name
    return RunContext(
        control_repo=control_repo,
        repo=repo,
        run_id=run_id,
        run_dir=run_dir,
        worktree=worktree_root / run_id,
        task_file=run_dir / "task.md",
        brainstorm_file=run_dir / "brainstorm.md",
        plan_file=run_dir / "plan.md",
        architecture_file=run_dir / "architecture.md",
        test_plan_file=run_dir / "test-plan.md",
        diff_file=run_dir / "diff.patch",
        review_file=run_dir / "review.md",
        report_file=run_dir / "report.md",
        state_file=run_dir / "state.json",
        dashboard_file=run_dir / "index.html",
        messages_dir=run_dir / "messages",
        snapshots_dir=run_dir / "snapshots",
        title=title,
        branch=f"codex/{run_id}",
    )


def append_model_overrides(command: list[str], args: argparse.Namespace) -> None:
    for provider in ("claude", "codex"):
        for field in ("model", "effort"):
            value = getattr(args, f"{provider}_{field}", None)
            if value:
                command.extend([f"--{provider}-{field}", value])


def run_arena(
    control_repo: Path,
    repo: Path,
    config: dict[str, Any],
    args: argparse.Namespace,
    task: str,
    title: str,
) -> int:
    """Run N candidate implementations in parallel worktrees, then judge the best diff."""
    count = args.candidates
    arena_id = make_run_id(f"arena-{title}")
    ctx = build_run_context(control_repo, repo, config, arena_id, f"아레나: {title}")
    ctx.run_dir.mkdir(parents=True, exist_ok=False)
    ctx.messages_dir.mkdir(parents=True, exist_ok=True)
    ctx.snapshots_dir.mkdir(parents=True, exist_ok=True)
    write_task(ctx, task)

    hints = config.get("approach_hints") or DEFAULT_CONFIG["approach_hints"]
    children: list[tuple[str, subprocess.Popen[bytes], Any]] = []
    child_ids = [f"{arena_id}-c{index + 1}" for index in range(count)]
    update_state(
        ctx, "running", "arena",
        {"arena_children": child_ids, "models": config["models"]},
    )
    add_message(
        ctx,
        "arena",
        "FullAgent Arena",
        f"Arena Started: {count} candidates",
        "\n".join(
            f"- `{cid}`: {hints[index % len(hints)]}"
            for index, cid in enumerate(child_ids)
        ),
    )

    for index, cid in enumerate(child_ids):
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            args.task,
            "--target-repo",
            str(repo),
            "--run-id",
            cid,
            "--title",
            f"{title}-후보{index + 1}",
            "--approach",
            hints[index % len(hints)],
        ]
        append_model_overrides(command, args)
        if args.overnight:
            command.append("--overnight")
        if args.brief:
            command.extend(["--brief", args.brief])
        if args.design:
            command.extend(["--design", args.design])
        log = open(ctx.run_dir / f"candidate-{index + 1}.log", "wb")
        children.append(
            (cid, subprocess.Popen(
                command, cwd=control_repo, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
            ), log)
        )
        # Stagger launches so concurrent `git worktree add` calls don't race.
        time.sleep(2)

    candidates = []
    for index, (cid, proc, log) in enumerate(children, start=1):
        finished = wait_child_orchestrator(proc, config)
        log.close()
        child_state: dict[str, Any] = {}
        state_file = control_repo / "runs" / cid / "state.json"
        if state_file.exists():
            child_state = json.loads(state_file.read_text(encoding="utf-8"))
        diff_file = control_repo / "runs" / cid / "diff.patch"
        diff_text = diff_file.read_text(encoding="utf-8", errors="replace") if diff_file.exists() else ""
        candidates.append(
            {
                "run_id": cid,
                "index": index,
                "status": child_state.get("status", "failed") if finished else "timed_out",
                "fix_attempts": child_state.get("fix_attempt", 0),
                "review_attempts": child_state.get("review_attempt", 0),
                "question_rounds": child_state.get("question_round", 0),
                "worktree": child_state.get("worktree", ""),
                "diff": diff_text,
            }
        )
        if not finished:
            add_message(
                ctx, "arena", "FullAgent Arena", f"Candidate Timed Out: {cid}",
                f"Killed after exceeding child_process_timeout_seconds "
                f"({config.get('child_process_timeout_seconds')}s).",
            )
        add_message(
            ctx,
            "arena",
            "FullAgent Arena",
            f"Candidate Finished: {cid}",
            f"Status: `{candidates[-1]['status']}` · diff {len(diff_text)} bytes",
        )

    candidates_file = ctx.run_dir / "candidates.md"
    sections = [f"# Candidates for: {title}", "", f"Task:\n\n{task}", ""]
    for candidate in candidates:
        sections.extend(
            [
                f"## Candidate {candidate['run_id']}",
                "",
                f"- status: {candidate['status']}",
                f"- fix attempts: {candidate['fix_attempts']}"
                f" · review attempts: {candidate['review_attempts']}"
                f" · question rounds: {candidate['question_rounds']}",
                f"- diff bytes: {len(candidate['diff'])}",
                "",
                "```diff",
                candidate["diff"][:15000] or "(empty diff)",
                "```",
                "",
            ]
        )
    candidates_file.write_text("\n".join(sections), encoding="utf-8")

    judge_file_text = ""
    judge_text = ""
    if config["commands"].get("judge"):
        update_state(ctx, "running", "judge")
        result = run_stage("judge", ctx, config, required=False, check=False)
        judge_file = ctx.run_dir / "judge.md"
        if judge_file.exists():
            judge_file_text = judge_file.read_text(encoding="utf-8", errors="replace")
        judge_text = judge_file_text + "\n" + result.stdout

    winner = None
    # Only judge.md itself can name a winner: raw stdout may echo the prompt
    # template or quote a losing candidate's own "WINNER: x" text.
    match = re.search(r"WINNER:\s*(\S+)", judge_file_text)
    if match:
        winner = next((c for c in candidates if c["run_id"] == match.group(1).strip("`")), None)
    if winner is None:
        winner = min(
            candidates,
            key=lambda c: (ARENA_STATUS_RANK.get(c["status"], 9), c["fix_attempts"], c["index"]),
        )
        reason = "judge output had no parseable WINNER; fell back to status ranking"
    else:
        reason = "selected by judge"
    add_message(
        ctx,
        "judge",
        role_name(config, "judge"),
        f"Winner: {winner['run_id']}",
        f"{reason}\n\n{judge_text.strip()[:4000]}",
    )

    if args.cleanup_losers:
        for candidate in candidates:
            if candidate["run_id"] == winner["run_id"] or not candidate["worktree"]:
                continue
            subprocess.run(
                ["git", "worktree", "remove", "--force", candidate["worktree"]],
                cwd=repo,
                check=False,
            )
            subprocess.run(
                ["git", "branch", "-D", f"codex/{candidate['run_id']}"],
                cwd=repo,
                check=False,
            )

    final_status = winner["status"]
    report = [
        f"# FullAgent Arena Report: {title}",
        "",
        f"- Winner: `{winner['run_id']}` ({reason})",
        f"- Winner status: `{final_status}`",
        f"- Winner worktree: `{winner['worktree']}`",
        f"- Winner branch: `codex/{winner['run_id']}`",
        "",
        "## Candidates",
        "",
    ]
    for candidate in candidates:
        marker = "🏆 " if candidate["run_id"] == winner["run_id"] else ""
        report.append(
            f"- {marker}`{candidate['run_id']}`: {candidate['status']}"
            f" · fix {candidate['fix_attempts']} · review {candidate['review_attempts']}"
            f" · diff {len(candidate['diff'])} bytes"
        )
    report.extend(
        [
            "",
            "## Next Steps",
            "",
            "- Inspect the winner worktree and merge its branch if you like it.",
            "- Candidate details live under `runs/<candidate-id>/`.",
            "",
        ]
    )
    ctx.report_file.write_text("\n".join(report), encoding="utf-8")
    update_state(ctx, final_status, "done", {"winner": winner["run_id"]})
    write_dashboard(ctx)
    write_runs_index(control_repo)
    print(ctx.report_file)
    return 0 if final_status == "approved" else 1


def parse_shards(text: str) -> list[dict[str, str]]:
    shards = []
    for block in re.split(r"(?m)^## Shard ", text)[1:]:
        header, _, body = block.partition("\n")
        _, _, shard_title = header.partition(":")
        shards.append({"title": shard_title.strip() or header.strip(), "body": body.strip()})
    return shards


def run_shards(
    control_repo: Path,
    repo: Path,
    config: dict[str, Any],
    args: argparse.Namespace,
    task: str,
    title: str,
) -> int:
    """Split the task into independent shards, implement in parallel worktrees, then merge."""
    if not config["commands"].get("splitter"):
        raise SystemExit("Shard mode needs commands.splitter in fullagent.json")
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True, stdout=subprocess.PIPE
    ).stdout.strip()
    shard_run_id = make_run_id(f"shards-{title}")
    ctx = build_run_context(control_repo, repo, config, shard_run_id, f"샤드: {title}")
    ctx.run_dir.mkdir(parents=True, exist_ok=False)
    ctx.messages_dir.mkdir(parents=True, exist_ok=True)
    ctx.snapshots_dir.mkdir(parents=True, exist_ok=True)
    write_task(
        ctx,
        f"{task}\n\n# Shard Constraint\n\n최대 {args.shards}개의 독립 조각으로 분할하라. "
        "각 조각은 architecture.md의 서로 다른 모듈을 소유하고 서로 다른 파일만 수정해야 하며, "
        "조각 간 순서 의존이 없어야 한다.",
    )

    update_state(ctx, "running", "architect")
    run_stage("architect", ctx, config, required=True)
    require_nonempty_artifact(ctx.architecture_file, "architect")
    capture_artifact_message(ctx, "architect", config, ctx.architecture_file)

    update_state(ctx, "running", "splitter", {"models": config["models"]})
    run_stage("splitter", ctx, config, required=True)
    shards_file = ctx.run_dir / "shards.md"
    shards = parse_shards(
        shards_file.read_text(encoding="utf-8", errors="replace") if shards_file.exists() else ""
    )[: args.shards]
    if not shards:
        add_message(ctx, "splitter", role_name(config, "splitter"), "Split Failed",
                    "Splitter produced no `## Shard N: ...` sections.")
        update_state(ctx, "failed", "done")
        write_dashboard(ctx)
        write_runs_index(control_repo)
        return 1
    add_message(
        ctx, "splitter", role_name(config, "splitter"), f"Split into {len(shards)} shards",
        "\n".join(f"- {shard['title']}" for shard in shards),
    )

    children = []
    child_ids = [f"{shard_run_id}-s{index + 1}" for index in range(len(shards))]
    update_state(ctx, "running", "shard", {"shard_children": child_ids})
    for index, (cid, shard) in enumerate(zip(child_ids, shards), start=1):
        architecture = ctx.architecture_file.read_text(
            encoding="utf-8", errors="replace"
        )
        shard_task = (
            f"{shard['body']}\n\n# 전체 목표 (참고용, 다른 조각은 구현하지 말 것)\n\n"
            f"{task}\n\n# Shared Architecture Contract\n\n{architecture}\n\n"
            "Preserve this architecture and implement only the module assigned to this shard."
        )
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            shard_task,
            "--target-repo", str(repo),
            "--run-id", cid,
            "--title", f"{title}-샤드{index}-{shard['title'][:20]}",
            "--fast",
        ]
        append_model_overrides(command, args)
        log = open(ctx.run_dir / f"shard-{index}.log", "wb")
        children.append(
            (cid, shard, subprocess.Popen(
                command, cwd=control_repo, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
            ), log)
        )
        time.sleep(2)

    results = []
    for index, (cid, shard, proc, log) in enumerate(children, start=1):
        finished = wait_child_orchestrator(proc, config)
        log.close()
        state_file = control_repo / "runs" / cid / "state.json"
        status = "failed"
        worktree = ""
        if state_file.exists():
            child_state = json.loads(state_file.read_text(encoding="utf-8"))
            status = child_state.get("status", "failed")
            worktree = child_state.get("worktree", "")
        if not finished:
            status = "timed_out"
            add_message(
                ctx, "shard", "FullAgent Shards", f"Shard Timed Out: {shard['title']}",
                f"`{cid}` killed after exceeding child_process_timeout_seconds "
                f"({config.get('child_process_timeout_seconds')}s).",
            )
        results.append({"run_id": cid, "title": shard["title"], "status": status, "worktree": worktree})
        add_message(ctx, "shard", "FullAgent Shards", f"Shard Finished: {shard['title']}",
                    f"`{cid}` → `{status}`")

    failed = [
        r for r in results
        if r["status"] not in {"approved", "review_rejected"}
    ]
    if failed:
        report_shards(ctx, repo, results, None, "shards_failed", base_sha)
        return 1

    carried_rejections = [r for r in results if r["status"] == "review_rejected"]
    if carried_rejections:
        add_message(
            ctx,
            "shard",
            "FullAgent Shards",
            "Rejected shard reviews carried into integration",
            "These shards are test-green but did not receive individual review approval. "
            "Their changes will be gated by the integrated test and review pass:\n\n"
            + "\n".join(
                f"- `{result['run_id']}`: {result['title']}"
                for result in carried_rejections
            ),
        )

    # Commit each shard branch, then merge them into one integration worktree.
    for result in results:
        strip_codex_agents_md(Path(result["worktree"]))
        subprocess.run(["git", "add", "-A"], cwd=result["worktree"], check=True)
        subprocess.run(
            ["git", "commit", "-m", f"Shard: {result['title']}"],
            cwd=result["worktree"], check=True,
            stdout=subprocess.DEVNULL,
        )

    update_state(ctx, "running", "merge")
    integrated_branch = f"codex/{shard_run_id}-integrated"
    integration = ctx.worktree
    integration.parent.mkdir(parents=True, exist_ok=True)
    run(["git", "worktree", "add", "-b", integrated_branch, str(integration), base_sha], repo)
    integration_ctx = replace(ctx, branch=integrated_branch)
    for result in results:
        merge = subprocess.run(
            ["git", "merge", "--no-edit", f"codex/{result['run_id']}"],
            cwd=integration, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if merge.returncode != 0:
            add_message(ctx, "merge", "FullAgent Shards", f"Merge Conflict: {result['title']}",
                        merge.stdout)
            if config["commands"].get("merge_fixer"):
                update_state(ctx, "running", "merge_fixer")
                run_stage_with_answers(
                    "merge_fixer",
                    integration_ctx,
                    config,
                    required=True,
                    check=False,
                )
                # git diff --check only flags whitespace errors, not leftover
                # <<<<<<< conflict markers, so scan file contents directly
                # before trusting the merge fixer's output enough to commit it.
                leftover = find_conflict_marker_file(integration)
                if leftover is not None:
                    add_message(
                        ctx, "merge_fixer", role_name(config, "merge_fixer"),
                        "Unresolved Conflict Markers",
                        f"`{leftover.relative_to(integration)}` still contains "
                        "raw merge-conflict markers after merge_fixer ran.",
                    )
                    report_shards(ctx, repo, results, None, "merge_failed", base_sha)
                    return 1
                conflict = subprocess.run(
                    ["git", "diff", "--check"], cwd=integration,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                subprocess.run(["git", "add", "-A"], cwd=integration, check=True)
                commit = subprocess.run(
                    ["git", "commit", "--no-edit"], cwd=integration,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                if conflict.returncode != 0 or commit.returncode != 0:
                    report_shards(ctx, repo, results, None, "merge_failed", base_sha)
                    return 1
            else:
                report_shards(ctx, repo, results, None, "merge_failed", base_sha)
                return 1
    snapshot_worktree(integration_ctx, "08-merged")
    write_codex_agents_md(integration_ctx, config)

    if config["commands"].get("integrator"):
        update_state(ctx, "running", "integrator")
        run_stage_with_answers(
            "integrator", integration_ctx, config, required=False
        )
        snapshot_worktree(integration_ctx, "09-integrated")
    if not verify_meaningful_implementation(integration_ctx, base_sha):
        report_shards(ctx, repo, results, integrated_branch, "implementation_missing", base_sha)
        return 1
    if not verify_integration_complete(integration_ctx):
        report_shards(ctx, repo, results, integrated_branch, "integration_failed", base_sha)
        return 1

    tests_ok = run_tests_with_fixes(integration_ctx, config)
    if not tests_ok:
        report_shards(ctx, repo, results, integrated_branch, "tests_failed", base_sha)
        return 1
    if not run_quality_gates_with_fixes(integration_ctx, config):
        report_shards(ctx, repo, results, integrated_branch, "quality_failed", base_sha)
        return 1
    run_visual_verifier(integration_ctx, config, base=base_sha)
    approved = run_review_loop(integration_ctx, config, diff_base=base_sha)
    status = "approved" if approved else "review_rejected"

    # Shard worktrees are merged; tidy them up and keep only the integrated one.
    if approved:
        for result in results:
            subprocess.run(["git", "worktree", "remove", "--force", result["worktree"]],
                           cwd=repo, check=False)
    report_shards(ctx, repo, results, integrated_branch, status, base_sha)
    return 0 if approved else 1


def report_shards(
    ctx: RunContext,
    repo: Path,
    results: list[dict[str, str]],
    integrated_branch: str | None,
    status: str,
    base_sha: str,
) -> None:
    report = [
        f"# FullAgent Shard Report: {ctx.title}",
        "",
        f"- Status: `{status}`",
        f"- Base commit: `{base_sha[:12]}`",
        f"- Control repository: `{ctx.control_repo}`",
        f"- Product repository: `{ctx.repo}`",
        f"- Integrated branch: `{integrated_branch or '(merge not reached)'}`",
        f"- Integrated worktree: `{ctx.worktree}`",
        "",
        "## Shards",
        "",
    ]
    for result in results:
        report.append(f"- `{result['run_id']}` {result['title']}: {result['status']}")
    report.extend(["", "## Next Steps", "",
                   "- Review `diff.patch` and merge the integrated branch if approved.", ""])
    ctx.report_file.write_text("\n".join(report), encoding="utf-8")
    update_state(ctx, status, "done", {"integrated_branch": integrated_branch or ""})
    write_dashboard(ctx)
    write_runs_index(ctx.control_repo)
    print(ctx.report_file)


def run_stage(
    name: str,
    ctx: RunContext,
    config: dict[str, Any],
    *,
    required: bool,
    check: bool = True,
    extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = config["commands"].get(name, "")
    if not command:
        if required:
            raise SystemExit(f"Missing command: commands.{name} in fullagent.json")
        return subprocess.CompletedProcess(args=name, returncode=0, stdout="", stderr="")

    values = template_values(ctx, config)
    if extra:
        values.update(extra)
    rendered = command.format(**values)
    log_file = ctx.run_dir / f"{name}.log"
    add_message(
        ctx,
        name,
        role_name(config, name),
        "Stage Started",
        f"Command:\n\n```bash\n{rendered}\n```",
    )
    attempts: list[tuple[str, subprocess.CompletedProcess[str]]] = []
    max_retries = int(config.get("max_stage_retries", 2))
    fallback = fallback_config(config)
    capacity_budget = float(fallback.get("capacity_retry_budget_seconds", 300))
    capacity_first_delay = float(fallback.get("capacity_first_retry_delay_seconds", 30))
    stage_started = time.monotonic()
    capacity_wait_total = 0.0
    capacity_errors = 0
    consecutive_capacity = 0
    transient_retries = 0
    using_fallback = False
    active_command = rendered

    def execute(command: str) -> subprocess.CompletedProcess[str]:
        # start_new_session puts the stage in its own process group, so a timeout
        # or Ctrl-C kills grandchildren (claude/codex) too instead of orphaning them.
        process = subprocess.Popen(
            command,
            cwd=stage_cwd(ctx),
            shell=True,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=stage_timeout(config, name))
            return subprocess.CompletedProcess(
                args=command, returncode=process.returncode, stdout=stdout, stderr=stderr
            )
        except subprocess.TimeoutExpired:
            kill_process_group(process)
            stdout, stderr = process.communicate()
            return subprocess.CompletedProcess(
                args=command,
                returncode=124,
                stdout=stdout or "",
                stderr=f"{stderr or ''}\nStage timed out after {stage_timeout(config, name)} seconds.",
            )
        except KeyboardInterrupt:
            kill_process_group(process)
            raise

    infra_exhausted = False
    while True:
        result = execute(active_command)
        attempts.append((active_command, result))
        if result.returncode == 0:
            break

        if is_capacity_stage_failure(result):
            capacity_errors += 1
            consecutive_capacity += 1
            # First capacity error on this executor: one short same-model retry.
            if consecutive_capacity == 1 and capacity_wait_total + capacity_first_delay <= capacity_budget:
                update_state(ctx, "running", name, {"stage_retry_reason": "capacity"})
                add_message(
                    ctx, name, role_name(config, name),
                    "Capacity Error: short same-model retry",
                    result.stderr or result.stdout or f"Exit code {result.returncode}",
                )
                time.sleep(capacity_first_delay)
                capacity_wait_total += capacity_first_delay
                continue
            # Second consecutive capacity error: stop retrying this executor
            # and cross over to the other CLI vendor.
            if not using_fallback and fallback.get("enabled", True):
                fallback_command = build_fallback_command(active_command, ctx, config)
                if fallback_command:
                    using_fallback = True
                    consecutive_capacity = 0
                    update_state(ctx, "running", name, {"stage_fallback": "cross_cli"})
                    add_message(
                        ctx, name, role_name(config, name),
                        "Capacity Fallback: switching executor CLI",
                        f"Command:\n\n```bash\n{fallback_command}\n```",
                    )
                    active_command = fallback_command
                    continue
            infra_exhausted = True
            break

        consecutive_capacity = 0
        if is_transient_stage_failure(result) and transient_retries < max_retries:
            transient_retries += 1
            update_state(ctx, "running", name, {"stage_retry": transient_retries})
            add_message(
                ctx, name, role_name(config, name),
                f"Transient Failure: Retry {transient_retries}/{max_retries}",
                result.stderr or result.stdout or f"Exit code {result.returncode}",
            )
            time.sleep(min(2 ** transient_retries, 4))
            continue
        break

    log_file.write_text(
        "\n\n".join(
            f"# Attempt {index}\n$ {attempt_command}\n\n## stdout\n{attempt.stdout}"
            f"\n\n## stderr\n{attempt.stderr}"
            for index, (attempt_command, attempt) in enumerate(attempts, start=1)
        ) + "\n",
        encoding="utf-8",
    )
    record_stage_metrics(ctx, name, {
        "duration_seconds": round(time.monotonic() - stage_started, 1),
        "attempts": len(attempts),
        "transient_retries": transient_retries,
        "capacity_errors": capacity_errors,
        "fallback_used": using_fallback,
        "exit_code": result.returncode,
    })
    write_handoff(ctx, name, active_command, result)
    if infra_exhausted:
        add_message(
            ctx, name, role_name(config, name),
            "Infrastructure Interrupted",
            "Every executor hit capacity errors. The run is preserved for resume; "
            f"see HANDOFF.md and {log_file}.",
        )
        raise InfraInterrupted(
            f"Stage {name} interrupted by provider capacity errors after "
            f"{capacity_errors} attempts. See {log_file}"
        )
    output = result.stdout.strip() or result.stderr.strip() or "No output."
    add_message(
        ctx,
        name,
        role_name(config, name),
        "Stage Finished" if result.returncode == 0 else "Stage Failed",
        f"Exit code: `{result.returncode}`\n\n{output}",
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"Stage failed: {name}. See {log_file}")
    return result


TRANSIENT_STAGE_PATTERNS = re.compile(
    r"(?i)(rate.?limit|too many requests|connection (reset|refused|closed)|"
    r"temporar(?:y|ily) unavailable|timed? out|timeout|bad gateway|"
    r"service unavailable|gateway timeout|\b50[234]\b)"
)

# Provider-side saturation, as opposed to generic network flakiness above.
# These get a bounded retry-then-switch-executor policy instead of blind
# same-model retries, and end the run as `infra_interrupted`, not `failed`.
CAPACITY_PATTERNS = re.compile(
    r"(?i)(capacity|overloaded|insufficient[_ ]quota|usage limit|quota exceeded|"
    r"model.{0,20}unavailable|\b529\b|\b429\b)"
)


class InfraInterrupted(RuntimeError):
    """Raised when a stage cannot run because every executor is saturated.

    Distinct from a quality failure: the work in the worktree is intact and
    the run should be resumed later, not judged as failed."""


def is_transient_stage_failure(result: subprocess.CompletedProcess[str]) -> bool:
    """Classify infrastructure failures that are safe to resume and retry."""
    if result.returncode in {124, 137, 143}:
        return True
    return bool(TRANSIENT_STAGE_PATTERNS.search(result.stdout + "\n" + result.stderr))


def is_capacity_stage_failure(result: subprocess.CompletedProcess[str]) -> bool:
    """Classify provider capacity/quota saturation (subset of infra failures)."""
    if result.returncode == 0:
        return False
    return bool(CAPACITY_PATTERNS.search(result.stdout + "\n" + result.stderr))


def fallback_config(config: dict[str, Any]) -> dict[str, Any]:
    fallback = config.get("fallback", {})
    return fallback if isinstance(fallback, dict) else {}


CODEX_OUTPUT_FLAG = re.compile(r"-o\s+(\S+)")
SHELL_REDIRECT = re.compile(r"\s*>\s*(\S+)\s*$")


def build_fallback_command(rendered: str, ctx: RunContext, config: dict[str, Any]) -> str | None:
    """Swap the executor CLI in a rendered stage command (codex ⇄ claude).

    The prompt-producing left side of the pipe is reused verbatim; only the
    consuming CLI segment is replaced. Different vendors rarely saturate at
    the same time, so this is the primary capacity escape hatch."""
    models = config.get("models", DEFAULT_CONFIG["models"])
    claude_model = models.get("claude", {})
    codex_model = models.get("codex", {})
    worktree = shlex.quote(str(ctx.worktree))

    codex_split = rendered.rfind("| codex exec")
    claude_split = rendered.rfind("| claude ")

    if codex_split > claude_split and codex_split != -1:
        prefix = rendered[:codex_split]
        codex_segment = rendered[codex_split:]
        output_match = CODEX_OUTPUT_FLAG.search(codex_segment)
        redirect = f" > {output_match.group(1)}" if output_match else ""
        permission_flags = fallback_config(config).get(
            "claude_permission_flags", "--permission-mode acceptEdits"
        )
        return (
            f"{prefix}| claude --model {claude_model.get('name', 'sonnet')} "
            f"--effort {claude_model.get('effort', 'medium')} --print "
            f"{permission_flags}{redirect}"
        )

    if claude_split != -1:
        prefix = rendered[:claude_split]
        claude_segment = rendered[claude_split:]
        redirect_match = SHELL_REDIRECT.search(claude_segment)
        output_flag = f"-o {redirect_match.group(1)} " if redirect_match else ""
        return (
            f"{prefix}| codex exec --sandbox workspace-write "
            f"--model {codex_model.get('name', 'gpt-5.4')} "
            f"-c model_reasoning_effort={codex_model.get('effort', 'medium')} "
            f"--cd {worktree} {output_flag}-"
        )

    return None


def record_stage_metrics(ctx: RunContext, name: str, metrics: dict[str, Any]) -> None:
    """Accumulate per-stage operational metrics in state.json under stage_metrics."""
    existing = read_state_value(ctx, "stage_metrics", {})
    if not isinstance(existing, dict):
        existing = {}
    existing[name] = metrics
    update_state(
        ctx,
        read_state_value(ctx, "status", "running"),
        read_state_value(ctx, "current_stage", name),
        {"stage_metrics": existing},
    )


def write_handoff(
    ctx: RunContext,
    name: str,
    command: str,
    result: subprocess.CompletedProcess[str],
) -> None:
    """Refresh the run checkpoint so a replacement executor can resume from
    files instead of replaying the whole conversation."""
    def tail(path: Path, lines: int = 30) -> str:
        if not path.exists():
            return "(not produced yet)"
        content = path.read_text(encoding="utf-8", errors="replace").strip()
        return "\n".join(content.splitlines()[-lines:]) or "(empty)"

    changed_files = "(worktree missing)"
    if ctx.worktree.exists():
        status_proc = subprocess.run(
            ["git", "-C", str(ctx.worktree), "status", "--short"],
            capture_output=True,
            text=True,
        )
        changed_files = status_proc.stdout.strip() or "(clean)"

    handoff = ctx.run_dir / "HANDOFF.md"
    handoff.write_text(
        "\n".join(
            [
                f"# Handoff: {ctx.title}",
                "",
                f"- Updated: {dt.datetime.now().isoformat(timespec='seconds')}",
                f"- Branch: `{ctx.branch}`",
                f"- Worktree: `{ctx.worktree}`",
                f"- Last stage: `{name}` (exit code {result.returncode})",
                "",
                "## Last command",
                "",
                "```bash",
                command,
                "```",
                "",
                "## Modified files (git status --short)",
                "",
                "```",
                changed_files,
                "```",
                "",
                "## Latest test results (tail)",
                "",
                "```",
                tail(ctx.run_dir / "tester.log"),
                "```",
                "",
                "## Latest quality gate results (tail)",
                "",
                "```",
                tail(ctx.run_dir / "quality_gate.log"),
                "```",
                "",
                "## Resume",
                "",
                f"- Re-run the failing stage command above from `{ctx.worktree}`.",
                "- Diff so far: `git -C {0} diff`".format(ctx.worktree),
                "",
            ]
        ),
        encoding="utf-8",
    )


def kill_process_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def wait_child_orchestrator(process: subprocess.Popen, config: dict[str, Any]) -> bool:
    """Wait for an arena/shard child orchestrator process. A child runs its own
    full stage pipeline (each stage already has its own timeout), but a hang in
    the child's own Python code (stuck git call, deadlocked worktree lock) isn't
    covered by any per-stage timeout. Enforce a hard ceiling here so one stuck
    child can't block the whole arena/shard run forever. Returns False on
    timeout."""
    timeout = int(config.get("child_process_timeout_seconds", 14400))
    try:
        process.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        kill_process_group(process)
        process.wait()
        return False


def stage_timeout(config: dict[str, Any], name: str) -> int:
    timeouts = config.get("stage_timeouts", {})
    return int(timeouts.get(name, config.get("default_timeout_seconds", 1800)))


def stage_cwd(ctx: RunContext) -> Path:
    return ctx.worktree if ctx.worktree.exists() else ctx.repo


def template_values(ctx: RunContext, config: dict[str, Any] | None = None) -> dict[str, str]:
    quality = codex_quality_config(config or {})
    models = (config or DEFAULT_CONFIG).get("models", DEFAULT_CONFIG["models"])
    image_args = (
        codex_image_args(ctx)
        if codex_quality_enabled(config or {}) and quality.get("use_image_inputs", True)
        else ""
    )
    return {
        "repo": shlex.quote(str(ctx.repo)),
        "control_repo": shlex.quote(str(ctx.control_repo)),
        "worktree": shlex.quote(str(ctx.worktree)),
        "run_dir": shlex.quote(str(ctx.run_dir)),
        "task_file": shlex.quote(str(ctx.task_file)),
        "brainstorm_file": shlex.quote(str(ctx.brainstorm_file)),
        "plan_file": shlex.quote(str(ctx.plan_file)),
        "architecture_file": shlex.quote(str(ctx.architecture_file)),
        "test_plan_file": shlex.quote(str(ctx.test_plan_file)),
        "diff_file": shlex.quote(str(ctx.diff_file)),
        "review_file": shlex.quote(str(ctx.review_file)),
        "visual_report_file": shlex.quote(str(ctx.run_dir / "visual_report.md")),
        "visual_screenshots_dir": shlex.quote(str(ctx.run_dir / "visual_screenshots")),
        "codex_review_file": shlex.quote(str(ctx.run_dir / "codex-review.md")),
        "tester_log_file": shlex.quote(str(ctx.run_dir / "tester.log")),
        "quality_gate_log_file": shlex.quote(str(ctx.run_dir / "quality_gate.log")),
        "report_file": shlex.quote(str(ctx.report_file)),
        "questions_file": shlex.quote(str(ctx.run_dir / "questions.md")),
        "answers_file": shlex.quote(str(ctx.run_dir / "answers.md")),
        "handoff_file": shlex.quote(str(ctx.run_dir / "HANDOFF.md")),
        "conversation_file": shlex.quote(str(ctx.run_dir / "conversation.md")),
        "agents_file": shlex.quote(str(ctx.worktree / "AGENTS.md")),
        "candidates_file": shlex.quote(str(ctx.run_dir / "candidates.md")),
        "judge_file": shlex.quote(str(ctx.run_dir / "judge.md")),
        "shards_file": shlex.quote(str(ctx.run_dir / "shards.md")),
        "codex_quality_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-quality.md")),
        "product_quality_skill": shlex.quote(str(ctx.control_repo / "skills" / "fullagent-product-quality" / "SKILL.md")),
        "frontend_quality_reference": shlex.quote(str(ctx.control_repo / "skills" / "fullagent-product-quality" / "references" / "frontend.md")),
        "backend_quality_reference": shlex.quote(str(ctx.control_repo / "skills" / "fullagent-product-quality" / "references" / "backend.md")),
        "release_gates_reference": shlex.quote(str(ctx.control_repo / "skills" / "fullagent-product-quality" / "references" / "release-gates.md")),
        "visual_auditor_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-visual-auditor.md")),
        "codex_reviewer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-independent-reviewer.md")),
        "codex_image_args": image_args,
        "skill_detector_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "skill-detector.md")),
        "brainstormer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-brainstormer.md")),
        "planner_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-planner.md")),
        "architect_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-architect.md")),
        "test_writer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-test-writer.md")),
        "implementer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-implementer.md")),
        "answerer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-answerer.md")),
        "judge_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-judge.md")),
        "splitter_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-splitter.md")),
        "merge_fixer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-merge-fixer.md")),
        "integrator_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-integrator.md")),
        "fixer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-fixer.md")),
        "reviewer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "claude-reviewer.md")),
        "review_fixer_prompt": shlex.quote(str(ctx.control_repo / "prompts" / "codex-review-fixer.md")),
        "title": ctx.title,
        "quoted_title": shlex.quote(ctx.title),
        "run_id": ctx.run_id,
        "branch": shlex.quote(ctx.branch),
        "claude_model": shlex.quote(str(models["claude"]["name"])),
        "claude_effort": shlex.quote(str(models["claude"]["effort"])),
        "codex_model": shlex.quote(str(models["codex"]["name"])),
        "codex_effort": shlex.quote(str(models["codex"]["effort"])),
    }


def role_name(config: dict[str, Any], stage: str) -> str:
    return config.get("roles", {}).get(stage, stage.replace("_", " ").title())


def read_state_value(ctx: RunContext, key: str, default: Any) -> Any:
    if not ctx.state_file.exists():
        return default
    state = json.loads(ctx.state_file.read_text(encoding="utf-8"))
    return state.get(key, default)


def auto_detect_skills(ctx: RunContext, task: str) -> None:
    hints = {
        "frontend": ["ui", "css", "react", "vue", "화면", "프론트", "디자인"],
        "backend": ["api", "server", "database", "db", "서버", "백엔드"],
        "testing": ["test", "tdd", "테스트", "검증"],
        "docs": ["readme", "문서", "docs", "documentation"],
        "git": ["branch", "commit", "pr", "worktree", "브랜치", "커밋"],
        "codex-image-input": ["image attachment path", ".png", ".jpg", ".jpeg", ".webp"],
    }
    lowered = task.lower()
    detected = [
        name
        for name, keywords in hints.items()
        if any(keyword in lowered for keyword in keywords)
    ]
    if not detected:
        detected = ["general"]
    if "frontend" in detected:
        detected.extend(["frontend-skill", "taste-skill", "stop-slop", "visual-verification"])
    if "codex-image-input" in detected and "frontend" not in detected:
        detected.append("visual-reference")
    detected = list(dict.fromkeys(detected))
    update_state(ctx, "running", "skill_detector", {"detected_skills": detected})
    add_message(
        ctx,
        "skill_detector",
        "FullAgent Skill Detector",
        "Skills Detected",
        "\n".join(f"- {skill}" for skill in detected),
    )


def snapshot_worktree(ctx: RunContext, label: str) -> None:
    if not ctx.worktree.exists():
        return
    # Intent-to-add so newly created files show up in git diff.
    subprocess.run(
        ["git", "add", "-A", "-N"],
        cwd=ctx.worktree,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    diff = subprocess.run(
        ["git", "diff", "--binary"],
        cwd=ctx.worktree,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    status = subprocess.run(
        ["git", "status", "--short"],
        cwd=ctx.worktree,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stamp = dt.datetime.now().strftime("%H%M%S")
    safe_label = re.sub(r"[^A-Za-z0-9가-힣-]+", "-", label).strip("-") or "snapshot"
    patch_file = ctx.snapshots_dir / f"{stamp}-{safe_label}.patch"
    status_file = ctx.snapshots_dir / f"{stamp}-{safe_label}.status"
    patch_file.write_text(diff.stdout, encoding="utf-8")
    status_file.write_text(status.stdout, encoding="utf-8")
    add_message(
        ctx,
        "snapshot",
        "FullAgent Autosave",
        f"Snapshot: {label}",
        f"Patch: `{patch_file}`\n\nStatus:\n\n```text\n{status.stdout or 'clean'}\n```",
    )


def update_state(
    ctx: RunContext,
    status: str,
    stage: str,
    extra: dict[str, Any] | None = None,
) -> None:
    state = {
        "run_id": ctx.run_id,
        "title": ctx.title,
        "status": status,
        "current_stage": stage,
        "branch": ctx.branch,
        "control_repo": str(ctx.control_repo),
        "repo": str(ctx.repo),
        "target_repo": str(ctx.repo),
        "worktree": str(ctx.worktree),
        "task_file": str(ctx.task_file),
        "brainstorm_file": str(ctx.brainstorm_file),
        "plan_file": str(ctx.plan_file),
        "architecture_file": str(ctx.architecture_file),
        "conversation_file": str(ctx.run_dir / "conversation.md"),
        "test_plan_file": str(ctx.test_plan_file),
        "diff_file": str(ctx.diff_file),
        "review_file": str(ctx.review_file),
        "report_file": str(ctx.report_file),
        "dashboard_file": str(ctx.dashboard_file),
        "snapshots_dir": str(ctx.snapshots_dir),
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "orchestrator_pid": os.getpid(),
    }
    if ctx.state_file.exists():
        previous = json.loads(ctx.state_file.read_text(encoding="utf-8"))
        state = {**previous, **state}
    if extra:
        state.update(extra)
    ctx.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def add_message(ctx: RunContext, stage: str, role: str, title: str, body: str) -> Path:
    existing = sorted(ctx.messages_dir.glob("*.md"))
    index = len(existing) + 1
    path = ctx.messages_dir / f"{index:03d}-{stage}.md"
    path.write_text(
        "\n".join(
            [
                "---",
                f"stage: {stage}",
                f"role: {role}",
                f"title: {title}",
                f"created_at: {dt.datetime.now().isoformat(timespec='seconds')}",
                "---",
                "",
                f"# {title}",
                "",
                body.strip(),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def capture_artifact_message(
    ctx: RunContext,
    stage: str,
    config: dict[str, Any],
    artifact: Path,
) -> None:
    if not artifact.exists():
        return
    content = artifact.read_text(encoding="utf-8", errors="replace").strip()
    if content:
        add_message(ctx, stage, role_name(config, stage), f"{stage.title()} Artifact", content)


def write_dashboard(ctx: RunContext) -> None:
    state = {}
    if ctx.state_file.exists():
        state = json.loads(ctx.state_file.read_text(encoding="utf-8"))
    messages = [parse_message(path) for path in sorted(ctx.messages_dir.glob("*.md"))]
    diff_preview = read_preview(ctx.diff_file, 8000)
    review_preview = read_preview(ctx.review_file, 4000)
    html_text = render_dashboard(ctx, state, messages, diff_preview, review_preview)
    ctx.dashboard_file.write_text(html_text, encoding="utf-8")


def write_runs_index(repo: Path) -> None:
    runs_dir = repo / "runs"
    runs_dir.mkdir(exist_ok=True)
    rows = []
    for state_file in sorted(runs_dir.glob("*/state.json"), reverse=True):
        state = json.loads(state_file.read_text(encoding="utf-8"))
        run_path = state_file.parent
        rows.append(
            "<tr>"
            f"<td>{html.escape(state.get('updated_at', ''))}</td>"
            f"<td>{html.escape(state.get('status', ''))}</td>"
            f"<td>{html.escape(state.get('current_stage', ''))}</td>"
            f"<td>{html.escape(state.get('title', run_path.name))}</td>"
            f"<td><a href=\"{html.escape(run_path.name)}/index.html\">dashboard</a></td>"
            f"<td><a href=\"{html.escape(run_path.name)}/report.md\">report</a></td>"
            "</tr>"
        )
    body = "\n".join(rows) or "<tr><td colspan=\"6\">No runs yet.</td></tr>"
    (runs_dir / "index.html").write_text(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>FullAgent Runs</title>
  <style>
    body {{ margin: 24px; font: 14px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #060606; color: #f7f2df; }}
    h1 {{ font-size: 28px; letter-spacing: 0; }}
    table {{ width: 100%; border-collapse: collapse; background: #0d0d0b; border: 1px solid #6f5521; }}
    th, td {{ padding: 10px; border-bottom: 1px solid #3b2d12; text-align: left; vertical-align: top; }}
    th {{ color: #f4c542; }}
    a {{ color: #f4c542; }}
  </style>
</head>
<body>
  <h1>FullAgent Runs</h1>
  <table>
    <thead><tr><th>Updated</th><th>Status</th><th>Stage</th><th>Title</th><th>Dashboard</th><th>Report</th></tr></thead>
    <tbody>{body}</tbody>
  </table>
</body>
</html>
""",
        encoding="utf-8",
    )


def parse_message(path: Path) -> dict[str, str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta: dict[str, str] = {"stage": path.stem, "role": "Agent", "title": path.stem}
    body = raw
    if raw.startswith("---\n"):
        _, frontmatter, body = raw.split("---\n", 2)
        for line in frontmatter.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
    meta["body"] = body.strip()
    meta["file"] = str(path)
    return meta


def read_preview(path: Path, limit: int) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) > limit:
        return text[:limit] + "\n\n... truncated ..."
    return text


def render_dashboard(
    ctx: RunContext,
    state: dict[str, Any],
    messages: list[dict[str, str]],
    diff_preview: str,
    review_preview: str,
) -> str:
    status = html.escape(str(state.get("status", "unknown")))
    stage = html.escape(str(state.get("current_stage", "unknown")))
    flow = render_flow(stage)
    message_cards = "\n".join(render_message(message) for message in messages)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>FullAgent Run - {html.escape(ctx.title)}</title>
  <style>
    :root {{
      --bg: #060606;
      --ink: #f7f2df;
      --muted: #b8a76e;
      --line: #6f5521;
      --panel: #0d0d0b;
      --panel-2: #12100a;
      --accent: #f4c542;
      --accent-2: #61c36f;
      --danger: #ef493f;
      --code: #030303;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--ink);
      background: var(--bg);
    }}
    header {{
      padding: 28px 32px 20px;
      border-bottom: 1px solid var(--line);
      background: radial-gradient(circle at 50% 0%, #2c2107 0, #0d0d0b 34%, #050505 72%);
    }}
    h1 {{
      margin: 0 0 12px;
      font-size: 28px;
      letter-spacing: 0;
    }}
    .meta {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      color: var(--muted);
    }}
    .pill {{
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 5px 10px;
      background: #0a0906;
    }}
    main {{
      display: grid;
      grid-template-columns: minmax(280px, 380px) minmax(0, 1fr);
      gap: 20px;
      padding: 20px;
    }}
    section {{
      min-width: 0;
    }}
    .panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    h2 {{
      margin: 0 0 10px;
      font-size: 15px;
      letter-spacing: 0;
    }}
    .flow {{
      display: grid;
      grid-template-columns: repeat(4, minmax(160px, 1fr));
      gap: 14px;
      padding: 20px 32px 8px;
      background: #050505;
    }}
    .step {{
      position: relative;
      min-height: 134px;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 28px 14px 16px;
      background: linear-gradient(180deg, #0f0d08, #070707);
      box-shadow: inset 0 0 0 1px rgba(244,197,66,0.12);
    }}
    .step::after {{
      content: "→";
      position: absolute;
      right: -14px;
      top: 50%;
      transform: translateY(-50%);
      color: var(--accent);
      font-size: 24px;
    }}
    .step:nth-child(4)::after,
    .step:nth-child(8)::after {{
      content: "";
    }}
    .step.active {{
      border-color: var(--accent);
      box-shadow: 0 0 24px rgba(244,197,66,0.24), inset 0 0 0 1px rgba(244,197,66,0.35);
    }}
    .step.done {{
      border-color: #6c9b55;
    }}
    .num {{
      position: absolute;
      top: -17px;
      left: 50%;
      width: 34px;
      height: 34px;
      transform: translateX(-50%);
      border-radius: 999px;
      display: grid;
      place-items: center;
      color: #111;
      background: var(--accent);
      font-weight: 800;
      box-shadow: 0 0 18px rgba(244,197,66,0.45);
    }}
    .icon {{
      font-size: 26px;
      color: var(--accent);
      margin-bottom: 8px;
    }}
    .step-title {{
      font-size: 17px;
      font-weight: 800;
      margin-bottom: 4px;
    }}
    .step-subtitle {{
      color: var(--muted);
      font-size: 13px;
    }}
    .timeline {{
      display: grid;
      gap: 12px;
    }}
    .message {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-left: 4px solid var(--accent);
      border-radius: 8px;
      padding: 14px;
    }}
    .message[data-stage*="reviewer"] {{ border-left-color: var(--accent-2); }}
    .message h3 {{
      margin: 0 0 4px;
      font-size: 15px;
      letter-spacing: 0;
    }}
    .role {{
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 10px;
    }}
    pre {{
      overflow: auto;
      max-height: 420px;
      border-radius: 8px;
      padding: 12px;
      color: #e9fff8;
      background: var(--code);
      white-space: pre-wrap;
      word-break: break-word;
    }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
    a {{ color: var(--accent); }}
    p {{ color: var(--muted); }}
    @media (max-width: 860px) {{
      .flow {{ grid-template-columns: 1fr; padding: 20px 12px 8px; }}
      .step::after {{ content: ""; }}
      main {{ grid-template-columns: 1fr; padding: 12px; }}
      header {{ padding: 20px 16px; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>{html.escape(ctx.title)}</h1>
    <div class="meta">
      <span class="pill">status: {status}</span>
      <span class="pill">stage: {stage}</span>
      <span class="pill">run: {html.escape(ctx.run_id)}</span>
      <span class="pill">branch: {html.escape(ctx.branch)}</span>
    </div>
  </header>
  <div class="flow">
    {flow}
  </div>
  <main>
    <section>
      <div class="panel">
        <h2>Artifacts</h2>
        <p><a href="task.md">task.md</a></p>
        <p><a href="brainstorm.md">brainstorm.md</a></p>
        <p><a href="plan.md">plan.md</a></p>
        <p><a href="architecture.md">architecture.md</a></p>
        <p><a href="conversation.md">conversation.md</a></p>
        <p><a href="test-plan.md">test-plan.md</a></p>
        <p><a href="diff.patch">diff.patch</a></p>
        <p><a href="review.md">review.md</a></p>
        <p><a href="report.md">report.md</a></p>
        <p><a href="state.json">state.json</a></p>
      </div>
      <div class="panel">
        <h2>Review</h2>
        <pre><code>{html.escape(review_preview or "No review yet.")}</code></pre>
      </div>
      <div class="panel">
        <h2>Diff Preview</h2>
        <pre><code>{html.escape(diff_preview or "No diff yet.")}</code></pre>
      </div>
    </section>
    <section>
      <div class="timeline">
        {message_cards}
      </div>
    </section>
  </main>
</body>
</html>
"""


def render_flow(current_stage: str) -> str:
    steps = [
        ("0", "skill_detector", "시작", "스킬 자동 감지", "◎"),
        ("1", "brainstormer", "브레인스토밍", "아이디어 정리 및 설계", "?"),
        ("2", "worktree", "워크트리 만들기", "격리된 작업 공간 생성", "⑂"),
        ("3", "planner", "계획 짜기", "작업 계획 수립", "☑"),
        ("4", "implementer", "실행", "계획 기반 구현", "↗"),
        ("5", "tester", "테스트 주도 개발", "RED-GREEN-REFACTOR", "</>"),
        ("6", "reviewer", "코드 리뷰 요청", "검토 및 피드백", "⌕"),
        ("7", "done", "브랜치 마무리", "정리 및 완료", "⚑"),
    ]
    order = {stage: index for index, (_, stage, _, _, _) in enumerate(steps)}
    active_index = order.get(current_stage, order.get(stage_alias(current_stage), 0))
    cards = []
    for index, (num, stage, title, subtitle, icon) in enumerate(steps):
        state = "active" if index == active_index else "done" if index < active_index else ""
        cards.append(
            f"""<article class="step {state}">
  <div class="num">{html.escape(num)}</div>
  <div class="icon">{html.escape(icon)}</div>
  <div class="step-title">{html.escape(title)}</div>
  <div class="step-subtitle">{html.escape(subtitle)}</div>
</article>"""
        )
    return "\n".join(cards)


def stage_alias(stage: str) -> str:
    aliases = {
        "task": "skill_detector",
        "diff": "reviewer",
        "test_writer": "tester",
        "fixer": "tester",
        "answerer": "implementer",
        "arena": "implementer",
        "judge": "reviewer",
        "splitter": "planner",
        "architect": "planner",
        "shard": "implementer",
        "merge": "tester",
        "merge_fixer": "tester",
        "integrator": "tester",
        "commit": "done",
        "pr": "done",
    }
    return aliases.get(stage, stage)


def render_message(message: dict[str, str]) -> str:
    return f"""<article class="message" data-stage="{html.escape(message.get("stage", ""))}">
  <h3>{html.escape(message.get("title", "Message"))}</h3>
  <div class="role">{html.escape(message.get("role", "Agent"))} · {html.escape(message.get("created_at", ""))}</div>
  <pre><code>{html.escape(message.get("body", ""))}</code></pre>
</article>"""


def run(
    command: list[str],
    cwd: Path,
    *,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


if __name__ == "__main__":
    sys.exit(main())

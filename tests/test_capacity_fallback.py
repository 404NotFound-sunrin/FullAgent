import json
import shlex
import subprocess
import sys
from pathlib import Path

import fullagent
import pytest


def make_context(tmp_path: Path) -> fullagent.RunContext:
    control = tmp_path / "control"
    product = tmp_path / "product"
    control.mkdir()
    product.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=product, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=product, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=product, check=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-qm", "initial"], cwd=product, check=True
    )
    ctx = fullagent.build_run_context(
        control, product, {"worktree_dir": "../worktrees"}, "run", "Test"
    )
    ctx.run_dir.mkdir(parents=True)
    ctx.messages_dir.mkdir()
    ctx.snapshots_dir.mkdir()
    ctx.worktree.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "worktree", "add", "-b", ctx.branch, str(ctx.worktree), "HEAD"],
        cwd=product, check=True, stdout=subprocess.DEVNULL,
    )
    return ctx


@pytest.mark.parametrize(
    "stderr",
    [
        "Error: model is at capacity",
        "The service is overloaded, try again later",
        "insufficient_quota",
        "You have hit your usage limit",
        "HTTP 529",
        "429 Too Many Requests",
    ],
)
def test_capacity_failures_are_classified(stderr: str):
    result = subprocess.CompletedProcess("agent", 1, "", stderr)
    assert fullagent.is_capacity_stage_failure(result)


def test_successful_result_is_not_capacity():
    result = subprocess.CompletedProcess("agent", 0, "capacity", "")
    assert not fullagent.is_capacity_stage_failure(result)


def test_plain_failure_is_not_capacity():
    result = subprocess.CompletedProcess("agent", 1, "", "syntax error in product code")
    assert not fullagent.is_capacity_stage_failure(result)


def test_fallback_swaps_codex_for_claude(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    rendered = (
        "python3 render_prompt.py PROMPT p.md | codex exec --sandbox workspace-write "
        "--model gpt-5.4 -c model_reasoning_effort=high --cd /wt -o /out/report.md -"
    )

    fallback = fullagent.build_fallback_command(rendered, ctx, config)

    assert fallback is not None
    assert fallback.startswith("python3 render_prompt.py PROMPT p.md | claude ")
    assert "--model sonnet" in fallback
    assert "--print" in fallback
    assert "--permission-mode acceptEdits" in fallback
    assert fallback.rstrip().endswith("> /out/report.md")
    assert "codex" not in fallback


def test_fallback_swaps_claude_for_codex(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    rendered = (
        "python3 render_prompt.py PROMPT p.md | claude --model sonnet "
        "--effort medium --print > /out/plan.md"
    )

    fallback = fullagent.build_fallback_command(rendered, ctx, config)

    assert fallback is not None
    assert "| codex exec --sandbox workspace-write" in fallback
    assert "--model gpt-5.4" in fallback
    assert "-o /out/plan.md" in fallback
    assert fallback.rstrip().endswith("-")


def test_fallback_returns_none_without_recognized_cli(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    assert fullagent.build_fallback_command("python3 run_tests.py /wt", ctx, config) is None


def test_run_stage_capacity_exhaustion_raises_infra_interrupted(
    tmp_path: Path, monkeypatch
):
    ctx = make_context(tmp_path)
    script = tmp_path / "cap.py"
    script.write_text(
        "import sys\nprint('model is at capacity', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["commands"]["planner"] = f"{sys.executable} {shlex.quote(str(script))}"
    monkeypatch.setattr(fullagent.time, "sleep", lambda _seconds: None)

    with pytest.raises(fullagent.InfraInterrupted):
        fullagent.run_stage("planner", ctx, config, required=True)

    # One initial attempt plus one short same-model retry, then stop: no
    # recognizable CLI segment means no cross-CLI fallback is possible.
    log = (ctx.run_dir / "planner.log").read_text()
    assert "# Attempt 2" in log
    assert "# Attempt 3" not in log

    handoff = (ctx.run_dir / "HANDOFF.md").read_text()
    assert "Last stage: `planner`" in handoff
    assert str(ctx.worktree) in handoff

    state = json.loads(ctx.state_file.read_text())
    metrics = state["stage_metrics"]["planner"]
    assert metrics["capacity_errors"] == 2
    assert metrics["fallback_used"] is False


def test_run_stage_switches_executor_after_second_capacity_error(
    tmp_path: Path, monkeypatch
):
    ctx = make_context(tmp_path)
    script = tmp_path / "cap.py"
    script.write_text(
        "import sys\nprint('model is at capacity', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["commands"]["planner"] = f"{sys.executable} {shlex.quote(str(script))}"
    monkeypatch.setattr(fullagent.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        fullagent,
        "build_fallback_command",
        lambda _rendered, _ctx, _config: f"{sys.executable} -c 'print(\"fallback ok\")'",
    )

    result = fullagent.run_stage("planner", ctx, config, required=True)

    assert result.returncode == 0
    assert "fallback ok" in result.stdout
    log = (ctx.run_dir / "planner.log").read_text()
    assert "# Attempt 3" in log

    state = json.loads(ctx.state_file.read_text())
    metrics = state["stage_metrics"]["planner"]
    assert metrics["fallback_used"] is True
    assert metrics["capacity_errors"] == 2


def test_default_config_has_bounded_capacity_budget():
    fallback = fullagent.DEFAULT_CONFIG["fallback"]
    assert fallback["enabled"] is True
    assert fallback["capacity_retry_budget_seconds"] <= 300

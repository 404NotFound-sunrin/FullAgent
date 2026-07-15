"""Tests for the efficiency work described in EFFICIENCY.md.

Covers cost metering (§3.1), review diff hygiene (§3.5), stage model routing
(§3.6), scan repair (§3.9), shard fail-fast scheduling (§3.10), visual
evidence reuse (§3.8), plan inheritance (§3.2), resume (§3.4), state-write
locking (§3.3 prerequisite), the planning cache (§3.11), and budget
enforcement (§3.12). AI CLIs are never invoked; commands are shell stubs.
"""

import json
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import fullagent
import pytest


def make_context(tmp_path: Path, run_id: str = "run") -> fullagent.RunContext:
    control = tmp_path / "control"
    product = tmp_path / "product"
    control.mkdir(exist_ok=True)
    product.mkdir(exist_ok=True)
    if not (product / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=product, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=product, check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=product, check=True
        )
        subprocess.run(
            ["git", "commit", "--allow-empty", "-qm", "initial"], cwd=product, check=True
        )
    ctx = fullagent.build_run_context(
        control, product, {"worktree_dir": "../worktrees"}, run_id, "Test"
    )
    ctx.run_dir.mkdir(parents=True)
    ctx.messages_dir.mkdir()
    ctx.snapshots_dir.mkdir()
    ctx.worktree.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "worktree", "add", "-b", ctx.branch, str(ctx.worktree), "HEAD"],
        cwd=product, check=True, stdout=subprocess.DEVNULL,
    )
    return ctx


def default_config() -> dict:
    return json.loads(json.dumps(fullagent.DEFAULT_CONFIG))


# --- §3.1 cost metering -----------------------------------------------------

def test_parse_token_usage_reads_codex_style_totals():
    usage = fullagent.parse_token_usage("...done\ntokens used: 12,345\n")
    assert usage["tokens_total"] == 12345


def test_parse_token_usage_reads_claude_json_usage():
    text = '{"usage":{"input_tokens":1000,"output_tokens":250},"total_cost_usd":0.0123}'
    usage = fullagent.parse_token_usage(text)
    assert usage["tokens_in"] == 1000
    assert usage["tokens_out"] == 250
    assert usage["cost_usd"] == pytest.approx(0.0123)


def test_stage_cost_metrics_prices_parsed_tokens():
    config = default_config()
    config["pricing"] = {"sonnet": {"input_per_1m": 3.0, "output_per_1m": 15.0}}
    result = subprocess.CompletedProcess(
        "cmd", 0, '{"input_tokens": 1000000, "output_tokens": 100000}', ""
    )
    metrics = fullagent.stage_cost_metrics(
        config, "render | claude --model sonnet --print > /out/plan.md", [("cmd", result)]
    )
    assert metrics["token_source"] == "parsed"
    assert metrics["cost_usd"] == pytest.approx(3.0 + 1.5)


def test_stage_cost_metrics_estimates_when_nothing_parseable(tmp_path: Path):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x" * 4000, encoding="utf-8")
    config = default_config()
    config["pricing"] = {"sonnet": {"input_per_1m": 3.0, "output_per_1m": 15.0}}
    command = f"python3 render.py PROMPT {prompt} | claude --model sonnet --print > /tmp/out.md"
    result = subprocess.CompletedProcess("cmd", 0, "", "")
    metrics = fullagent.stage_cost_metrics(config, command, [("cmd", result)])
    assert metrics["token_source"] == "estimated"
    assert metrics["estimated_tokens_in"] == 1000
    assert "estimated_cost_usd" in metrics
    assert "cost_usd" not in metrics


def test_stage_cost_metrics_ignores_non_ai_stages():
    config = default_config()
    result = subprocess.CompletedProcess("cmd", 0, "ok", "")
    assert fullagent.stage_cost_metrics(config, "python3 run_tests.py /wt", [("c", result)]) == {}


def test_cost_totals_sums_parsed_and_estimated():
    totals = fullagent.cost_totals(
        {
            "planner": {"cost_usd": 0.5, "tokens_in": 100, "tokens_out": 10},
            "implementer": {"estimated_cost_usd": 0.25, "estimated_tokens_in": 50,
                            "estimated_tokens_out": 5},
        }
    )
    assert totals["total_cost_usd"] == pytest.approx(0.75)
    assert totals["total_estimated_cost_usd"] == pytest.approx(0.25)
    assert totals["total_tokens_in"] == 150
    assert totals["total_tokens_out"] == 15


def test_run_stage_records_cost_metrics_in_state(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = default_config()
    config["pricing"] = {"sonnet": {"input_per_1m": 3.0, "output_per_1m": 15.0}}
    # Doubled braces survive command.format(); `| claude` makes the provider
    # detectable while grep (not a real CLI) consumes the pipe.
    config["commands"]["planner"] = (
        "printf '{{\"input_tokens\": 2000, \"output_tokens\": 500}}\\n' "
        "| grep tokens # | claude --model sonnet"
    )
    result = fullagent.run_stage("planner", ctx, config, required=True)
    assert result.returncode == 0
    metrics = json.loads(ctx.state_file.read_text())["stage_metrics"]["planner"]
    assert metrics["tokens_in"] == 2000
    assert metrics["tokens_out"] == 500
    assert metrics["ai_provider"] == "claude"
    state = json.loads(ctx.state_file.read_text())
    assert state["total_tokens_in"] == 2000


# --- §3.5 review diff hygiene -----------------------------------------------

def test_write_diff_produces_hygienic_review_copy(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "app.py").write_text("value = 1\n", encoding="utf-8")
    (ctx.worktree / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": {str(i): {} for i in range(50)}}),
        encoding="utf-8",
    )
    fullagent.write_diff(ctx, config=default_config())

    full = ctx.diff_file.read_text(encoding="utf-8")
    review = (ctx.run_dir / "diff-review.patch").read_text(encoding="utf-8")
    assert "package-lock.json" in full
    assert "lockfileVersion" in full
    assert "lockfileVersion" not in review          # payload excluded
    assert "package-lock.json" in review            # still visible in --stat summary
    assert "value = 1" in review


def test_template_values_expose_review_diff_file(tmp_path: Path):
    ctx = make_context(tmp_path)
    values = fullagent.template_values(ctx, default_config())
    assert shlex.split(values["review_diff_file"]) == [str(ctx.run_dir / "diff-review.patch")]


# --- §3.6 stage model routing -------------------------------------------------

def test_config_for_stage_applies_partial_override():
    config = default_config()
    config["models"]["stage_overrides"] = {"answerer": {"claude": {"effort": "low"}}}
    effective = fullagent.config_for_stage(config, "answerer")
    assert effective["models"]["claude"]["effort"] == "low"
    assert effective["models"]["claude"]["name"] == "sonnet"     # untouched
    assert effective["models"]["codex"]["effort"] == "high"      # untouched
    # Other stages keep the original object (no behavior change).
    assert fullagent.config_for_stage(config, "planner") is config


def test_stage_override_validation_rejects_bad_effort():
    problems = fullagent.stage_override_problems(
        {"answerer": {"claude": {"effort": "turbo"}}}
    )
    assert problems and "turbo" in problems[0]


def test_stage_override_validation_accepts_partial_override():
    assert fullagent.stage_override_problems(
        {"reviewer": {"claude": {"effort": "high"}}}
    ) == []


# --- §3.9 scan repair ---------------------------------------------------------

def test_scan_skips_ignored_dependency_trees(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.ensure_product_gitignore(ctx)
    (ctx.worktree / "node_modules").mkdir()
    (ctx.worktree / "node_modules" / "dep.js").write_text(
        "<<<<<<< conflict inside ignored dir\n", encoding="utf-8"
    )
    (ctx.worktree / "app.py").write_text("value = 1\n", encoding="utf-8")

    assert fullagent.find_conflict_marker_file(ctx.worktree) is None
    assert fullagent.verify_integration_complete(ctx)


def test_scan_still_finds_product_conflicts_and_todos(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "app.py").write_text("<<<<<<< ours\n", encoding="utf-8")
    (ctx.worktree / "wire.py").write_text("# TODO(integration): connect\n", encoding="utf-8")
    conflict, todo = fullagent.scan_integration_seams(ctx.worktree)
    assert conflict is not None and conflict.name == "app.py"
    assert todo is not None and todo.name == "wire.py"
    assert not fullagent.verify_integration_complete(ctx)


# --- §3.10 child scheduler / fail-fast ----------------------------------------

def child_script(tmp_path: Path) -> Path:
    script = tmp_path / "child.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "run_dir = Path(sys.argv[1]); status = sys.argv[2]; delay = float(sys.argv[3])\n"
        "time.sleep(delay)\n"
        "run_dir.mkdir(parents=True, exist_ok=True)\n"
        "(run_dir / 'state.json').write_text(json.dumps({'status': status}))\n",
        encoding="utf-8",
    )
    return script


def scheduler_config() -> dict:
    config = default_config()
    config["child_process_timeout_seconds"] = 60
    return config


def test_scheduler_collects_all_outcomes(tmp_path: Path):
    control = tmp_path / "control"
    (control / "runs").mkdir(parents=True)
    script = child_script(tmp_path)
    specs = [
        fullagent.ChildSpec(
            f"c{i}",
            [sys.executable, str(script), str(control / "runs" / f"c{i}"), "approved", "0"],
            control / f"c{i}.log",
        )
        for i in (1, 2)
    ]
    outcomes, abort = fullagent.run_child_orchestrators(
        control, scheduler_config(), specs, stagger_seconds=0
    )
    assert abort == ""
    assert outcomes["c1"]["status"] == "approved"
    assert outcomes["c2"]["status"] == "approved"


def test_scheduler_fail_fast_kills_running_siblings(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(fullagent, "CHILD_POLL_INTERVAL_SECONDS", 0.1)
    control = tmp_path / "control"
    (control / "runs").mkdir(parents=True)
    script = child_script(tmp_path)
    fast_fail = fullagent.ChildSpec(
        "bad",
        [sys.executable, str(script), str(control / "runs" / "bad"), "tests_failed", "0"],
        control / "bad.log",
    )
    slow_ok = fullagent.ChildSpec(
        "slow",
        [sys.executable, str(script), str(control / "runs" / "slow"), "approved", "30"],
        control / "slow.log",
    )
    outcomes, abort = fullagent.run_child_orchestrators(
        control, scheduler_config(), [fast_fail, slow_ok],
        stagger_seconds=0,
        unrecoverable=fullagent.SHARD_UNRECOVERABLE_STATUSES,
    )
    assert abort == "unrecoverable:bad"
    assert outcomes["bad"]["status"] == "tests_failed"
    assert outcomes["slow"]["status"] == "cancelled"
    assert outcomes["slow"]["finished"] is False


def test_scheduler_does_not_kill_review_rejected_siblings(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(fullagent, "CHILD_POLL_INTERVAL_SECONDS", 0.1)
    control = tmp_path / "control"
    (control / "runs").mkdir(parents=True)
    script = child_script(tmp_path)
    rejected = fullagent.ChildSpec(
        "rej",
        [sys.executable, str(script), str(control / "runs" / "rej"), "review_rejected", "0"],
        control / "rej.log",
    )
    ok = fullagent.ChildSpec(
        "ok",
        [sys.executable, str(script), str(control / "runs" / "ok"), "approved", "0.5"],
        control / "ok.log",
    )
    outcomes, abort = fullagent.run_child_orchestrators(
        control, scheduler_config(), [rejected, ok],
        stagger_seconds=0,
        unrecoverable=fullagent.SHARD_UNRECOVERABLE_STATUSES,
    )
    assert abort == ""
    assert outcomes["ok"]["status"] == "approved"


def test_scheduler_respects_max_concurrent(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(fullagent, "CHILD_POLL_INTERVAL_SECONDS", 0.05)
    control = tmp_path / "control"
    (control / "runs").mkdir(parents=True)
    marker_script = tmp_path / "marker.py"
    marker_script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "run_dir = Path(sys.argv[1])\n"
        "running = run_dir.parent / 'running.count'\n"
        "peak = run_dir.parent / 'peak.count'\n"
        "def bump(path, delta):\n"
        "    value = int(path.read_text()) if path.exists() else 0\n"
        "    path.write_text(str(value + delta)); return value + delta\n"
        "now = bump(running, 1)\n"
        "if not peak.exists() or int(peak.read_text()) < now: peak.write_text(str(now))\n"
        "time.sleep(0.4)\n"
        "bump(running, -1)\n"
        "run_dir.mkdir(parents=True, exist_ok=True)\n"
        "(run_dir / 'state.json').write_text(json.dumps({'status': 'approved'}))\n",
        encoding="utf-8",
    )
    specs = [
        fullagent.ChildSpec(
            f"c{i}",
            [sys.executable, str(marker_script), str(control / "runs" / f"c{i}")],
            control / f"c{i}.log",
        )
        for i in range(1, 4)
    ]
    outcomes, _ = fullagent.run_child_orchestrators(
        control, scheduler_config(), specs, max_concurrent=1, stagger_seconds=0
    )
    assert all(outcome["status"] == "approved" for outcome in outcomes.values())
    assert int((control / "runs" / "peak.count").read_text()) == 1


# --- §3.8 visual evidence reuse -----------------------------------------------

def test_frontend_fingerprint_ignores_backend_changes(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>v1</main>\n", encoding="utf-8")
    first = fullagent.frontend_fingerprint(ctx)
    (ctx.worktree / "api.py").write_text("value = 1\n", encoding="utf-8")
    assert fullagent.frontend_fingerprint(ctx) == first
    (ctx.worktree / "index.html").write_text("<main>v2</main>\n", encoding="utf-8")
    assert fullagent.frontend_fingerprint(ctx) != first


def test_visual_gate_reuses_passing_evidence_for_backend_only_round(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>Product</main>\n", encoding="utf-8")
    config = default_config()
    config["codex_quality"]["reuse_visual_evidence"] = True
    (ctx.run_dir / "visual_report.md").write_text("VISUAL_APPROVED\n", encoding="utf-8")
    fullagent.update_state(
        ctx, "running", "visual_verifier",
        {
            "visual_gate_passed": True,
            "visual_frontend_fingerprint": fullagent.frontend_fingerprint(ctx),
        },
    )
    # Backend-only change since the passing audit; no visual command needed.
    (ctx.worktree / "api.py").write_text("value = 2\n", encoding="utf-8")

    assert fullagent.run_visual_verifier(ctx, config)
    assert fullagent.read_state_value(ctx, "visual_evidence_reused", False)


def test_visual_gate_does_not_reuse_after_frontend_change(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>v1</main>\n", encoding="utf-8")
    config = default_config()
    config["codex_quality"]["reuse_visual_evidence"] = True
    (ctx.run_dir / "visual_report.md").write_text("VISUAL_APPROVED\n", encoding="utf-8")
    fullagent.update_state(
        ctx, "running", "visual_verifier",
        {
            "visual_gate_passed": True,
            "visual_frontend_fingerprint": fullagent.frontend_fingerprint(ctx),
        },
    )
    (ctx.worktree / "index.html").write_text("<main>v2</main>\n", encoding="utf-8")

    # Frontend changed: reuse must be refused; without a visual command the
    # gate then fails closed, proving the browser audit would be required.
    assert not fullagent.run_visual_verifier(ctx, config)


def test_visual_gate_reuse_is_opt_in(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>v1</main>\n", encoding="utf-8")
    config = default_config()
    (ctx.run_dir / "visual_report.md").write_text("VISUAL_APPROVED\n", encoding="utf-8")
    fullagent.update_state(
        ctx, "running", "visual_verifier",
        {
            "visual_gate_passed": True,
            "visual_frontend_fingerprint": fullagent.frontend_fingerprint(ctx),
        },
    )
    assert not fullagent.run_visual_verifier(ctx, config)


# --- §3.2 plan inheritance ------------------------------------------------------

def test_import_inherited_plan_copies_parent_artifacts(tmp_path: Path):
    parent = make_context(tmp_path, run_id="parent")
    parent.architecture_file.write_text("# Architecture\nmodules\n", encoding="utf-8")
    child = fullagent.build_run_context(
        parent.control_repo, parent.repo, {"worktree_dir": "../worktrees"},
        "child", "Child",
    )
    child.run_dir.mkdir(parents=True)
    child.messages_dir.mkdir()
    fullagent.write_task(child, "shard spec body")

    fullagent.import_inherited_plan(child, "parent")

    assert "modules" in child.architecture_file.read_text(encoding="utf-8")
    plan = child.plan_file.read_text(encoding="utf-8")
    assert "inherit" in plan.lower()
    assert "shard spec body" in plan


def test_import_inherited_plan_requires_parent_architecture(tmp_path: Path):
    parent = make_context(tmp_path, run_id="parent2")
    child = fullagent.build_run_context(
        parent.control_repo, parent.repo, {"worktree_dir": "../worktrees"},
        "child2", "Child",
    )
    child.run_dir.mkdir(parents=True)
    child.messages_dir.mkdir()
    fullagent.write_task(child, "spec")
    with pytest.raises(SystemExit, match="architecture"):
        fullagent.import_inherited_plan(child, "parent2")


# --- §3.4 resume -----------------------------------------------------------------

def test_mark_stage_complete_accumulates(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.update_state(ctx, "running", "planner")
    fullagent.mark_stage_complete(ctx, "planner")
    fullagent.mark_stage_complete(ctx, "architect")
    fullagent.mark_stage_complete(ctx, "planner")  # idempotent
    state = json.loads(ctx.state_file.read_text())
    assert state["completed_stages"] == ["planner", "architect"]


def test_execute_pipeline_skips_completed_planning_stages(tmp_path: Path, monkeypatch):
    ctx = make_context(tmp_path)
    fullagent.update_state(ctx, "running", "implementer")
    ctx.plan_file.write_text("plan", encoding="utf-8")
    ctx.architecture_file.write_text("arch", encoding="utf-8")
    (ctx.worktree / "app.py").write_text("value = 1\n", encoding="utf-8")

    executed = []
    monkeypatch.setattr(
        fullagent, "run_stage",
        lambda name, *_args, **_kwargs: executed.append(name)
        or subprocess.CompletedProcess(name, 0, "", ""),
    )
    monkeypatch.setattr(
        fullagent, "run_stage_with_answers",
        lambda name, *_args, **_kwargs: executed.append(name)
        or subprocess.CompletedProcess(name, 0, "", ""),
    )
    monkeypatch.setattr(fullagent, "run_tests_with_fixes", lambda *_a, **_k: True)
    monkeypatch.setattr(fullagent, "run_quality_gates_with_fixes", lambda *_a, **_k: True)
    monkeypatch.setattr(fullagent, "run_review_loop", lambda *_a, **_k: True)
    monkeypatch.setattr(fullagent, "snapshot_worktree", lambda *_a, **_k: None)
    monkeypatch.setattr(fullagent, "finish", lambda _ctx, status, *_a, **_k: 0 if status == "approved" else 1)

    args = type("Args", (), {
        "dry_run": False, "fast": False, "commit": False, "pr": False,
        "inherit_plan": None, "cleanup_worktree": False,
    })()
    completed = {"brainstormer", "planner", "architect", "test_writer", "implementer"}
    exit_code = fullagent.execute_pipeline(ctx, default_config(), args, completed)

    assert exit_code == 0
    for skipped in ("brainstormer", "planner", "architect", "test_writer", "implementer"):
        assert skipped not in executed


def test_resume_requires_existing_run(tmp_path: Path, monkeypatch):
    control = tmp_path / "control"
    control.mkdir()
    args = type("Args", (), {"resume": "no-such-run"})()
    with pytest.raises(SystemExit, match="state.json"):
        fullagent.resume_run(control, default_config(), args)


def test_resume_refuses_approved_run(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.update_state(ctx, "approved", "done")
    args = type("Args", (), {"resume": ctx.run_id})()
    with pytest.raises(SystemExit, match="approved"):
        fullagent.resume_run(ctx.control_repo, default_config(), args)


# --- §3.3 prerequisite: state lock / atomic writes --------------------------------

def test_concurrent_state_updates_never_corrupt_state(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.update_state(ctx, "running", "task")

    def writer(index: int) -> None:
        for round_number in range(20):
            fullagent.update_state(
                ctx, "running", f"stage-{index}", {f"key_{index}_{round_number}": True}
            )
            fullagent.record_stage_metrics(
                ctx, f"stage-{index}", {"duration_seconds": round_number}
            )

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    state = json.loads(ctx.state_file.read_text())  # would raise if corrupted
    assert all(f"stage-{i}" in state["stage_metrics"] for i in range(4))


def test_concurrent_messages_get_unique_files(tmp_path: Path):
    ctx = make_context(tmp_path)

    def writer(index: int) -> None:
        for round_number in range(10):
            fullagent.add_message(ctx, f"s{index}", "Role", f"t{round_number}", "body")

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(list(ctx.messages_dir.glob("*.md"))) == 40


# --- §3.11 planning cache ----------------------------------------------------------

def cache_config() -> dict:
    config = default_config()
    config["cache"]["enabled"] = True
    return config


def test_cache_second_run_skips_execution(tmp_path: Path):
    config = cache_config()
    counter = tmp_path / "calls.txt"
    command = (
        f"python3 -c \"from pathlib import Path; p = Path({str(counter)!r}); "
        "p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\" "
        "&& printf '# Plan\\ndo the thing\\n' > {plan_file}"
    )
    config["commands"]["planner"] = command

    first = make_context(tmp_path, run_id="one")
    fullagent.write_task(first, "same brief")
    fullagent.run_stage("planner", first, config, required=True)
    assert counter.read_text() == "1"
    assert (first.control_repo / ".fullagent_cache" / "planner").exists()

    second = fullagent.build_run_context(
        first.control_repo, first.repo, {"worktree_dir": "../worktrees"}, "two", "Test"
    )
    second.run_dir.mkdir(parents=True)
    second.messages_dir.mkdir()
    second = fullagent.replace(second, worktree=first.worktree)
    fullagent.write_task(second, "same brief")
    fullagent.run_stage("planner", second, config, required=True)

    assert counter.read_text() == "1"  # command did not run again
    assert second.plan_file.read_text() == first.plan_file.read_text()
    metrics = json.loads(second.state_file.read_text())["stage_metrics"]["planner"]
    assert metrics["cached"] is True
    assert metrics["cost_usd"] == 0.0


def test_cache_misses_on_different_task(tmp_path: Path):
    config = cache_config()
    counter = tmp_path / "calls.txt"
    # {task_file} appears as a command token, so its *content* is part of the
    # cache key — exactly how real planner commands reference their inputs.
    command = (
        f"python3 -c \"from pathlib import Path; p = Path({str(counter)!r}); "
        "p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\" "
        "&& test -f {task_file} && printf '# Plan\\n' > {plan_file}"
    )
    config["commands"]["planner"] = command

    first = make_context(tmp_path, run_id="one")
    fullagent.write_task(first, "brief A")
    fullagent.run_stage("planner", first, config, required=True)

    second = fullagent.build_run_context(
        first.control_repo, first.repo, {"worktree_dir": "../worktrees"}, "two", "Test"
    )
    second.run_dir.mkdir(parents=True)
    second.messages_dir.mkdir()
    second = fullagent.replace(second, worktree=first.worktree)
    fullagent.write_task(second, "brief B")
    fullagent.run_stage("planner", second, config, required=True)

    assert counter.read_text() == "2"


def test_cache_never_applies_to_worktree_stages():
    config = cache_config()
    config["cache"]["cacheable_stages"] = ["implementer"]  # hostile config
    assert not fullagent.stage_cache_enabled("implementer", config)


def test_cache_disabled_by_default():
    assert not fullagent.stage_cache_enabled("planner", default_config())


# --- §3.12 budget -------------------------------------------------------------------

def test_enforce_budget_raises_after_limit(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.record_stage_metrics(ctx, "planner", {"cost_usd": 3.0})
    config = default_config()
    config["budget"]["max_cost_usd"] = 2.5
    with pytest.raises(fullagent.BudgetExceeded):
        fullagent.enforce_budget(ctx, config, "architect")


def test_enforce_budget_allows_under_limit(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.record_stage_metrics(ctx, "planner", {"cost_usd": 1.0})
    config = default_config()
    config["budget"]["max_cost_usd"] = 2.5
    fullagent.enforce_budget(ctx, config, "architect")  # no raise


def test_budget_exhaustion_preserves_run_for_resume(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.record_stage_metrics(ctx, "planner", {"cost_usd": 9.0})
    config = default_config()
    config["budget"]["max_cost_usd"] = 5.0
    config["commands"]["planner"] = "true"

    args = type("Args", (), {
        "dry_run": False, "fast": True, "commit": False, "pr": False,
        "inherit_plan": None, "cleanup_worktree": False,
    })()
    exit_code = fullagent.run_pipeline_guarded(ctx, config, args, completed=set())

    assert exit_code == 1
    state = json.loads(ctx.state_file.read_text())
    assert state["status"] == "budget_exhausted"


def test_run_cost_summary_includes_children(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.record_stage_metrics(ctx, "judge", {"cost_usd": 0.1})
    fullagent.update_state(ctx, "running", "arena", {"arena_children": ["run-c1"]})
    child_dir = ctx.control_repo / "runs" / "run-c1"
    child_dir.mkdir(parents=True)
    (child_dir / "state.json").write_text(
        json.dumps({"stage_metrics": {"implementer": {"cost_usd": 2.0}}}),
        encoding="utf-8",
    )
    totals = fullagent.run_cost_summary(ctx.run_dir)
    assert totals["total_cost_usd"] == pytest.approx(2.1)


# --- extras -----------------------------------------------------------------------

def test_snapshot_dedup_skips_identical_snapshots(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "app.py").write_text("value = 1\n", encoding="utf-8")
    fullagent.snapshot_worktree(ctx, "first")
    count_after_first = len(list(ctx.snapshots_dir.glob("*.patch")))
    fullagent.snapshot_worktree(ctx, "second-identical")
    assert len(list(ctx.snapshots_dir.glob("*.patch"))) == count_after_first
    (ctx.worktree / "app.py").write_text("value = 2\n", encoding="utf-8")
    fullagent.snapshot_worktree(ctx, "third-changed")
    assert len(list(ctx.snapshots_dir.glob("*.patch"))) == count_after_first + 1


def test_synthesis_plan_section_is_parsed():
    text = "comparison\n\nWINNER: run-c1\n\n## Synthesis Plan\n1. take tests from run-c2\n"
    match = fullagent.SYNTHESIS_SECTION.search(text)
    assert match is not None
    assert "run-c2" in match.group(1)


def test_synthesis_skipped_without_synthesizer_command(tmp_path: Path):
    ctx = make_context(tmp_path)
    winner = {"run_id": "w", "status": "approved", "worktree": "", "diff": ""}
    result = fullagent.run_arena_synthesis(
        ctx, ctx.repo, default_config(), "arena", winner, [winner],
        "WINNER: w\n\n## Synthesis Plan\n1. adopt x\n",
    )
    assert result is None


def test_new_flags_do_not_change_default_behavior():
    # Smoke: defaults documented as opt-in stay off in DEFAULT_CONFIG.
    assert fullagent.DEFAULT_CONFIG["cache"]["enabled"] is False
    assert fullagent.DEFAULT_CONFIG["budget"]["max_cost_usd"] == 0
    assert fullagent.DEFAULT_CONFIG["parallel_verification"] is False
    assert fullagent.DEFAULT_CONFIG["codex_quality"]["reuse_visual_evidence"] is False
    assert fullagent.DEFAULT_CONFIG["pricing"] == {}


# --- E2E demo scenario: budget stop -> resume skips completed stages ---------------

import shutil

ROOT = Path(__file__).parents[1]


def test_e2e_shard_children_inherit_plan(tmp_path: Path):
    """Shard children must reuse the parent's architecture (no planner or
    architect run in any child) and the integrated result must pass gates."""
    control = tmp_path / "control"
    product = tmp_path / "product"
    control.mkdir()
    product.mkdir()
    shutil.copy2(ROOT / "fullagent.py", control / "fullagent.py")
    shutil.copy2(ROOT / ".gitignore", control / ".gitignore")
    shutil.copytree(ROOT / "prompts", control / "prompts")
    shutil.copytree(ROOT / "scripts", control / "scripts")
    planner_count = control / "planner-count.txt"
    architect_count = control / "architect-count.txt"
    config = {
        "worktree_dir": "../worktrees",
        "max_fix_attempts": 0,
        "max_review_attempts": 0,
        "commands": {
            "planner": (
                f"echo run >> {planner_count}; "
                "printf '# Plan\\nImplement.\\n' > {plan_file}"
            ),
            "architect": (
                f"echo run >> {architect_count}; "
                "printf '# Architecture\\nmodules a and b.\\n' > {architecture_file}"
            ),
            "splitter": (
                "printf '## Shard 1: module a\\nCreate module a.\\n\\n"
                "## Shard 2: module b\\nCreate module b.\\n' > {shards_file}"
            ),
            "answerer": "printf 'A: proceed\\n' > {answers_file}",
            "test_writer": "true",
            "implementer": (
                "printf 'value = 1\\n' > mod_{run_id}.py; "
                "printf 'def test_ok(): assert True\\n' > test_app.py"
            ),
            "tester": "python3 {control_repo}/scripts/run_tests.py {worktree}",
            "fixer": "true",
            "reviewer": "printf 'Review complete.\\n\\nAPPROVED\\n' > {review_file}",
            "review_fixer": "true",
            "merge_fixer": "true",
            "integrator": "true",
        },
    }
    (control / "fullagent.json").write_text(json.dumps(config))
    for repo in (control, product):
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "E2E"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "e2e@x"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(
            ["git", "commit", "--allow-empty", "-qm", "initial"], cwd=repo, check=True
        )
    # Shard children run `git commit` in their worktrees; give the product
    # repo an identity the worktrees inherit.
    result = subprocess.run(
        [
            "python3", "fullagent.py", "build modules", "--target-repo", str(product),
            "--shards", "2",
        ],
        cwd=control, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=180,
    )
    parent_state = next(
        state
        for state in (
            json.loads(path.read_text())
            for path in sorted((control / "runs").glob("*/state.json"))
        )
        if "shard_children" in state
    )
    assert result.returncode == 0, result.stdout
    assert parent_state["status"] == "approved"
    # Architect ran exactly once (in the parent); planner never ran.
    assert architect_count.read_text().count("run") == 1
    assert not planner_count.exists()
    # Children recorded the inherited stages as complete.
    for child_id in parent_state["shard_children"]:
        child_state = json.loads(
            (control / "runs" / child_id / "state.json").read_text()
        )
        assert "planner" in child_state["completed_stages"]
        assert "architect" in child_state["completed_stages"]


def test_e2e_budget_exhaustion_then_resume(tmp_path: Path):
    control = tmp_path / "control"
    product = tmp_path / "product"
    control.mkdir()
    product.mkdir()
    shutil.copy2(ROOT / "fullagent.py", control / "fullagent.py")
    shutil.copy2(ROOT / ".gitignore", control / ".gitignore")
    shutil.copytree(ROOT / "prompts", control / "prompts")
    shutil.copytree(ROOT / "scripts", control / "scripts")
    planner_count = control / "planner-count.txt"
    architect_count = control / "architect-count.txt"
    config = {
        "worktree_dir": "../worktrees",
        "max_fix_attempts": 0,
        "max_review_attempts": 0,
        # sonnet input at $3/1M; the fake planner reports 1M input tokens, so
        # the recorded planner cost is $3.00.
        "pricing": {"sonnet": {"input_per_1m": 3.0, "output_per_1m": 15.0}},
        "commands": {
            "planner": (
                f"echo run >> {planner_count}; "
                "printf '# Plan\\nImplement.\\n' > {plan_file}; "
                "printf '{{\"input_tokens\": 1000000, \"output_tokens\": 0}}\\n' # | claude"
            ),
            "architect": (
                f"echo run >> {architect_count}; "
                "printf '# Architecture\\napp.py and tests.\\n' > {architecture_file}"
            ),
            "answerer": "printf 'A: proceed\\n' > {answers_file}",
            "test_writer": "true",
            "implementer": (
                "printf 'value = 1\\n' > app.py; "
                "printf 'def test_ok(): assert True\\n' > test_app.py"
            ),
            "tester": "python3 {control_repo}/scripts/run_tests.py {worktree}",
            "fixer": "true",
            "reviewer": "printf 'Review complete.\\n\\nAPPROVED\\n' > {review_file}",
            "review_fixer": "true",
        },
    }
    (control / "fullagent.json").write_text(json.dumps(config))
    for repo in (control, product):
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "E2E"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "e2e@x"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(
            ["git", "commit", "--allow-empty", "-qm", "initial"], cwd=repo, check=True
        )

    # Run 1: the $2.50 budget is spent by the $3.00 planner, so the run stops
    # before the architect and is preserved.
    first = subprocess.run(
        [
            "python3", "fullagent.py", "build product", "--target-repo", str(product),
            "--fast", "--run-id", "demo", "--budget", "2.5",
        ],
        cwd=control, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=60,
    )
    state = json.loads((control / "runs" / "demo" / "state.json").read_text())
    assert first.returncode == 1, first.stdout
    assert state["status"] == "budget_exhausted"
    assert state["completed_stages"] == ["planner"]
    assert state["stage_metrics"]["planner"]["cost_usd"] == pytest.approx(3.0)
    assert state["total_cost_usd"] == pytest.approx(3.0)
    assert planner_count.read_text().count("run") == 1
    assert not architect_count.exists()

    # Run 2: resume with a bigger budget; the planner must not run again and
    # the pipeline must finish approved.
    second = subprocess.run(
        ["python3", "fullagent.py", "--resume", "demo", "--budget", "100"],
        cwd=control, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=60,
    )
    state = json.loads((control / "runs" / "demo" / "state.json").read_text())
    assert second.returncode == 0, second.stdout
    assert state["status"] == "approved"
    assert int(state["resume_count"]) == 1
    assert planner_count.read_text().count("run") == 1   # skipped on resume
    assert architect_count.read_text().count("run") == 1
    assert "implementer" in state["completed_stages"]

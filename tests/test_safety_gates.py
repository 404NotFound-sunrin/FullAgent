import subprocess
import sys
import shlex
import json
from argparse import Namespace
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


def test_approval_requires_standalone_line():
    pattern = fullagent.DEFAULT_CONFIG["approval_pattern"]
    assert not fullagent.re.search(pattern, "This is not approved.")
    assert not fullagent.re.search(pattern, "APPROVED with conditions.")
    assert fullagent.re.search(pattern, "Review complete.\n\nAPPROVED\n")


def test_empty_implementation_is_rejected(tmp_path: Path):
    ctx = make_context(tmp_path)
    assert not fullagent.verify_meaningful_implementation(ctx)


def test_product_source_is_meaningful(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "app.py").write_text("print('ok')\n")
    assert fullagent.verify_meaningful_implementation(ctx)


def test_integration_placeholders_are_rejected(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "app.py").write_text("# TODO(integration): wire router\n")
    assert not fullagent.verify_integration_complete(ctx)


def test_product_gitignore_excludes_generated_artifacts(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.ensure_product_gitignore(ctx)
    (ctx.worktree / "node_modules").mkdir()
    (ctx.worktree / "node_modules" / "generated.js").write_text("generated")
    (ctx.worktree / "app.py").write_text("print('ok')\n")

    assert "node_modules/" in (ctx.worktree / ".gitignore").read_text()
    assert "node_modules/generated.js" not in fullagent.changed_files(ctx)


def test_test_runner_fails_when_no_tests_exist(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "run_tests.py"
    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert result.returncode == 2
    assert "FULLAGENT_TESTS_MISSING" in result.stderr


def test_quality_gate_rejects_unresolved_merge_markers(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "run_quality_gates.py"
    (tmp_path / "app.py").write_text(
        "<<<<<<< ours\nvalue = 1\n=======\nvalue = 2\n>>>>>>> theirs\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 1
    assert "unresolved merge marker" in result.stderr


def test_quality_gate_rejects_invalid_package_manifest(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "run_quality_gates.py"
    (tmp_path / "package.json").write_text('{"scripts":', encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 1
    assert "invalid package manifest" in result.stderr


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        (".env", "DATABASE_URL=postgres://prod\n", "sensitive configuration file"),
        ("deploy.pem", "-----BEGIN PRIVATE KEY-----\nsecret\n", "private key material"),
    ],
)
def test_quality_gate_rejects_secret_material(
    tmp_path: Path, filename: str, content: str, message: str
):
    script = Path(__file__).parents[1] / "scripts" / "run_quality_gates.py"
    (tmp_path / filename).write_text(content, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 1
    assert message in result.stderr


def test_quality_gate_does_not_follow_symlinks_outside_product(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "run_quality_gates.py"
    outside = tmp_path.parent / "outside.pem"
    outside.write_text("-----BEGIN PRIVATE KEY-----\nsecret\n", encoding="utf-8")
    (tmp_path / "linked.pem").symlink_to(outside)

    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 0


def test_quality_gate_compiles_python_products(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "run_quality_gates.py"
    (tmp_path / "app.py").write_text("answer = 42\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 0
    assert "FULLAGENT_QUALITY_PASSED" in result.stdout


def test_frontend_visual_gate_fails_closed_without_auditor(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>Product</main>\n", encoding="utf-8")
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))

    assert not fullagent.run_visual_verifier(ctx, config)
    assert fullagent.read_state_value(ctx, "visual_gate_required", False)
    assert not fullagent.read_state_value(ctx, "visual_gate_passed", True)


def test_frontend_visual_gate_accepts_exact_auditor_evidence(tmp_path: Path):
    ctx = make_context(tmp_path)
    (ctx.worktree / "index.html").write_text("<main>Product</main>\n", encoding="utf-8")
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    screenshots = ctx.run_dir / "visual_screenshots"
    desktop = screenshots / "desktop.png"
    mobile = screenshots / "mobile.png"
    screenshots.mkdir()
    desktop.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 1024)
    mobile.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 1024)
    fingerprint = fullagent.revision_fingerprint(ctx)
    config["commands"]["visual_verifier"] = (
        "printf '## Revision\\n- Fingerprint: {revision_fingerprint}\\n"
        "## Runtime\\nURL: http://127.0.0.1\\n"
        "## Desktop Evidence\\n- Screenshot: " + str(desktop) + "\\n"
        "## Mobile Evidence\\n- Screenshot: " + str(mobile) + "\\n"
        "## State Coverage\\nsuccess\\n"
        "## Accessibility And Motion\\nkeyboard checked\\n"
        "## Console And Network\\nnone\\n\\nVISUAL_APPROVED\\n' > {visual_report_file}"
    )

    assert fullagent.run_visual_verifier(ctx, config)
    assert fullagent.read_state_value(ctx, "visual_gate_passed", False)
    assert fingerprint in (ctx.run_dir / "visual_report.md").read_text()


def test_visual_evidence_rejects_stale_revision_fingerprint(tmp_path: Path):
    ctx = make_context(tmp_path)
    screenshots = ctx.run_dir / "visual_screenshots"
    screenshots.mkdir()
    for name in ("desktop.png", "mobile.png"):
        (screenshots / name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 1024)
    report = "\n".join([
        "## Revision", "- Fingerprint: " + "0" * 64, "## Runtime",
        "## Desktop Evidence", f"- Screenshot: {screenshots / 'desktop.png'}",
        "## Mobile Evidence", f"- Screenshot: {screenshots / 'mobile.png'}",
        "## State Coverage", "## Accessibility And Motion",
        "## Console And Network",
    ])

    assert not fullagent.validate_visual_evidence(
        report, screenshots, fullagent.revision_fingerprint(ctx)
    )


def test_independent_codex_review_requires_exact_clear_token(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["codex_quality"]["independent_review"] = True
    config["commands"]["codex_reviewer"] = (
        "printf 'No blocking findings.\\n\\nCODEX_REVIEW_CLEAR\\n' > {codex_review_file}"
    )

    assert fullagent.run_codex_reviewer(ctx, config)
    assert fullagent.read_state_value(ctx, "codex_review_clear", False)


def test_independent_codex_review_blocks_ambiguous_output(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["codex_quality"]["independent_review"] = True
    config["commands"]["codex_reviewer"] = (
        "printf 'Looks mostly clear with one concern.\\n' > {codex_review_file}"
    )

    assert not fullagent.run_codex_reviewer(ctx, config)


def test_review_loop_refreshes_visual_evidence_on_every_revision(tmp_path: Path, monkeypatch):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["max_review_attempts"] = 1
    calls = []

    monkeypatch.setattr(fullagent, "write_diff", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        fullagent, "run_visual_verifier",
        lambda *_args, **_kwargs: calls.append("visual") or len(calls) > 1,
    )
    monkeypatch.setattr(fullagent, "run_codex_reviewer", lambda *_args, **_kwargs: True)
    approvals = iter((False, True))
    monkeypatch.setattr(fullagent, "run_reviewer", lambda *_args, **_kwargs: next(approvals))
    monkeypatch.setattr(fullagent, "run_stage_with_answers", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(fullagent, "snapshot_worktree", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(fullagent, "run_tests_with_fixes", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(fullagent, "run_quality_gates_with_fixes", lambda *_args, **_kwargs: True)

    assert fullagent.run_review_loop(ctx, config)
    assert calls == ["visual", "visual"]


def test_completion_blockers_explain_review_gate_failures(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.update_state(
        ctx, "running", "reviewer",
        {
            "visual_gate_required": True,
            "visual_gate_passed": False,
            "codex_review_required": True,
            "codex_review_clear": False,
        },
    )

    blockers = fullagent.completion_blockers(ctx, "review_rejected")

    assert any("Visual browser" in blocker for blocker in blockers)
    assert any("Independent Codex" in blocker for blocker in blockers)


def test_image_design_attachment_is_referenced_without_text_decoding(tmp_path: Path):
    image = tmp_path / "design.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    section = "\n".join(fullagent.format_task_attachment("Design Notes", image))

    assert "Image attachment path" in section
    assert f"`{image.resolve()}`" in section
    assert "Codex visual input" in section


def test_codex_image_args_extracts_quoted_image_paths(tmp_path: Path):
    ctx = make_context(tmp_path)
    image = tmp_path / "design mock.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    fullagent.write_task(ctx, f"Use this design: `{image.resolve()}`")

    args = fullagent.codex_image_args(ctx)

    assert shlex.split(args) == ["--image", str(image.resolve())]


def test_template_values_can_disable_codex_image_inputs(tmp_path: Path):
    ctx = make_context(tmp_path)
    image = tmp_path / "design.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    fullagent.write_task(ctx, f"Use this design: `{image.resolve()}`")

    values = fullagent.template_values(
        ctx, {"codex_quality": {"enabled": True, "use_image_inputs": False}}
    )

    assert values["codex_image_args"] == ""


def test_template_values_use_selected_models(tmp_path: Path):
    ctx = make_context(tmp_path)
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["models"]["claude"] = {"name": "opus", "effort": "high"}
    config["models"]["codex"] = {"name": "gpt-5.4", "effort": "xhigh"}

    values = fullagent.template_values(ctx, config)

    assert shlex.split(values["claude_model"]) == ["opus"]
    assert shlex.split(values["claude_effort"]) == ["high"]
    assert shlex.split(values["codex_model"]) == ["gpt-5.4"]
    assert shlex.split(values["codex_effort"]) == ["xhigh"]


def test_model_overrides_reject_command_injection():
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    args = Namespace(
        claude_model="sonnet; rm -rf /",
        claude_effort=None,
        codex_model=None,
        codex_effort=None,
    )

    with pytest.raises(SystemExit, match="Invalid --claude-model"):
        fullagent.apply_model_overrides(config, args)


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [(124, ""), (1, "HTTP 503 Service Unavailable"), (1, "connection reset")],
)
def test_transient_stage_failures_are_classified(returncode: int, stderr: str):
    result = subprocess.CompletedProcess("agent", returncode, "", stderr)
    assert fullagent.is_transient_stage_failure(result)


def test_run_stage_retries_transient_failure_and_preserves_attempt_logs(
    tmp_path: Path, monkeypatch
):
    ctx = make_context(tmp_path)
    counter = tmp_path / "attempts.txt"
    script = tmp_path / "flaky.py"
    script.write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "count = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(count))\n"
        "if count == 1:\n"
        "    raise SystemExit('HTTP 503 Service Unavailable')\n",
        encoding="utf-8",
    )
    config = json.loads(json.dumps(fullagent.DEFAULT_CONFIG))
    config["max_stage_retries"] = 1
    config["commands"]["planner"] = f"{sys.executable} {shlex.quote(str(script))}"
    monkeypatch.setattr(fullagent.time, "sleep", lambda _seconds: None)

    result = fullagent.run_stage("planner", ctx, config, required=True)

    assert result.returncode == 0
    assert counter.read_text() == "2"
    log = (ctx.run_dir / "planner.log").read_text()
    assert "# Attempt 1" in log
    assert "# Attempt 2" in log


def test_normal_stage_failure_is_not_retried():
    result = subprocess.CompletedProcess("agent", 1, "", "syntax error in product code")
    assert not fullagent.is_transient_stage_failure(result)


def test_render_prompt_supports_short_literal_values(tmp_path: Path):
    script = Path(__file__).parents[1] / "scripts" / "render_prompt.py"
    prompt = tmp_path / "prompt.md"
    prompt.write_text("instructions", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable, str(script), "PROMPT", str(prompt),
            "REVISION_FINGERPRINT", "literal:" + "a" * 64,
        ],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    assert result.returncode == 0
    assert "PROMPT:\ninstructions" in result.stdout
    assert "REVISION_FINGERPRINT:\n" + "a" * 64 in result.stdout


def test_write_codex_agents_md_preserves_existing_content(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.write_task(ctx, "Build a polished React UI")
    agents = ctx.worktree / "AGENTS.md"
    agents.write_text("# Product Rules\n\nKeep domain naming stable.\n", encoding="utf-8")

    fullagent.write_codex_agents_md(ctx, fullagent.DEFAULT_CONFIG)
    fullagent.write_codex_agents_md(ctx, fullagent.DEFAULT_CONFIG)
    text = agents.read_text(encoding="utf-8")

    assert "# Product Rules" in text
    assert text.count(fullagent.FULLAGENT_AGENTS_START) == 1
    assert "Goal Contract" in text
    assert "`fullagent-product-quality`" in text
    assert "`stop-slop`" in text


def test_strip_codex_agents_md_removes_only_managed_block(tmp_path: Path):
    ctx = make_context(tmp_path)
    fullagent.write_task(ctx, "Build a polished React UI")
    agents = ctx.worktree / "AGENTS.md"
    agents.write_text("# Product Rules\n\nKeep domain naming stable.\n", encoding="utf-8")
    fullagent.write_codex_agents_md(ctx, fullagent.DEFAULT_CONFIG)

    fullagent.strip_codex_agents_md(ctx.worktree)
    text = agents.read_text(encoding="utf-8")

    assert "# Product Rules" in text
    assert fullagent.FULLAGENT_AGENTS_START not in text

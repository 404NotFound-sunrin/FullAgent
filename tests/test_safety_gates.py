import subprocess
import sys
import shlex
import json
from pathlib import Path

import fullagent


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
    config["commands"]["visual_verifier"] = (
        "printf '## Runtime\\nURL: http://127.0.0.1\\n"
        "## Desktop Evidence\\n- Screenshot: " + str(desktop) + "\\n"
        "## Mobile Evidence\\n- Screenshot: " + str(mobile) + "\\n"
        "## State Coverage\\nsuccess\\n"
        "## Accessibility And Motion\\nkeyboard checked\\n"
        "## Console And Network\\nnone\\n\\nVISUAL_APPROVED\\n' > {visual_report_file}"
    )

    assert fullagent.run_visual_verifier(ctx, config)
    assert fullagent.read_state_value(ctx, "visual_gate_passed", False)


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

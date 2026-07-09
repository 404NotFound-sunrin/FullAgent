import subprocess
import sys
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

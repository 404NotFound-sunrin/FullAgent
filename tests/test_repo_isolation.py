import argparse
import json
import subprocess
from pathlib import Path

import pytest

import fullagent


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=FullAgent Test",
            "-c",
            "user.email=fullagent-test@local",
            "commit",
            "--allow-empty",
            "-qm",
            "initial",
        ],
        cwd=path,
        check=True,
    )
    return path.resolve()


def target_args(**values) -> argparse.Namespace:
    defaults = {"target_repo": None, "new_project": None}
    return argparse.Namespace(**{**defaults, **values})


def test_new_project_creates_independent_git_repository(tmp_path: Path) -> None:
    control = init_repo(tmp_path / "FullAgent")
    config = {"projects_dir": "../projects"}

    target = fullagent.resolve_target_repo(
        control, config, target_args(new_project="demo-product")
    )

    assert target == (tmp_path / "projects" / "demo-product").resolve()
    assert target != control
    assert (
        subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=target,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def test_control_repository_cannot_be_product_target(tmp_path: Path) -> None:
    control = init_repo(tmp_path / "FullAgent")

    with pytest.raises(SystemExit, match="cannot be the FullAgent repository"):
        fullagent.resolve_target_repo(
            control, {}, target_args(target_repo=str(control))
        )


def test_run_context_separates_reports_from_product_worktrees(tmp_path: Path) -> None:
    control = init_repo(tmp_path / "FullAgent")
    target = init_repo(tmp_path / "projects" / "demo")

    ctx = fullagent.build_run_context(
        control,
        target,
        {"worktree_dir": "../worktrees"},
        "run-123",
        "Demo",
    )
    ctx.run_dir.mkdir(parents=True)
    fullagent.update_state(ctx, "created", "task")
    state = json.loads(ctx.state_file.read_text())

    assert ctx.run_dir == control / "runs" / "run-123"
    assert ctx.architecture_file == control / "runs" / "run-123" / "architecture.md"
    assert ctx.worktree == tmp_path / "worktrees" / "demo" / "run-123"
    assert state["control_repo"] == str(control)
    assert state["target_repo"] == str(target)
    assert state["architecture_file"] == str(ctx.architecture_file)


def test_modularity_prompts_block_single_file_nontrivial_apps() -> None:
    root = Path(__file__).resolve().parents[1]
    implementer = (root / "prompts" / "codex-implementer.md").read_text()
    reviewer = (root / "prompts" / "claude-reviewer.md").read_text()
    architect = (root / "prompts" / "claude-architect.md").read_text()

    assert "do not collapse routes, business logic" in implementer
    assert "reject an implementation that puts the" in reviewer
    assert "entrypoint/composition file separate" in architect


def test_agent_conversation_ledger_accumulates_rounds(tmp_path: Path) -> None:
    conversation = tmp_path / "conversation.md"

    fullagent.append_conversation(
        conversation, "Codex Implementer", 1, "Questions", "- Which contract?"
    )
    fullagent.append_conversation(
        conversation, "Claude Answerer", 1, "Answers", "A: Use the domain contract."
    )

    text = conversation.read_text()
    assert text.startswith("# Agent Conversation")
    assert "Codex Implementer" in text
    assert "Claude Answerer" in text
    assert text.index("Questions") < text.index("Answers")


def test_answerer_is_a_required_pipeline_stage() -> None:
    stages = fullagent.required_stages(
        argparse.Namespace(commit=False, pr=False)
    )

    assert "answerer" in stages

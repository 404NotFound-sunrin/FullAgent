import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]


def init_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "E2E"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "e2e@example.com"], cwd=path, check=True)
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-qm", "initial"], cwd=path, check=True
    )


def run_case(tmp_path: Path, implementer: str, reviewer: str):
    control = tmp_path / "control"
    product = tmp_path / "product"
    control.mkdir()
    product.mkdir()
    shutil.copy2(ROOT / "fullagent.py", control / "fullagent.py")
    shutil.copy2(ROOT / ".gitignore", control / ".gitignore")
    shutil.copytree(ROOT / "prompts", control / "prompts")
    shutil.copytree(ROOT / "scripts", control / "scripts")
    config = {
        "worktree_dir": "../worktrees",
        "max_fix_attempts": 0,
        "max_review_attempts": 0,
        "commands": {
            "planner": "printf '# Plan\\nImplement.\\n' > {plan_file}",
            "architect": "printf '# Architecture\\napp.py and tests.\\n' > {architecture_file}",
            "answerer": "printf 'A: proceed\\n' > {answers_file}",
            "test_writer": "true",
            "implementer": implementer,
            "tester": "python3 {control_repo}/scripts/run_tests.py {worktree}",
            "fixer": "true",
            "reviewer": reviewer,
            "review_fixer": "true",
        },
    }
    (control / "fullagent.json").write_text(json.dumps(config))
    init_repo(control)
    init_repo(product)
    result = subprocess.run(
        [
            "python3", "fullagent.py", "build product", "--target-repo",
            str(product), "--fast",
        ],
        cwd=control, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=30,
    )
    state_file = next((control / "runs").glob("*/state.json"))
    return result, json.loads(state_file.read_text()), state_file.parent


def test_empty_implementation_fails_before_review(tmp_path: Path):
    result, state, run_dir = run_case(
        tmp_path, "true", "printf 'APPROVED\\n' > {review_file}"
    )
    assert result.returncode != 0
    assert state["status"] == "implementation_missing"
    assert not (run_dir / "review.md").exists()


def test_missing_tests_fail_closed(tmp_path: Path):
    result, state, _ = run_case(
        tmp_path,
        "printf 'value = 1\\n' > app.py",
        "printf 'APPROVED\\n' > {review_file}",
    )
    assert result.returncode != 0
    assert state["status"] == "tests_missing"


def test_negative_approval_is_rejected(tmp_path: Path):
    result, state, _ = run_case(
        tmp_path,
        "printf 'value = 1\\n' > app.py; printf 'def test_ok(): assert True\\n' > test_app.py",
        "printf 'This is not approved.\\n' > {review_file}",
    )
    assert result.returncode != 0
    assert state["status"] == "review_rejected"


def test_real_code_tests_and_exact_approval_succeed(tmp_path: Path):
    result, state, _ = run_case(
        tmp_path,
        "printf 'value = 1\\n' > app.py; printf 'def test_ok(): assert True\\n' > test_app.py",
        "printf 'Review complete.\\n\\nAPPROVED\\n' > {review_file}",
    )
    assert result.returncode == 0
    assert state["status"] == "approved"

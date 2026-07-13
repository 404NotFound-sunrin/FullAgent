import json

import pm_dashboard


def test_selected_models_accepts_provider_specific_effort():
    selected, error = pm_dashboard.selected_models({
        "claude_model": "sonnet",
        "claude_effort": "max",
        "codex_model": "gpt-5.4",
        "codex_effort": "xhigh",
    })

    assert error is None
    assert selected == {
        "claude_model": "sonnet",
        "claude_effort": "max",
        "codex_model": "gpt-5.4",
        "codex_effort": "xhigh",
    }


def test_selected_models_rejects_shell_metacharacters():
    selected, error = pm_dashboard.selected_models({
        "claude_model": "sonnet; touch /tmp/injected",
        "claude_effort": "low",
    })

    assert selected == {}
    assert "모델 이름" in error


def test_launch_run_passes_model_overrides_as_separate_arguments(tmp_path, monkeypatch):
    repo = tmp_path / "FullAgent"
    runs = repo / "runs"
    runs.mkdir(parents=True)
    (repo / "fullagent.py").write_text("# launcher\n", encoding="utf-8")
    captured = {}

    class FakeProcess:
        pid = 1234

        def __init__(self, command, **kwargs):
            captured["command"] = command

    monkeypatch.setattr(pm_dashboard.subprocess, "Popen", FakeProcess)

    result = pm_dashboard.launch_run(runs, {
        "project": "model-demo",
        "task": "Build it",
        "mode": "default",
        "claude_model": "opus",
        "claude_effort": "high",
        "codex_model": "gpt-5.4",
        "codex_effort": "xhigh",
    })

    assert result["ok"] is True
    command = captured["command"]
    assert command[command.index("--claude-model") + 1] == "opus"
    assert command[command.index("--claude-effort") + 1] == "high"
    assert command[command.index("--codex-model") + 1] == "gpt-5.4"
    assert command[command.index("--codex-effort") + 1] == "xhigh"


def test_read_templates_exposes_configured_model_defaults(tmp_path):
    repo = tmp_path / "FullAgent"
    runs = repo / "runs"
    runs.mkdir(parents=True)
    (repo / "fullagent.py").write_text("# launcher\n", encoding="utf-8")
    (repo / "fullagent.json").write_text(json.dumps({
        "models": {
            "claude": {"name": "opus", "effort": "high"},
            "codex": {"name": "gpt-5.4", "effort": "medium"},
        }
    }), encoding="utf-8")

    result = pm_dashboard.read_templates(runs)

    assert result["models"]["claude"] == {"name": "opus", "effort": "high"}
    assert result["models"]["codex"] == {"name": "gpt-5.4", "effort": "medium"}

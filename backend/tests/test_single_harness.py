"""Terminus-2 is the only harness (2026-12): no run can pick Codex or Claude Code, and nothing is passed that only
those agents understand."""
import pytest

from app.config import DEFAULT_AGENT, Settings, get_settings
from app.services import task_runner


def test_terminus_2_is_the_only_agent():
    assert DEFAULT_AGENT == "terminus-2" == task_runner.AGENT
    assert task_runner.AGENTS == ("terminus-2",)
    assert set(task_runner.MODEL_CHOICES) == {"terminus-2"}


def test_the_settings_for_other_agents_are_gone():
    fields = set(Settings.model_fields)
    for name in ("harbor_agent", "second_agent", "cheap_agent", "check_agent", "analyze_agent", "claude_agent_model",
                 "codex_version", "codex_web_search", "codex_bake_into_image", "agent_disable_web_search"):
        assert name not in fields


def test_agent_options_are_terminus_options_only(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_max_iters", 30)
    monkeypatch.setattr(s, "agent_reasoning_effort", "")
    assert task_runner._agent_kwargs("terminus-2") == {"max_turns": "30"}
    assert task_runner._agent_kwargs("terminus-2", "high") == {"max_turns": "30", "reasoning_effort": "high"}
    monkeypatch.setattr(s, "llm_max_iters", 0)
    assert task_runner._agent_kwargs("terminus-2") == {}


@pytest.mark.parametrize("model,ok", [("openai/gpt-6-luna", True), ("anthropic/claude-haiku-5-5", True), ("gemini/x", True),
                                       ("no spaces allowed", False)])
def test_any_provider_model_is_accepted_when_it_looks_like_one(model, ok):
    assert (task_runner.valid_model_override("terminus-2", model) is None) is ok


def test_the_model_menu_offers_both_families_with_the_env_model_first(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_model", "openai/gpt-6-sol")
    menu = task_runner.model_choices()["terminus-2"]
    assert menu[0] == "openai/gpt-6-sol" and "anthropic/claude-haiku-5-5" in menu and menu.count("openai/gpt-6-sol") == 1

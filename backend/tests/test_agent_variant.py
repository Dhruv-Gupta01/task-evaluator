import json

import pytest

from app.config import get_settings
from app.services import agent_variant, error_policy


@pytest.fixture
def minimal(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "terminus_variant", "minimal")
    return s


def test_off_by_default_keeps_stock_terminus(monkeypatch):
    monkeypatch.setattr(get_settings(), "terminus_variant", "")
    assert agent_variant.resolve("terminus-2", "anthropic/claude-sonnet-5-5") == ("terminus-2", {}, None)


def test_minimal_is_used_for_anthropic_models(minimal):
    agent, env, label = agent_variant.resolve("terminus-2", "anthropic/claude-sonnet-5-5")
    assert agent == "harbor_agents.terminus_simple:TerminusMinimal"
    assert label == "terminus-2-minimal"
    assert (agent_variant.AGENT_DIR / "terminus_simple.py").exists()
    assert env["PYTHONPATH"] == str(agent_variant.AGENT_DIR.parent)


@pytest.mark.parametrize("agent,model", [("terminus-2", "openai/gpt-6-sol"), ("terminus-2", None), ("codex", "anthropic/x")])
def test_other_models_and_agents_stay_stock(minimal, agent, model):
    assert agent_variant.resolve(agent, model) == (agent, {}, None)


def test_job_config_marks_a_refusal_as_no_retry_no_grade(tmp_path):
    doc = json.loads(agent_variant.write_job_config(tmp_path / "c.json").read_text())
    assert doc["override_error_policy"]["ModelRefusedError"] == {
        "should_retry": False, "should_grade": False, "has_valid_reward": False}


def test_a_refusal_has_no_valid_reward_and_is_left_out_of_the_pass_rate():
    reason = error_policy.no_valid_reward_reason({"exception_type": "ModelRefusedError"})
    assert reason and "ModelRefusedError" in reason

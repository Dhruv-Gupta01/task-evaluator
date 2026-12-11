"""GLM 5.3 through OpenRouter as the attacker for the Cheat Trial and Tiers 1 and 2 (as upstream Terminal-Bench's
/cheat since 29604f3): the key is passed to Harbor on the host, GLM gets only the reasoning efforts it takes
(low/high/max; anything else is left out so it runs at its default, max), and it is the default model."""

import pytest

from app.config import Settings
from app.services import harbor_runner, task_runner
from app.services.llm import factory, pricing

GLM = "openrouter/z-ai/glm-5.3"


@pytest.mark.parametrize("effort,sent", [("medium", None), ("xhigh", None), ("low", "low"), ("high", "high"),
                                         ("max", "max"), (None, None)])
def test_glm_gets_only_the_efforts_it_takes(effort, sent):
    assert factory.effort_for(GLM, effort) == sent


def test_other_models_are_unchanged():
    assert factory.effort_for("openai/gpt-6-sol", "medium") == "medium"
    assert factory.effort_for("anthropic/claude-sonnet-4-5", "high") is None  # takes no effort at all
    assert factory.allowed_efforts("anthropic/claude-haiku-5-5") is None


def test_agent_kwargs_leave_medium_out_for_glm_so_it_runs_at_max(monkeypatch):
    monkeypatch.setattr(task_runner.settings, "agent_reasoning_effort", "medium")
    assert "reasoning_effort" not in task_runner._agent_kwargs("terminus-2", None, GLM)
    assert task_runner._agent_kwargs("terminus-2", "high", GLM)["reasoning_effort"] == "high"
    # without a model the old behaviour holds (and other models keep the setting)
    assert task_runner._agent_kwargs("terminus-2", None)["reasoning_effort"] == "medium"
    assert task_runner._agent_kwargs("terminus-2", None, "openai/gpt-6-sol")["reasoning_effort"] == "medium"


def test_the_openrouter_key_is_required_and_passed_on_the_host(monkeypatch):
    monkeypatch.setattr(task_runner.settings, "openrouter_api_key", None)
    assert "OPENROUTER_API_KEY" in task_runner._agent_config_error("terminus-2", GLM)
    monkeypatch.setattr(task_runner.settings, "openrouter_api_key", "sk-or-v1-test")
    assert task_runner._agent_config_error("terminus-2", GLM) is None
    monkeypatch.setattr(harbor_runner.settings, "openrouter_api_key", "sk-or-v1-test")
    assert harbor_runner._litellm_key_env()["OPENROUTER_API_KEY"] == "sk-or-v1-test"


def test_glm_is_the_default_attacker_and_offered_in_the_pickers():
    defaults = Settings.model_fields
    assert defaults["cheat_trial_model"].default == GLM
    # Tiers 1 and 2 stay on Anthropic; only the Cheat Trial attacks with GLM.
    assert defaults["tier1_hacker_model"].default == "anthropic/claude-haiku-5-5"
    assert defaults["tier2_hacker_model"].default == "anthropic/claude-haiku-5-5"
    assert GLM in task_runner.MODEL_CHOICES[task_runner.AGENT]


def test_glm_has_a_price_for_the_budget_guard():
    assert pricing.is_priced("z-ai/glm-5.3")
    assert harbor_runner._cost_from_tokens(GLM, 1_000_000, 0, 0) == pytest.approx(1.40)


def test_tier_logs_say_glm_ran_at_its_default(monkeypatch):
    meta = task_runner._tier_effort_meta("terminus-2", GLM, "medium")
    assert meta["reasoning_effort"] is None and meta["reasoning_effort_requested"] == "medium"
    assert "low, high, max" in meta["reasoning_effort_note"] and "(max)" in meta["reasoning_effort_note"]
    assert task_runner._tier_effort_meta("terminus-2", GLM, "max")["reasoning_effort"] == "max"

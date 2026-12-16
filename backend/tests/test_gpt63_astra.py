import json

from app.services import harbor_runner, task_runner
from app.services.llm import factory


def test_astra_takes_max_through_the_responses_api():
    for m in ("openai/gpt-6.3-astra", "openai/gpt-6-astra"):
        assert factory.effort_for(m, "max") == "max"
        kwargs = task_runner._agent_kwargs("terminus-2", "max", m)
        assert kwargs["reasoning_effort"] == "max"
        assert kwargs["use_responses_api"] == "true"


def test_other_efforts_and_models_keep_chat_completions():
    assert "use_responses_api" not in task_runner._agent_kwargs("terminus-2", "xhigh", "openai/gpt-6.3-astra")
    assert "use_responses_api" not in task_runner._agent_kwargs("terminus-2", "max", "anthropic/claude-opus-5-5")


def test_live_cost_falls_back_when_reported_zero(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "trajectory.json").write_text(json.dumps({"final_metrics": {
        "total_cost_usd": 0, "total_prompt_tokens": 1_000_000, "total_cached_tokens": 0, "total_completion_tokens": 0}}))
    assert harbor_runner._live_cost_from_files(tmp_path, "openai/gpt-6.3-astra") > 0

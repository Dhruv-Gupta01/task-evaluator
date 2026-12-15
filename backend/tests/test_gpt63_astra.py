from app.services.llm import factory
from app.services import harbor_runner
import json


def test_astra_efforts():
    for m in ("openai/gpt-6.3-astra", "openai/gpt-6-astra"):
        assert factory.allowed_efforts(m) == ("low", "medium", "high", "xhigh")
        assert factory.effort_for(m, "max") is None
        assert factory.effort_for(m, "xhigh") == "xhigh"


def test_live_cost_falls_back_when_reported_zero(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "trajectory.json").write_text(json.dumps({"final_metrics": {
        "total_cost_usd": 0, "total_prompt_tokens": 1_000_000, "total_cached_tokens": 0, "total_completion_tokens": 0}}))
    assert harbor_runner._live_cost_from_files(tmp_path, "openai/gpt-6.3-astra") > 0

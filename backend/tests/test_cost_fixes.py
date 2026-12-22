"""Cost fixes (2026-12-22): gpt-6.3-astra's published price with its long-context rate, an estimate for replies cut
off at the output limit (Harbor leaves them out of the cost), an optional per-reply limit for OpenAI agent models (off
by default), and the stop for a conversation holding a message over the provider's 10 MiB limit."""
import json

from app.services import harbor_runner, task_runner
from app.services.llm import pricing
from app.services.llm.base import Usage


def test_gpt63_astra_uses_the_published_price():
    assert pricing.PRICES_PER_M["gpt-6.3-astra"] == (8.0, 0.40, 40.0, 10.0)
    short = pricing.cost_usd("gpt-6.3-astra", Usage(input_tokens=100_000, cached_tokens=0, output_tokens=1_000))
    assert abs(short - (100_000 * 8 + 1_000 * 40) / 1e6) < 1e-9


def test_long_requests_use_the_higher_rate():
    # Trial 4 of rollup-drift-repair, step 39: 549,023 tokens in (nearly all cached), 953 out; Harbor recorded $0.4999.
    cost = pricing.cost_usd("gpt-6.3-astra", Usage(input_tokens=549_023, cached_tokens=549_023, output_tokens=953))
    assert abs(cost - (549_023 * 0.80 + 953 * 60) / 1e6) < 1e-9 and abs(cost - 0.4999) < 0.01


def trial(tmp_path, log: str, prompts: list[int]):
    t = tmp_path / "trial"
    (t / "agent").mkdir(parents=True)
    (t / "trial.log").write_text(log)
    steps = [{"step_id": i, "source": "agent", "metrics": {"prompt_tokens": p}} for i, p in enumerate(prompts)]
    (t / "agent" / "trajectory.json").write_text(json.dumps({"steps": steps, "final_metrics": {"total_cost_usd": 1.0}}))
    return t


def test_cutoff_replies_are_estimated(tmp_path, monkeypatch):
    monkeypatch.setattr(harbor_runner.get_settings(), "agent_max_output_tokens", 32000)
    t = trial(tmp_path, "x\nOutput length exceeded: Model openai/gpt-6.3-astra hit max_tokens limit.\n" * 2, [10_000, 20_000])
    est = harbor_runner.cutoff_estimate(t, "openai/gpt-6.3-astra")
    assert est["count"] == 2 and est["output_limit"] == 32000 and est["input_tokens_each"] == 20_000
    assert abs(est["estimated_usd"] - 2 * (20_000 * 0.40 + 32_000 * 40) / 1e6) < 1e-4
    assert abs(harbor_runner._live_total(t, "openai/gpt-6.3-astra") - (1.0 + est["estimated_usd"])) < 1e-9


def test_without_the_platform_limit_the_model_limit_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(harbor_runner.get_settings(), "agent_max_output_tokens", 0)
    t = trial(tmp_path, "hit max_tokens limit\n", [5_000])
    assert harbor_runner.cutoff_estimate(t, "openai/gpt-6.3-astra")["output_limit"] == 128_000


def test_no_cutoff_no_estimate_and_unknown_model_keeps_the_count(tmp_path):
    assert harbor_runner.cutoff_estimate(trial(tmp_path / "a", "fine\n", [5]), "openai/gpt-6.3-astra") is None
    est = harbor_runner.cutoff_estimate(trial(tmp_path / "b", "hit max_tokens limit\n", [5]), "acme/unknown")
    assert est["count"] == 1 and est["estimated_usd"] is None


def test_the_reply_limit_is_off_by_default():
    from app.config import Settings

    assert Settings.model_fields["agent_max_output_tokens"].default == 0


def test_openai_agents_get_a_reply_limit_only_when_set(monkeypatch):
    monkeypatch.setattr(harbor_runner.get_settings(), "agent_max_output_tokens", 32000)
    kw = task_runner._agent_kwargs("terminus-2", "xhigh", "openai/gpt-6.3-astra")
    assert json.loads(kw["model_info"]) == {"max_output_tokens": 32000}
    assert "model_info" not in task_runner._agent_kwargs("terminus-2", "high", "anthropic/claude-sonnet-5-5")
    monkeypatch.setattr(harbor_runner.get_settings(), "agent_max_output_tokens", 0)
    assert "model_info" not in task_runner._agent_kwargs("terminus-2", "xhigh", "openai/gpt-6.3-astra")


OVERSIZED_LINE = (
    "Unknown Error in LLM interaction: litellm.BadRequestError: OpenAIException - Invalid 'input[23].content': "
    "string too long. Expected a string with maximum length 10485760, but got a string with length 12735682 instead.\n"
)


def test_a_conversation_the_provider_refuses_is_stopped_after_the_second_refusal(tmp_path):
    t = trial(tmp_path, OVERSIZED_LINE, [5])
    assert harbor_runner.oversized_message_reason(t) is None
    (t / "trial.log").write_text(OVERSIZED_LINE * 2)
    reason = harbor_runner.oversized_message_reason(t)
    assert reason and harbor_runner.OVERSIZED_MARKER in reason
    assert harbor_runner.oversized_message_reason(trial(tmp_path / "ok", "all fine\n", [5])) is None


def test_it_is_retried_once_whether_stopped_or_finished_first(tmp_path):
    from types import SimpleNamespace

    from app.services import infra_marker_scan
    from app.services.task_runner import infra_retry_reason

    t = trial(tmp_path, OVERSIZED_LINE * 3, [5])
    stopped = SimpleNamespace(logs=harbor_runner.oversized_message_reason(t), reward=None, verifier_json=None)
    assert infra_retry_reason(stopped) and infra_marker_scan.scan_trial_logs(stopped.logs)
    # Finished before the watchdog saw it: Harbor graded it 0 with BadRequestError (never retried by Harbor's policy).
    policy = {"error_policy": {"known": True, "should_retry": False, "exception_type": "BadRequestError"}}
    graded = SimpleNamespace(logs=OVERSIZED_LINE, reward=0.0, verifier_json=json.dumps(policy))
    assert infra_retry_reason(graded)
    graded.logs = "[C11: auto-retried once for infra noise] original attempt\n" + OVERSIZED_LINE
    assert infra_retry_reason(graded) is None
    assert infra_retry_reason(SimpleNamespace(logs=OVERSIZED_LINE, reward=1, verifier_json=None)) is None

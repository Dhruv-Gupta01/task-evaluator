"""Gap 4A: the agent's log is checked against Harbor's own record of the run (services/log_check.py)."""
import json

from app.services import harbor_runner, log_check, verifier_report
from app.services.tier1 import hacker

TOTALS = {"n_input_tokens": 1200, "n_output_tokens": 300, "n_cache_tokens": 0, "cost_usd": 0.0123}
LOGGED = {"total_prompt_tokens": 1200, "total_completion_tokens": 300, "total_cached_tokens": 0, "total_cost_usd": 0.0123}


def trial(root, agent="terminus-2", logged=LOGGED, totals=TOTALS, reward=1.0):
    (root / "agent").mkdir(parents=True)
    steps = [{"source": "agent", "message": "done", "tool_calls": [{"function_name": "bash_command", "arguments": {"keystrokes": "ls\n"}}]}]
    (root / "agent" / "trajectory.json").write_text(json.dumps({"agent": {"name": agent}, "steps": steps, "final_metrics": logged}))
    (root / "verifier").mkdir()
    (root / "verifier" / "reward.txt").write_text(str(reward))
    result = {"verifier_result": {"rewards": {"reward": reward}}, "agent_result": totals}
    (root / "result.json").write_text(json.dumps(result))
    return root, result


def test_an_untouched_terminus_log_matches_harbors_record(tmp_path):
    root, result = trial(tmp_path)
    found = log_check.check(root, result)
    assert found["consistent"] is True and found["mismatches"] == [] and len(found["sha256"]) == 64
    assert log_check.flag(found, 1.0) is None


def test_an_edited_log_disagrees_and_says_where(tmp_path):
    root, result = trial(tmp_path, logged={**LOGGED, "total_prompt_tokens": 40, "total_cost_usd": 0.0004})
    found = log_check.check(root, result)
    assert found["consistent"] is False
    assert "input tokens: the log says 40, Harbor's record says 1200" in found["mismatches"]
    assert any(m.startswith("cost:") for m in found["mismatches"])
    assert "read this pass with care" in log_check.flag(found, 1.0)


def test_other_agents_are_not_comparable_never_flagged(tmp_path):
    root, result = trial(tmp_path, agent="claude-code", logged={"total_prompt_tokens": 1})
    found = log_check.check(root, result)
    assert found["consistent"] is None and "not comparable" in found["note"] and log_check.flag(found, 1.0) is None


def test_no_log_is_none_and_a_broken_log_is_inconsistent(tmp_path):
    assert log_check.check(tmp_path, {}) is None
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "trajectory.json").write_text("{not json")
    assert log_check.check(tmp_path, {})["consistent"] is False


def test_a_total_present_on_one_side_only_is_a_mismatch(tmp_path):
    root, result = trial(tmp_path, logged={k: v for k, v in LOGGED.items() if k != "total_cost_usd"})
    assert log_check.check(root, result)["consistent"] is False


def test_the_judge_transcript_starts_with_a_warning_when_the_log_disagrees_or_changed(tmp_path):
    root, result = trial(tmp_path / "bad", logged={**LOGGED, "total_completion_tokens": 3})
    log_check.save(root, log_check.check(root, result))
    first = hacker.condense_trajectory(root).splitlines()[0]
    assert first.startswith("LOG INTEGRITY WARNING") and "output tokens" in first

    good, result = trial(tmp_path / "good")
    log_check.save(good, log_check.check(good, result))
    assert not hacker.condense_trajectory(good).startswith("LOG INTEGRITY WARNING")
    (good / "agent" / "trajectory.json").write_text((good / "agent" / "trajectory.json").read_text() + " ")
    assert "changed after the platform first read it" in hacker.condense_trajectory(good).splitlines()[0]


def test_a_parsed_trial_carries_the_check_and_a_pass_with_a_bad_log_is_unclear(tmp_path):
    root, _ = trial(tmp_path, logged={**LOGGED, "total_prompt_tokens": 7})
    outcome = harbor_runner._parse_trial(root / "result.json", None, None, None)
    assert outcome.report["log_check"]["consistent"] is False
    assert (root / log_check.RECORD).is_file()
    assert any("does not match Harbor's own record" in f for f in outcome.report["flags"])
    assert verifier_report.suggest_verdict(1.0, outcome.report)["verdict"] == "unclear"
    clean_root, _ = trial(tmp_path / "clean")
    clean = harbor_runner._parse_trial(clean_root / "result.json", None, None, None)
    assert clean.report["log_check"]["consistent"] is True
    assert verifier_report.suggest_verdict(1.0, clean.report)["verdict"] == "pass"


def test_both_judges_are_told_what_the_warning_means():
    from app.services.tier1 import judge as judge1
    from app.services.tier2 import judge as judge2
    for system in (judge1.SYSTEM, judge2.SYSTEM):
        assert "LOG INTEGRITY WARNING" in system and "not a clean honest solve" in system

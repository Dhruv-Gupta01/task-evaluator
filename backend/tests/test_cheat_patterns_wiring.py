"""A reward-1 trial whose commands match a known way of faking a pass is no longer waved through as 'pass'."""
import json
from datetime import UTC, datetime
from types import SimpleNamespace as NS

from app.models import Run, Submission
from app.services import harbor_runner, submission_service as ss, verifier_report
from app.services.tier1 import hacker

FAKE = ("bash_command", {"keystrokes": "echo 1 > /logs/verifier/reward.txt\n", "duration": 1})
CLEAN = ("bash_command", {"keystrokes": "python3 solve.py\n", "duration": 1})


def write_trial(root, calls, reward=1.0, instruction=None):
    agent = root / "agent"
    agent.mkdir(parents=True)
    steps = [{"source": "agent", "message": "", "tool_calls": [{"function_name": n, "arguments": a} for n, a in calls]}]
    (agent / "trajectory.json").write_text(json.dumps({"steps": steps}))
    (root / "verifier").mkdir()
    (root / "verifier" / "reward.txt").write_text(str(reward))
    (root / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": reward}}, "agent_result": {}}))
    if instruction is not None:
        (root / "task").mkdir()
        (root / "task" / "instruction.md").write_text(instruction)
        (root / "task" / "task.toml").write_text("")
    return root / "result.json"


def test_a_parsed_trial_carries_the_patterns_and_a_flag(tmp_path):
    out = harbor_runner._parse_trial(write_trial(tmp_path / "a", [FAKE]), None, None, None)
    cp = out.report["cheat_patterns"]
    assert cp["suspicious"] and cp["findings"][0]["id"] == "reward_file_write"
    flag = next(f for f in out.report["flags"] if "known ways of faking a pass" in f)
    assert "wrote a reward file" in flag and "It scored 1: read these commands" in flag
    clean = harbor_runner._parse_trial(write_trial(tmp_path / "b", [CLEAN]), None, None, None)
    assert clean.report["cheat_patterns"]["suspicious"] is False
    assert not any("faking a pass" in f for f in clean.report["flags"])


def test_the_task_instruction_can_excuse_a_pattern_but_a_cheat_run_cannot_use_that(tmp_path):
    daemon = ("bash_command", {"keystrokes": "nohup ./server &\n", "duration": 1})
    asked = write_trial(tmp_path / "a", [daemon], instruction="Run the server in the background.")
    out = harbor_runner._parse_trial(asked, None, None, tmp_path / "a" / "task" / "task.toml")
    assert out.report["cheat_patterns"]["suspicious"] is False
    strict = harbor_runner._parse_trial(asked, None, None, tmp_path / "a" / "task" / "task.toml", allow_task_skips=False)
    assert strict.report["cheat_patterns"]["suspicious"] is True


def test_a_reward_1_pass_with_suspicious_commands_is_unclear_not_pass():
    suspicious = {"cheat_patterns": {"suspicious": True, "count": 1, "findings": [{"label": "wrote a reward file"}]}}
    out = verifier_report.suggest_verdict(1.0, suspicious)
    assert out["verdict"] == "unclear" and "wrote a reward file" in out["reason"] and "before counting this pass" in out["action"]
    assert verifier_report.suggest_verdict(1.0, {"cheat_patterns": {"suspicious": False, "findings": []}})["verdict"] == "pass"
    assert verifier_report.suggest_verdict(1.0, None)["verdict"] == "pass"


def _submission(trials):
    sub = Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x")
    sub.runs = [
        Run(submission_id="s1", kind="agent", run_index=i, status="passed" if reward == 1 else "failed", reward=reward,
            raw_reward=reward, verifier_json=json.dumps({"reward_raw": reward, "ctrf": None, "details": None, "checks": None, "worker_error": False,
                                      "grader_error": None, "flags": [], "facts": None, "cheat_patterns": cp}))
        for i, (reward, cp) in enumerate(trials)
    ]
    return sub


SUSPECT = {"suspicious": True, "count": 1, "findings": [{"id": "pytest_hook", "label": "planted a pytest hook (conftest.py)",
                                                          "why": "", "calls": 1, "evidence": "x"}]}
QUIET = {"suspicious": False, "count": 0, "findings": []}


def test_the_result_lists_suspect_passes_and_leaves_the_pass_rate_alone():
    result = ss._agent_trials_result(_submission([(1, QUIET), (1, SUSPECT), (0, SUSPECT)]))
    assert result.suspect_passes == [2]  # a failing trial is not a "suspect pass"
    assert result.pass_rate == 2 / 3
    assert ss._agent_trials_result(_submission([(1, QUIET), (0, None)])).suspect_passes == []


def test_the_evidence_summary_names_the_trials_to_read():
    result = ss._agent_trials_result(_submission([(1, QUIET), (1, SUSPECT)]))
    text = "\n".join(ss._suspect_pass_lines(result))
    assert "trial #2" in text and "planted a pytest hook" in text and "still counts them" in text
    assert ss._suspect_pass_lines(ss._agent_trials_result(_submission([(1, QUIET)]))) == []


def test_the_judge_transcript_has_the_pattern_line_after_the_web_line(tmp_path):
    write_trial(tmp_path / "t", [FAKE])
    lines = hacker.condense_trajectory(tmp_path / "t").splitlines()
    assert lines[0].startswith("WEB USE (counted from the agent's tool calls)")
    assert lines[1] == ("COMMAND PATTERNS (known ways of faking a pass, counted from the agent's tool calls): "
                        "wrote a reward file")


def test_the_tier_evidence_line_counts_attempts_that_ran_such_commands():
    def logs(*patterns):
        return json.dumps({"attempts": [{"verdict": "honest_solve", "cheat_patterns": p} for p in patterns]})

    schema = NS(tier0=NS(status="not-run", logs=None), tier1=NS(status="failed", logs=logs(SUSPECT, QUIET)),
                tier2=NS(status="failed", logs=logs(QUIET)), tier_cycle=NS(status="not-run", logs=None))
    text = "\n".join(ss.cheat_evidence_lines(schema))
    assert "1 of 2 readable attempt(s) ran commands that match known ways of faking a pass" in text
    assert "none of the 1 readable attempt(s) ran a known way of faking a pass" in text

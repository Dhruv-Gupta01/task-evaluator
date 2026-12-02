"""A reference solution that exits non-zero is still graded by Harbor (found by running 0.26 and 0.27 on a copy of the
sample whose solve.sh writes the right answer, then exits 3: both scored 1, both wrote agent/exit-code.txt, only 0.27
also raised NonZeroAgentExitCodeError)."""
import json

from app.services import harbor_runner


def oracle_trial(root, exit_code=None, agent="oracle", reward=1.0):
    (root / "agent").mkdir(parents=True)
    (root / "verifier").mkdir()
    (root / "verifier" / "reward.txt").write_text(str(reward))
    result = {"agent_info": {"name": agent}, "verifier_result": {"rewards": {"reward": reward}}, "agent_result": {}}
    if exit_code:
        (root / "agent" / "exit-code.txt").write_text(str(exit_code))
        result["exception_info"] = {"exception_type": "NonZeroAgentExitCodeError",
                                    "exception_message": f"Oracle solution exited with code {exit_code}"}
    (root / "result.json").write_text(json.dumps(result))
    return root


def test_a_crashing_reference_solution_is_flagged_even_when_it_scores_1(tmp_path):
    root = oracle_trial(tmp_path / "t", exit_code=3)
    out = harbor_runner._parse_trial(root / "result.json", None, None, None)
    assert out.reward == 1.0 and out.report["oracle_exit_code"] == 3
    assert any("reference solution exited with code 3" in f for f in out.report["flags"])


def test_a_clean_oracle_records_nothing_and_the_message_is_a_fallback(tmp_path):
    clean = harbor_runner._parse_trial(oracle_trial(tmp_path / "a") / "result.json", None, None, None)
    assert "oracle_exit_code" not in clean.report
    # 0.27 also names the code only in the message when exit-code.txt is missing
    root = oracle_trial(tmp_path / "b", exit_code=2)
    (root / "agent" / "exit-code.txt").unlink()
    assert harbor_runner.oracle_exit_code(root, json.loads((root / "result.json").read_text())) == 2


def test_only_the_oracle_counts(tmp_path):
    root = oracle_trial(tmp_path / "t", exit_code=1, agent="terminus-2")
    assert harbor_runner.oracle_exit_code(root, json.loads((root / "result.json").read_text())) is None

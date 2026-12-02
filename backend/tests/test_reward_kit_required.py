"""Terminal-Bench requires Reward Kit in task verifiers (AGENTS.md, upstream #2294): a grader without it is a red
Static Check. The Worker is a separate question and is not required by this rule."""
from pathlib import Path

from app.services import reward_kit_checks
from app.services.static_checks import StaticCheckReport, run_static_checks
from tests._fixtures import make_task

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "smoke-task"


def results(root):
    report = StaticCheckReport()
    reward_kit_checks.check_reward_kit(root, report)
    return {r.name: (r.severity, r.message) for r in report.results}


def test_a_plain_pytest_grader_fails_and_says_how_to_fix_it(tmp_path):
    root = make_task(tmp_path, files={"tests/test_outputs.py": "def test_x():\n    assert True\n"})
    severity, message = results(root)["reward_kit_not_used"]
    assert severity == "fail"
    assert "must use harbor-rewardkit" in message and "@criterion" in message
    assert "Worker is needed only when the grader runs or imports the agent's own code" in message


def test_a_reward_kit_grader_without_a_worker_is_not_failed_by_this_rule(tmp_path):
    checks = "from rewardkit import criterion\n\n@criterion\ndef output_is_right(workspace):\n    return True\n"
    root = make_task(tmp_path, files={"tests/checks.py": checks, "tests/reward.toml": "[scoring.checks]\n"})
    assert "reward_kit_not_used" not in results(root)


def test_the_sample_task_uses_reward_kit_and_its_worker_safely():
    found = {r.name: r for r in run_static_checks(SAMPLE).results}
    assert "reward_kit_not_used" not in found
    for name in ("reward_kit_setup_error_exit", "reward_kit_unpinned", "reward_kit_no_lock"):
        assert name not in found or found[name].severity == "info", (name, found[name].message)
    assert (SAMPLE / "tests" / "uv.lock").is_file() and not (SAMPLE / "tests" / "test_outputs.py").exists()


def test_the_pytest_template_pwd_guard_is_not_asked_of_a_reward_kit_grader(tmp_path):
    from app.services.static_checks import check_test_sh

    test_sh = tmp_path / "test.sh"
    test_sh.write_text("#!/bin/bash\ncd /\nmkdir -p /logs/verifier\npython -m rewardkit /tests\n")
    rk, plain = StaticCheckReport(), StaticCheckReport()
    check_test_sh(test_sh, rk, reward_kit=True)
    check_test_sh(test_sh, plain, reward_kit=False)
    assert {r.name: r.severity for r in rk.results}["test_sh_pwd_guard"] == "info"
    assert {r.name: r.severity for r in plain.results}["test_sh_pwd_guard"] == "warn"

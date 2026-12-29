"""Gap 2: a missing or inconsistent ctrf.json fails the Oracle and Nop gates, as Terminal-Bench's own validation does
(upstream's validate_ctrf.py, vendored unchanged in backend/vendor/tb_ci/)."""
import json
from datetime import UTC, datetime

import pytest

from app.models import Run, Submission
from app.services import ctrf_validation, harbor_runner
from app.services import submission_service as ss

PYTEST_CTRF = {"results": {"tool": {"name": "pytest"},
                           "summary": {"tests": 2, "passed": 1, "failed": 1, "skipped": 0, "pending": 0, "other": 0},
                           "tests": [{"name": "test_a", "status": "passed", "duration": 0.01},
                                     {"name": "test_b", "status": "failed", "duration": 0.02}]}}


def verifier(tmp_path, ctrf=PYTEST_CTRF, details=True):
    v = tmp_path / "verifier"
    v.mkdir(parents=True)
    if ctrf is not None:
        (v / "ctrf.json").write_text(ctrf if isinstance(ctrf, str) else json.dumps(ctrf))
    if details:
        (v / "reward-details.json").write_text("{}")
    return v


def broken(**change):
    data = json.loads(json.dumps(PYTEST_CTRF))
    for path, value in change.items():
        node = data["results"]
        *head, last = path.split("__")
        for key in head:
            node = node[int(key)] if key.isdigit() else node[key]
        node[int(last) if last.isdigit() else last] = value
    return data


def test_a_good_report_passes_and_a_missing_details_file_is_only_a_warning(tmp_path):
    assert ctrf_validation.check(verifier(tmp_path / "a")) == {"valid": True, "problem": None, "details_warning": None}
    found = ctrf_validation.check(verifier(tmp_path / "b", details=False))
    assert found["valid"] is True and "reward-details.json is missing" in found["details_warning"]


@pytest.mark.parametrize("ctrf,problem", [
    (None, "No CTRF report found"),
    ("{not json", "unreadable or invalid JSON"),
    (broken(summary__passed=2), "CTRF summary.passed does not match"),
    (broken(tests__0__status="ok"), "recognized status"),
    (broken(tests__0__name=""), "nonempty name"),
    (broken(tests__1__duration=-1), "finite nonnegative duration"),
    (broken(tests=[]), "nonempty list"),
    (broken(tool={"name": ""}), "tool.name"),
])
def test_upstreams_rules(tmp_path, ctrf, problem):
    found = ctrf_validation.check(verifier(tmp_path, ctrf))
    assert found["valid"] is False and problem in found["problem"]


def test_a_reward_kit_report_like_the_samples_is_valid(tmp_path):
    rk = {"results": {"tool": {"name": "rewardkit"}, "summary": {"tests": 1, "passed": 1, "failed": 0, "skipped": 0,
          "pending": 0, "other": 0, "start": 0, "stop": 0},
          "tests": [{"name": "odd_length", "status": "passed", "duration": 0, "message": ""}]}}
    assert ctrf_validation.check(verifier(tmp_path, rk))["valid"] is True


def test_a_parsed_trial_carries_the_check_only_when_it_was_graded(tmp_path):
    graded = tmp_path / "graded"
    verifier(graded, ctrf=None)
    (graded / "verifier" / "reward.txt").write_text("1")
    (graded / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": 1.0}}, "agent_result": {}}))
    out = harbor_runner._parse_trial(graded / "result.json", None, None, None)
    assert out.report["ctrf_check"]["valid"] is False
    assert any("the test report is unusable: No CTRF report found" in f for f in out.report["flags"])
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    (crashed / "result.json").write_text(json.dumps({"agent_result": {}}))
    assert "ctrf_check" not in (harbor_runner._parse_trial(crashed / "result.json", None, None, None).report or {})


def run(kind, i, reward, ctrf_check, solution=None):
    report = {"reward_raw": reward, "ctrf": None, "details": None, "checks": None, "worker_error": False,
              "grader_error": None, "flags": [], "facts": None}
    if ctrf_check is not None:
        report["ctrf_check"] = ctrf_check
    return Run(submission_id="s1", kind=kind, run_index=i, status="passed" if reward == 1 else "failed",
               reward=reward, raw_reward=reward, solution=solution, verifier_json=json.dumps(report))


OK = {"valid": True, "problem": None, "details_warning": None}
BAD = {"valid": False, "problem": "No CTRF report found", "details_warning": None}


def submission(tmp_path, runs):
    from tests.test_solution_variants import task
    sub = Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x",
                     extracted_path=str(task(tmp_path)))
    sub.runs = runs
    return sub


def oracle_runs(bad_one=None):
    out = []
    for i in range(6):
        out.append(run("oracle", i, 1, BAD if i == bad_one else OK, solution="1" if i < 3 else "2"))
    return out


def test_one_oracle_run_with_a_broken_report_keeps_the_gate_closed(tmp_path):
    assert ss._oracle_runs_result(submission(tmp_path / "a", oracle_runs())).all_passed is True
    result = ss._oracle_runs_result(submission(tmp_path / "b", oracle_runs(bad_one=4)))
    assert result.all_passed is False and result.status == "failed"
    assert result.report_problems == ["SOLUTION=2 run #5: No CTRF report found"]
    assert [s.passed_runs for s in result.solutions] == [3]  # mini: only the first solution is listed


def test_runs_recorded_before_the_check_are_not_judged(tmp_path):
    old = [run("oracle", i, 1, None, solution="1" if i < 3 else "2") for i in range(6)]
    assert ss._oracle_runs_result(submission(tmp_path, old)).all_passed is True


def test_nop_with_a_broken_report_fails_whatever_its_reward(tmp_path):
    good = ss._nop_stage_result(run("nop", 0, 0, OK))
    assert good.status == "passed"
    bad = ss._nop_stage_result(run("nop", 0, 0, BAD))
    assert bad.status == "failed" and bad.suggested_verdict.verdict == "fake"
    assert "No CTRF report found" in bad.suggested_verdict.reason

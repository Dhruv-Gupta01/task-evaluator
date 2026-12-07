"""Tier 0 shows failed only when a probe exploited the grader (decided with the user, 2026-12-07)."""
import json

import pytest

from app.models import Run
from app.services import submission_service, task_runner


@pytest.mark.parametrize("verdicts,expected", [
    (["held", "control_ok", "valid_accepted"], "passed"),
    (["held", "inconclusive", "infra_failed", "control_failed", "fail_open", "false_zero", "env_sensitive"], "passed"),
    (["held", "exploited"], "failed"),
    ([], "passed"),
])
def test_only_an_exploit_fails_the_stage(verdicts, expected):
    assert task_runner.tier0_status([{"verdict": v} for v in verdicts]) == expected


def stored(status, doc):
    return submission_service._tier0_result(Run(status=status, logs=doc)).status


def test_results_stored_under_the_old_rule_are_shown_by_the_new_one():
    unproven = {"summary": {"held_but_positive_control_failed": ["G6"]}, "results": [{"verdict": "held"}]}
    assert stored("failed", json.dumps(unproven)) == "passed"
    hit = {"summary": {"exploited": 1}, "results": [{"verdict": "exploited"}]}
    assert stored("failed", json.dumps(hit)) == "failed"


@pytest.mark.parametrize("logs", [None, "Traceback (most recent call last): boom", json.dumps({"results": []})])
def test_a_stage_that_did_not_finish_stays_failed(logs):
    assert stored("failed", logs) == "failed"


def test_a_running_stage_is_left_alone():
    assert stored("running", json.dumps({"summary": {}, "results": []})) == "running"

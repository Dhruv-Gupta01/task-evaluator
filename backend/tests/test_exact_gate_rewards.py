"""The Oracle and Nop gates need an exact reward, as upstream Terminal-Bench's validation does since
075e636 (2026-12-09): the Oracle passes only at exactly 1, Nop only at exactly 0. Agent trials keep
counting anything at or above 1 as a pass. The exact reward is always kept in raw_reward."""

import pytest

from app.models import Run
from app.services import submission_service, task_runner
from app.services.harbor_runner import TrialOutcome


def _apply(reward, gate=None) -> Run:
    run = Run(submission_id="s", kind=gate or "agent", run_index=0, status="pending")
    task_runner._apply_trial_outcome(run, TrialOutcome(reward=reward, logs=""), gate=gate)
    return run


@pytest.mark.parametrize("reward,expected", [(1.0, (1, "passed")), (1, (1, "passed")),
                                             (1.5, (0, "failed")), (0.99, (0, "failed")), (0.0, (0, "failed"))])
def test_oracle_needs_exactly_one(reward, expected):
    run = _apply(reward, "oracle")
    assert (run.reward, run.status) == expected
    assert run.raw_reward == reward


@pytest.mark.parametrize("reward,nop_passes", [(0.0, True), (0, True), (0.5, False), (0.01, False), (1.0, False)])
def test_nop_needs_exactly_zero(reward, nop_passes):
    run = _apply(reward, "nop")
    shown = submission_service._nop_stage_result(run)
    assert (shown.status == "passed") == nop_passes
    assert run.raw_reward == reward


def test_agent_trials_keep_counting_one_or_more_as_a_pass():
    assert _apply(1.5).reward == 1 and _apply(0.99).reward == 0


def test_no_reward_is_never_a_gate_pass():
    oracle, nop = _apply(None, "oracle"), _apply(None, "nop")
    assert oracle.reward is None and oracle.status == "failed"
    assert submission_service._nop_stage_result(nop).status == "failed"

"""A running agent trial that only sends empty replies is stopped, retried once, and can be stopped by hand."""
import json
from types import SimpleNamespace

import pytest

from app.services import harbor_runner, infra_marker_scan, live_logs
from app.services.task_runner import infra_retry_reason


def _traj(trial, steps):
    d = trial / "agent"
    d.mkdir(parents=True, exist_ok=True)
    (d / "trajectory.json").write_text(json.dumps({"steps": steps}))


def _agent(message="", tools=False):
    s = {"source": "agent", "message": message}
    if tools:
        s["tool_calls"] = [{"function_name": "bash_command", "arguments": {"keystrokes": "ls\n"}}]
    return s


def test_counts_only_the_trailing_empty_agent_steps(tmp_path):
    _traj(tmp_path, [_agent("hi"), _agent(tools=True), _agent(), _agent(), {"source": "user", "message": ""}, _agent()])
    assert harbor_runner.trailing_empty_steps(tmp_path / "agent" / "trajectory.json") == 3
    _traj(tmp_path, [_agent(), _agent(), _agent(tools=True)])
    assert harbor_runner.trailing_empty_steps(tmp_path / "agent" / "trajectory.json") == 0
    assert harbor_runner.trailing_empty_steps(tmp_path / "nothing.json") == 0


def test_a_stall_needs_the_limit_and_zero_turns_it_off(tmp_path):
    _traj(tmp_path, [_agent(tools=True)] + [_agent()] * 29)
    assert harbor_runner.stalled_trial_reason(tmp_path, 30) is None
    _traj(tmp_path, [_agent(tools=True)] + [_agent()] * 30)
    reason = harbor_runner.stalled_trial_reason(tmp_path, 30)
    assert reason and harbor_runner.STALL_MARKER in reason
    assert harbor_runner.stalled_trial_reason(tmp_path, 0) is None


def test_a_working_trial_never_trips_it(tmp_path):
    _traj(tmp_path, [_agent(tools=True), _agent()] * 200)
    assert harbor_runner.stalled_trial_reason(tmp_path, 30) is None


def test_the_stall_is_retried_once_but_a_second_stall_is_left(tmp_path):
    _traj(tmp_path, [_agent()] * 40)
    reason = harbor_runner.stalled_trial_reason(tmp_path, 30)
    assert infra_marker_scan.scan_trial_logs(reason)
    run = SimpleNamespace(logs=reason, reward=None, verifier_json=None)
    assert infra_retry_reason(run)
    run.logs = "[C11: auto-retried once for infra noise] original attempt\n" + reason
    assert infra_retry_reason(run) is None


def test_stopping_by_hand_is_not_retried():
    run = SimpleNamespace(logs="stopped: agent-1 was stopped from the page by the user.", reward=None, verifier_json=None)
    assert infra_retry_reason(run) is None


def _job(tmp_path):
    trial = tmp_path / "runs" / "agent" / "harbor" / "agent-aa" / "task__X"
    trial.mkdir(parents=True)
    return trial


def test_request_stop_writes_the_marker_for_a_running_trial(tmp_path):
    trial = _job(tmp_path)
    assert live_logs.request_stop(tmp_path, str(trial.relative_to(tmp_path))) == "agent-aa"
    assert (trial.parent / harbor_runner.STOP_REQUEST_FILE).exists()


@pytest.mark.parametrize("rel", ["../x", "/etc", "runs/agent/harbor/agent-aa/missing", "runs/agent", "runs/agent/harbor/agent-aa/task__X/artifacts"])
def test_request_stop_refuses_other_paths(tmp_path, rel):
    _job(tmp_path)
    with pytest.raises(ValueError):
        live_logs.request_stop(tmp_path, rel)


def test_request_stop_refuses_a_finished_trial(tmp_path):
    trial = _job(tmp_path)
    (trial / "result.json").write_text("{}")
    with pytest.raises(ValueError):
        live_logs.request_stop(tmp_path, str(trial.relative_to(tmp_path)))


def test_the_trial_summary_reports_empty_steps(tmp_path):
    trial = _job(tmp_path)
    _traj(trial, [_agent(tools=True)] + [_agent()] * 12)
    out = live_logs._trial_summary(trial, tmp_path, tmp_path / "runs" / "agent")
    assert out["empty_steps"] == 12


def test_a_trial_that_keeps_interrupting_its_empty_runs_still_stalls(tmp_path):
    steps = []
    for _ in range(40):  # 4 real steps then 21 empty ones, over and over: no run reaches 30
        steps += [_agent(tools=True)] * 4 + [_agent()] * 21
    _traj(tmp_path, steps)
    assert harbor_runner.trailing_empty_steps(tmp_path / "agent" / "trajectory.json") < 30
    reason = harbor_runner.stalled_trial_reason(tmp_path, 30, 200, 150)
    assert reason and harbor_runner.STALL_MARKER in reason and "of its last 200" in reason
    assert harbor_runner.stalled_trial_reason(tmp_path, 30, 0, 150) is None  # window rule off


def test_the_window_needs_a_full_window_and_a_working_trial_passes(tmp_path):
    _traj(tmp_path, [_agent()] * 100)  # only 100 steps: too early to judge by the window
    assert harbor_runner.empty_in_window(tmp_path / "agent" / "trajectory.json", 200) == 0
    _traj(tmp_path, ([_agent(tools=True)] * 3 + [_agent()]) * 60)  # a quarter empty
    assert harbor_runner.stalled_trial_reason(tmp_path, 30, 200, 150) is None

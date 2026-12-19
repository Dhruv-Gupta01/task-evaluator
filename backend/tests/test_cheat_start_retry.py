from app.services.task_runner import cheat_start_failure


def test_only_a_trial_that_never_started_is_retried():
    log = "RuntimeError: Failed to start tmux session"
    assert cheat_start_failure(None, 0, log)
    assert cheat_start_failure(None, None, "EnvironmentStartTimeoutError after 600s")
    assert cheat_start_failure(None, 7, log) is None  # it did work: never retried
    assert cheat_start_failure(0.0, 0, log) is None  # it was graded
    assert cheat_start_failure(None, 0, "the model API returned 402") is None  # not a start failure
    assert cheat_start_failure(None, 0, "") is None

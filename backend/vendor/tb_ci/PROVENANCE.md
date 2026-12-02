# Vendored: Terminal-Bench's CTRF report validator

Source: https://github.com/harbor-framework/terminal-bench
Path: `scripts/ci/validate_ctrf.py`
Commit: `3ed8cf9397ba1fd5ae10968cfdc665427ce15c67` (2026-11-30); the file last changed upstream in `6964e925 2026-10-26`.
License: Apache License 2.0 (see upstream repo's `LICENSE`)

Copied verbatim on 2026-12-02. Upstream's hosted validation runs it on every completed Oracle and Nop trial
(`scripts/ci/poll_hosted_jobs.py`, described in `docs/TASK_REVIEW_AUTOMATION.md`): a missing or inconsistent
`ctrf.json` fails the `terminal-bench/validation` status for every task, and a missing `reward-details.json` is a
non-blocking warning. `app/services/ctrf_validation.py` imports `validate_reporting` from this file unchanged, so the
platform's Oracle and Nop gates apply upstream's exact rules. Refresh it with the other vendored files
(`scripts/diff_vendored_checks.py` does not compare this folder; diff it by hand against upstream).

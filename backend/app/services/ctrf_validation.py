"""Is a graded trial's test report usable? Terminal-Bench's own rule (gap 2 of the gap analysis).

Every grading run should leave `/logs/verifier/ctrf.json`: the named tests, each one's status and duration, and summary
counts. Upstream's hosted validation runs `scripts/ci/validate_ctrf.py` on every completed Oracle and Nop trial and fails
the task when the report is missing or inconsistent (no named tests, an unknown status, a non-finite duration, summary
counts that do not add up, or no passed or failed check at all), "even when rewards are otherwise expected". A missing
`reward-details.json` is only a warning there, encouraging Reward Kit.

This uses upstream's validator unchanged (`backend/vendor/tb_ci/validate_ctrf.py`, see PROVENANCE.md there), so the
Oracle and Nop gates here apply exactly upstream's rules: a run with an unusable report does not count as passing.
A trial that never reached grading (no reward) is not checked: it has already failed for that reason."""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path

VENDORED = Path(__file__).resolve().parents[2] / "vendor" / "tb_ci" / "validate_ctrf.py"


@lru_cache(maxsize=1)
def _upstream():
    spec = importlib.util.spec_from_file_location("tb_validate_ctrf", VENDORED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check(verifier_dir: Path) -> dict:
    """{"valid": bool, "problem": str | None, "details_warning": str | None} for one graded trial."""
    try:
        warning = _upstream().validate_reporting(verifier_dir)
    except ValueError as exc:
        return {"valid": False, "problem": str(exc), "details_warning": None}
    return {"valid": True, "problem": None, "details_warning": warning}


def report_ok(verifier: dict | None) -> bool | None:
    """True or False for a run checked when it was recorded; None for a run recorded before this check existed or one
    that never reached grading, which this check does not judge."""
    found = (verifier or {}).get("ctrf_check")
    return None if not isinstance(found, dict) else bool(found.get("valid"))


def problem(verifier: dict | None) -> str | None:
    found = (verifier or {}).get("ctrf_check")
    return found.get("problem") if isinstance(found, dict) and not found.get("valid") else None

"""A named reviewer's ruling on instruction-style failures (a list-shaped instruction, over the word ceiling).

Only these two Static Checks can be ruled on, and only when they are the *only* failures: any other
failing check keeps the card failed. The ruling is kept against a fingerprint of instruction.md, so an
edit to the instruction needs a new look. Same shape as the AI Detection ruling (services/ai_audit.py).
"""
import hashlib
import json
from pathlib import Path

from app.services import ai_audit

STYLE_CHECKS = ("instruction_no_bullets", "instruction_word_count")
KIND = "instruction_style_decision"
decision_error = ai_audit.decision_error
entry = ai_audit.entry


def fingerprint(task_root: Path) -> str:
    path = task_root / "instruction.md"
    return hashlib.sha256(path.read_bytes() if path.is_file() else b"<missing>").hexdigest()


def findings(logs: str | None) -> tuple[list[dict], list[dict]]:
    """(style failures, other failures) from a Static Checks run's logs."""
    try:
        results = json.loads(logs or "{}").get("results", [])
    except ValueError:
        return [], []
    fails = [r for r in results if r.get("severity") == "fail"]
    return ([r for r in fails if r.get("name") in STYLE_CHECKS],
            [r for r in fails if r.get("name") not in STYLE_CHECKS])


def effective(status: str, logs: str | None, decision: dict | None, current_fp: str | None) -> tuple[str, bool]:
    """(status to show, ruling stale). Only an approval on a style-only failure turns the card green."""
    style, other = findings(logs)
    if status != "failed" or not style or not decision:
        return status, False
    if current_fp is None or decision.get("fingerprint") != current_fp:
        return status, True
    if decision.get("ruling") == "approved" and not other:
        return "passed", False
    return status, False

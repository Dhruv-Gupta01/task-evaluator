"""A second opinion on a failed Instruction Sufficiency, Edge Case Coverage or Weak Answer Probe.

Why: both are judged by one cheap model (the judge set in .env), and a cheap model raises false positives. A
person can run the same question on a stronger model (Sonnet by default) after the stage failed. The original
run is never edited; the second opinion is its own stored result beside it, and (decided with the user, 2026-12-07)
the second model decides what the stage shows: no gap found by it means the stage shows passed, and the page says
who cleared it. Both verdicts stay visible, and each gap is marked as raised by both models or by one only.

Edge cases: only the cases the first model called uncovered are asked again, and a case the real grader already
confirmed (a broken answer that still scored 1, `probe.status == "slipped_through"` or `covered_claim_wrong`) stays
uncovered whatever a model says, since running the grader is stronger evidence than any model's opinion.

Weak Answer Probe: the grader's reward of 1 for a changed solution is a fact no model can change. What a model
decided is that the change *breaks a stated rule*, so only that is asked again (variant_probe.review_slipped):
"violation" (a real gap), "allowed" (a false alarm) or "unclear". The stage shows passed only when every slipped
change is judged allowed, with a quote that really is in the agent-visible material.

Rubric Check (added 2026-12-18, decided with the user): `harbor check` is run again, whole, on the stronger model
(Terminus-2 on `anthropic/<model>`, the same rubric as the first run). It is offered when the first run scored
nothing (no `checks`: a cheap model often ends without writing its result file) or reported blocking failures. The
second model's scores then decide what the card shows; each blocking criterion is marked as failed by both models
or by one only (`rubric_agreement`, matched by criterion name).

Anthropic models only, through `llm.factory.get_anthropic_client` (Rubric Check: Terminus-2 with the same model).
"""
from __future__ import annotations

import json
import re

SUFFICIENCY = "sufficiency_second_opinion"
EDGE_CASES = "edge_cases_second_opinion"
WEAK_PROBE = "weak_probe_second_opinion"
RUBRIC_CHECK = "rubric_check_second_opinion"
KINDS = {"sufficiency": SUFFICIENCY, "edge_cases": EDGE_CASES, "weak_probe": WEAK_PROBE, "rubric_check": RUBRIC_CHECK}
_MODEL_RE = re.compile(r"^claude-[A-Za-z0-9][A-Za-z0-9.\-]{0,60}$")
CHOICES = ("claude-sonnet-5-6", "claude-opus-5-6", "claude-fable-5-2", "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5")

# What the stage's own logs call the gaps list; see task_runner.run_sufficiency_check.
_GAPS_HEADER = "Gaps found:"


def valid_model(model: str | None) -> tuple[str | None, str | None]:
    """(model name, error). `anthropic/claude-x` and `claude-x` are both accepted; anything that is not a Claude
    model is refused, since the client is Anthropic's."""
    name = (model or "").strip()
    if name.startswith("anthropic/"):
        name = name[len("anthropic/"):]
    if not _MODEL_RE.match(name):
        return None, "the second opinion runs on an Anthropic model: give a name like claude-sonnet-5-5"
    return name, None


def parse_sufficiency_gaps(logs: str | None) -> list[str]:
    """The gaps the first run listed, read back from its logs text ("Gaps found:" then one "- gap" per line)."""
    if not logs or _GAPS_HEADER not in logs:
        return []
    out: list[str] = []
    for line in logs.split(_GAPS_HEADER, 1)[1].splitlines():
        if line.startswith("- "):
            out.append(line[2:].strip())
        elif not line.strip():
            if out:
                break  # the gap list ends at the first blank line after it
    return [g for g in out if g]


def agreement(first: list[str], second: list[str], grouping: list[list[int]]) -> dict:
    """Which gaps both models raised and which only one did. `grouping` indexes first + second (the numbering
    sufficiency_judge._group_gaps uses). A group with members on both sides is one problem raised twice."""
    both: list[str] = []
    first_only: list[str] = []
    second_only: list[str] = []
    n_first = len(first)
    seen: set[int] = set()
    for members in grouping:
        seen.update(members)
        from_first = [i for i in members if i < n_first]
        from_second = [i - n_first for i in members if i >= n_first]
        if from_first and from_second:
            both.append(second[from_second[0]])
        elif from_second:
            second_only.append(second[from_second[0]])
        elif from_first:
            first_only.append(first[from_first[0]])
    first_only += [first[i] for i in range(n_first) if i not in seen]
    second_only += [second[i - n_first] for i in range(n_first, n_first + len(second)) if i not in seen]
    return {"both": both, "first_only": first_only, "second_only": second_only}


def split_edge_cases(cases: list[dict]) -> tuple[list[dict], list[dict]]:
    """(cases to ask the second model, cases kept uncovered). A case is asked again when the first model called it
    uncovered and no run of the real grader decided it; a case a grader run settled is kept."""
    ask: list[dict] = []
    keep: list[dict] = []
    for c in cases:
        probe = c.get("probe") or {}
        if c.get("covered_claim_wrong") or probe.get("status") == "slipped_through":
            keep.append({"case": c.get("case"), "reason": "confirmed by running the grader: a broken answer still scored 1"})
        elif not c.get("covered") and probe.get("status") != "caught":
            ask.append(c)
    return ask, keep


def edge_status(rechecked: list[dict], kept: list[dict]) -> tuple[str, int, int]:
    """("passed" | "failed", resolved, remaining): the stage passes when no case is left uncovered."""
    resolved = sum(1 for r in rechecked if r.get("covered"))
    remaining = len(kept) + sum(1 for r in rechecked if not r.get("covered"))
    return ("passed" if remaining == 0 else "failed"), resolved, remaining


def slipped_variants(doc: dict | None) -> list[dict]:
    """The changed solutions that still scored 1 in a weak-answer probe's stored result."""
    return [v for v in (doc or {}).get("variants") or [] if v.get("status") == "slipped_through"]


def weak_status(reviews: list[dict]) -> tuple[str, int, int, int]:
    """("passed" | "failed", allowed, violations, unclear): passed only when every slipped change is allowed."""
    counts = {v: sum(1 for r in reviews if r.get("verdict") == v) for v in ("allowed", "violation", "unclear")}
    status = "passed" if reviews and counts["allowed"] == len(reviews) else "failed"
    return status, counts["allowed"], counts["violation"], counts["unclear"]


def rubric_scored(doc: dict | None) -> bool:
    """True when a stored Rubric Check result scored at least one criterion."""
    return any((r or {}).get("checks") for r in (doc or {}).get("results") or [])


def rubric_blocking(doc: dict | None) -> list[str]:
    """The blocking criteria a stored Rubric Check result failed (its `summary`, see vendor_info.rubric_summary)."""
    return list(((doc or {}).get("summary") or {}).get("blocking_fails") or [])


def rubric_needs_opinion(status: str | None, doc: dict | None) -> bool:
    """A finished Rubric Check is worth a second opinion when it scored nothing or failed a blocking criterion."""
    if status not in ("passed", "failed"):
        return False
    return not rubric_scored(doc) or bool(rubric_blocking(doc))


def rubric_agreement(first: dict | None, second: dict | None) -> dict:
    """Blocking criteria failed by both models, by the first only, or by the second only. When the first run scored
    nothing there is nothing to compare, so every failure of the second is "second only"."""
    a, b = rubric_blocking(first), rubric_blocking(second)
    return {
        "both": [n for n in b if n in a],
        "first_only": [n for n in a if n not in b],
        "second_only": [n for n in b if n not in a],
        "first_scored": rubric_scored(first),
    }


def rubric_decides(run) -> bool:
    """A Rubric Check second opinion sets what the card shows only when it finished and scored criteria."""
    return run is not None and run.status in ("passed", "failed") and rubric_scored(read_doc(run.logs))


def read_doc(logs: str | None) -> dict | None:
    """The stored second opinion, or None when absent or unreadable."""
    try:
        doc = json.loads(logs) if logs else None
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def decides(run) -> bool:
    """True when this stored second-opinion Run is a finished verdict that should set the stage's status: it
    finished (passed or failed) and did not stop on an error."""
    if run is None or run.status not in ("passed", "failed"):
        return False
    doc = read_doc(run.logs)
    return bool(doc) and not doc.get("error")

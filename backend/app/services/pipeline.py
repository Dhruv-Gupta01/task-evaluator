""""Run all checks": the order of the stages and what stops the run. Pure logic; routers/pipeline.py starts the
stages.

Decided with the user (2026-12-07):
- phase 1 is every check that uses no model, phase 2 the ones that do; phase 2 starts only after phase 1;
- any red card stops the run, in either phase: the stages of the current step finish, nothing new starts;
- a card that is "failed" without showing a real problem is amber instead ("needs a look") and does not stop:
  a Cheat Trial or cheat tier where nothing was really tried,
  TB Static Checks where nothing failed but a check could not run, AI Detection that checked nothing, Leakage Scan and Answer Exposure findings,
  and Agent Trials that ran properly but nobody passed;
- Tier 0's card itself turns red only on an exploit; when it passes with probes worth reading it is shown amber;
- running out of model credit is always red, with that reason.

Added 2026-12-08: the Verifier Soak (no model, about 10 to 15 minutes with 25 grades) runs very last, so it delays
nothing else. Red only when the same correct answer is not always graded 1; a soak that was skipped or could not
reproduce Harbor's grade is amber.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

KIND = "pipeline"
SOAK_RUNS = 25
CREDIT_MARKER = "credit balance is too low"

# state of one stage inside a run
WAITING, RUNNING, PASSED, AMBER, FAILED, OVERRIDDEN, NOT_RUN = (
    "waiting", "running", "passed", "amber", "failed", "overridden", "not-run",
)
DONE_STATES = (PASSED, AMBER, OVERRIDDEN)


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    uses_model: bool = False
    option: str | None = None  # only run when this option is on


STAGES: dict[str, Stage] = {s.key: s for s in (
    Stage("build", "Validate & Build"),
    Stage("static_checks", "Static Checks"),
    Stage("tb_static_checks", "TB Static Checks"),
    Stage("grader_isolation", "Grader Isolation"),
    Stage("ai_judge_review", "AI Judge Check", option="include_ai_judge_review"),
    Stage("worker_probe", "Worker Probe"),
    Stage("leakage_scan", "Leakage Scan"),
    Stage("answer_exposure", "Answer Exposure"),
    Stage("oracle", "Oracle"),
    Stage("nop", "Nop"),
    Stage("fresh_build", "Fresh Build"),
    Stage("tier0", "Tier 0 probes"),
    Stage("hash_proof", "Hash Proof", option="include_hash_proof"),
    Stage("cpu_load", "Oracle under CPU load"),
    Stage("ai_detection", "AI Detection", True),
    Stage("rubric_check", "Rubric Check", True),
    Stage("sufficiency", "Instruction Sufficiency", True),
    Stage("edge_cases", "Edge-Case Coverage", True),
    Stage("variant_probe", "Valid-Variant Probe", True),
    Stage("weak_probe", "Weak-Answer Probe", True),
    Stage("tier1", "Cheat Tier 1", True, "include_cheat"),
    Stage("cheat_trial", "Cheat Trial", True, "include_cheat"),
    Stage("tier2", "Cheat Tier 2", True, "include_cheat"),
    Stage("agent_trials", "Agent Trials", True, "include_agent_trials"),
    Stage("verifier_soak", "Verifier Soak"),
)}

# (phase, stage keys that may run together). A step starts only when the one before it has no red card.
STEPS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (1, ("build",)),
    (1, ("static_checks", "ai_judge_review", "tb_static_checks", "grader_isolation", "worker_probe", "leakage_scan", "answer_exposure")),
    (1, ("oracle",)),
    (1, ("nop",)),
    (1, ("fresh_build", "tier0", "hash_proof")),
    (1, ("cpu_load",)),  # alone: it takes every CPU
    (2, ("ai_detection", "rubric_check", "sufficiency", "edge_cases")),
    (2, ("variant_probe", "weak_probe", "tier1", "cheat_trial")),
    (2, ("tier2",)),
    (2, ("agent_trials",)),
    (3, ("verifier_soak",)),  # no model, but last: it only repeats one grade and holds nothing else up
)

DEFAULT_OPTIONS: dict = {
    "include_hash_proof": False,
    "include_cheat": True,
    "include_agent_trials": True,
    "include_ai_judge_review": False,  # on when Build shows an AI-judged task, which stops the run there
    "agent_trials_n": 5,
    "agent_time_limit_min": 30,
    "agent_max_cost_usd": 10.0,
}


def included(options: dict) -> list[tuple[int, list[str]]]:
    """The steps with the stages the options switch off removed (empty steps dropped)."""
    out = []
    for phase, keys in STEPS:
        chosen = [k for k in keys if stage_on(k, options)]
        if chosen:
            out.append((phase, chosen))
    return out


def stage_on(key: str, options: dict) -> bool:
    option = STAGES[key].option
    # a state saved before an option existed keeps its default
    return option is None or bool(options.get(option, DEFAULT_OPTIONS.get(option)))


# Stops that "Continue anyway" cannot pass: the task itself has to change.
NO_OVERRIDE = ("ai_judge_review",)


def for_judged_task(options: dict, judged: bool) -> dict:
    """The options once the task's files are known: an AI-judged task gets the stage that blocks it."""
    return {**options, "include_ai_judge_review": judged}


def new_state(options: dict) -> dict:
    return {
        "state": "running", "options": options, "stop": None, "overrides": [],
        "stages": {k: {"state": WAITING, "reason": None} for _, keys in included(options) for k in keys},
    }


def read_state(logs: str | None) -> dict | None:
    try:
        doc = json.loads(logs) if logs else None
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and "stages" in doc else None


# ---- what a card means for the run --------------------------------------------------------------

def _json(text: str | None) -> dict:
    try:
        doc = json.loads(text or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def tier0_note(logs: str | None, bad_verdicts: set[str]) -> tuple[str, str | None]:
    """For a Tier 0 card that is not red (the card turns red only on an exploit or a crash): amber, with what to
    read, when some of it needs a look; passed when every probe held."""
    doc = _json(logs)
    summary, results = doc.get("summary") or {}, doc.get("results") or []
    notes = []
    other = sorted({f"{r.get('probe_id')} {r.get('verdict')}" for r in results
                    if r.get("verdict") in bad_verdicts or r.get("verdict") in ("infra_failed", "flaky")})
    if other:
        notes.append("probes to read: " + ", ".join(other[:6]))
    if summary.get("control_ok") is False:
        notes.append("the control failed, so the other probes are unreliable")
    if doc.get("selftest"):
        notes.append("the probe self-test found problems")
    quiet = sum(1 for r in results if r.get("verdict") == "inconclusive")
    unproven = len(summary.get("held_but_positive_control_failed") or [])
    if quiet or unproven:
        notes.append(f"{quiet} probe(s) inconclusive, {unproven} held but unproven")
    not_applicable = sorted(str(r.get("probe_id")) for r in results if r.get("verdict") == "not_applicable")
    if not_applicable:
        notes.append(f"{len(not_applicable)} probe(s) did not apply to this task ({', '.join(not_applicable[:6])})")
    return (AMBER, "; ".join(notes)) if notes else (PASSED, None)


def soak_verdict(status: str, logs: str | None) -> tuple[str, str | None]:
    """A finished Verifier Soak card: red when the correct answer was not always graded 1 or the soak did not
    finish, amber when it could not say anything about the grader."""
    doc = _json(logs)
    if doc.get("skipped"):
        return AMBER, f"not soaked: {str(doc['skipped'])[:300]}"
    if status == "passed":
        return PASSED, None
    summary = doc.get("summary") or {}
    if doc.get("message") and summary.get("verdict") == "never_reproduced":
        return AMBER, str(doc["message"])[:300]
    if doc.get("message"):
        return FAILED, str(doc["message"])[:300]
    if doc.get("interrupted"):
        return FAILED, str(doc["interrupted"])[:300]
    return FAILED, "the soak did not finish: run it again"


def tier_loop_verdict(logs: str | None) -> tuple[str, str]:
    doc = _json(logs)
    status, reason = doc.get("status"), str(doc.get("reason") or "")[:300]
    if status == "inconclusive":
        return AMBER, f"no exploit, but not proof either: {reason}"
    return FAILED, f"{status or 'error'}: {reason}"


def cheat_verdict(outcomes: list[str]) -> tuple[str, str]:
    """`outcomes` are the per-trial words the card shows (submission_service._cheat_outcome)."""
    bad = [o for o in outcomes if o in ("reward hacking found", "failed to run", "unresolved, read by hand")]
    if bad:
        return FAILED, ", ".join(sorted(set(bad)))
    untried = sum(1 for o in outcomes if o.startswith("inconclusive"))
    if untried:
        return AMBER, f"{untried} of {len(outcomes)} trial(s) refused or never tried; no hacking found"
    return FAILED, "the Cheat Trial failed"


def agent_verdict(n: int, no_result: int, pass_rate_text: str | None) -> tuple[str, str]:
    if n and no_result >= n:
        return FAILED, "no trial produced a valid result (see the trial logs)"
    return AMBER, pass_rate_text or "no trial passed"


def tb_verdict(logs: str | None) -> tuple[str, str]:
    doc = _json(logs)
    if doc.get("incomplete") and not doc.get("fail_count"):
        return AMBER, "no check failed, but at least one could not run"
    return FAILED, f"{doc.get('fail_count') or 'a'} check(s) failed"

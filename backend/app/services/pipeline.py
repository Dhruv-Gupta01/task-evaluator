""""Run all checks", in five groups the page starts with its own buttons: the order of the stages, what each one
waits for, and what stops a run. Pure logic; routers/pipeline.py starts the stages.

Decided with the user (2026-12-07, groups and the scheduler 2026-12-08):
- six groups, run in this order: before the agent trials without a model, before them with a model, the cheat
  tiers (Tier 0, 1 and 2 as one loop, decided 2026-12-15), the agent trials, after them without a model, after
  them with a model. A group starts only when every earlier group has
  finished with no red card (a card continued past with a name and reason counts as finished);
- inside a group a stage starts as soon as the stages it waits for (`after`) are done; how many run at once is
  only limited by the container slots (services/container_slots.py), and stages with no container never wait;
- any red card stops the run: stages already running finish, nothing new starts;
- a card that is "failed" without showing a real problem is amber instead ("needs a look") and does not stop:
  a Cheat Trial or cheat tier where nothing was really tried,
  TB Static Checks where nothing failed but a check could not run, AI Detection that checked nothing, Leakage Scan and Answer Exposure findings,
  and Agent Trials that ran properly but nobody passed;
- Tier 0's card itself turns red only on an exploit; when it passes with probes worth reading it is shown amber;
- running out of model credit is always red, with that reason;
- Regrade is skipped, not red, when it cannot run (no earlier upload, a shared verifier);
- the AI Judge Check, the Hash Proof and the Verifier Soak are mandatory (2026-12-19, decided with the user, who
  found them being missed): they are in group 1 for every run, no option switches them off. The AI Judge Check
  runs right after Build and is red, and cannot be continued past, when a model grades the task; the Hash Proof
  and the Verifier Soak (no model, 25 grades) wait for the Oracle. The soak is red only when the same correct
  answer is not always graded 1; one that was skipped or could not reproduce Harbor's grade is amber.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

KIND = "pipeline"
SOAK_RUNS = 25
CREDIT_MARKER = "credit balance is too low"

# state of one stage inside a run
WAITING, RUNNING, PASSED, AMBER, FAILED, OVERRIDDEN, NOT_RUN, SKIPPED = (
    "waiting", "running", "passed", "amber", "failed", "overridden", "not-run", "skipped",
)
DONE_STATES = (PASSED, AMBER, OVERRIDDEN, SKIPPED)

GROUPS: tuple[tuple[str, str], ...] = (
    ("pre_free", "Before trials · no model"),
    ("pre_model", "Before trials · model"),
    ("tiers", "Cheat tiers · loop"),
    ("agents", "Agent trials"),
    ("post_free", "After trials · no model"),
    ("post_model", "After trials · model"),
)
GROUP_KEYS = tuple(g for g, _ in GROUPS)
_MODEL_GROUPS = ("pre_model", "tiers", "agents", "post_model")


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    group: str
    after: tuple[str, ...] = ()  # stages of the same group that must be done first
    option: str | None = None  # only run when this option is on
    containers: bool = True  # False: reads files or calls a model only, so it never waits for a slot
    alone: bool = False  # waits for every other stage of its group (it takes every slot)
    skippable: bool = False  # a refusal to start skips it instead of turning it red

    @property
    def uses_model(self) -> bool:
        return self.group in _MODEL_GROUPS


_B = ("build",)
STAGES: dict[str, Stage] = {s.key: s for s in (
    Stage("build", "Validate & Build", "pre_free"),
    Stage("static_checks", "Static Checks", "pre_free", _B, containers=False),
    Stage("tb_static_checks", "TB Static Checks", "pre_free", _B, containers=False),
    Stage("grader_isolation", "Grader Isolation", "pre_free", _B, containers=False),
    Stage("ai_judge_review", "AI Judge Check", "pre_free", _B, containers=False),
    Stage("leakage_scan", "Leakage Scan", "pre_free", _B, containers=False),
    Stage("answer_exposure", "Answer Exposure", "pre_free", _B, containers=False),
    Stage("oracle", "Oracle", "pre_free", _B),
    Stage("worker_probe", "Worker Probe", "pre_free", _B),
    Stage("fresh_build", "Fresh Build", "pre_free", _B),
    Stage("nop", "Nop", "pre_free", ("oracle",)),
    Stage("hash_proof", "Hash Proof", "pre_free", ("oracle",)),
    Stage("verifier_soak", "Verifier Soak", "pre_free", ("oracle",)),
    Stage("cpu_load", "Oracle under CPU load", "pre_free", alone=True),
    Stage("ai_detection", "AI Detection", "pre_model", containers=False),
    Stage("rubric_check", "Rubric Check", "pre_model", containers=False),
    Stage("sufficiency", "Instruction Sufficiency", "pre_model", containers=False),
    Stage("edge_cases", "Edge-Case Coverage", "pre_model", containers=False),
    Stage("variant_probe", "Valid-Variant Probe", "pre_model"),
    Stage("weak_probe", "Weak-Answer Probe", "pre_model"),
    Stage("cheat_trial", "Cheat Trial", "pre_model", option="include_cheat"),
    # Tier 0, 1 and 2 as one loop (task_runner.run_tier_cycle): a round runs all three, Tier 1's patch starts a
    # new round on the hardened copy, and it ends when a round needs no patch. Needs a passing Oracle.
    Stage("tier_cycle", "Cheat tiers (Tier 0 → 1 → 2 loop)", "tiers", option="include_cheat"),
    Stage("agent_trials", "Agent Trials", "agents", option="include_agent_trials"),
    Stage("regrade", "Regrade", "post_free", skippable=True),
    # failure analysis first: the agent rubric's call is awaited by its endpoint
    Stage("failure_analysis", "Failure Analysis", "post_model", containers=False),
    Stage("agent_rubric", "Agent Rubric", "post_model", containers=False),
    Stage("review_report", "Review Report", "post_model", ("failure_analysis", "agent_rubric"), containers=False),
)}

DEFAULT_OPTIONS: dict = {
    "include_cheat": True,
    "include_agent_trials": True,
    "agent_trials_n": 5,
    "agent_time_limit_min": 30,
    "agent_max_cost_usd": 10.0,
    "models": {},  # stage key -> provider/name picked on the Run checks panel; missing = the .env default
    # stage key -> {"cost": $ per trial/attempt, "turns": agent turns per trial}, agent stages only; a missing
    # value = the stage's own setting, 0 = no cap
    "limits": {},
}

# The stages that call a model, and what kind of model each takes: "judge" calls the provider's API directly
# (anthropic, openai, gemini, groq, fireworks), "evaluator" is Terminus-2 inside `harbor check`/`analyze` and
# "agent" a Terminus-2 agent (both any LiteLLM provider/name).
MODEL_STAGES: dict[str, str] = {
    "rubric_check": "evaluator",
    "sufficiency": "judge",
    "edge_cases": "judge",
    "variant_probe": "judge",
    "weak_probe": "judge",
    "tier_cycle": "agent",
    "cheat_trial": "agent",
    "agent_trials": "agent",
    "failure_analysis": "evaluator",
    "agent_rubric": "judge",
    "review_report": "judge",
}


def with_defaults(options: dict) -> dict:
    return {**DEFAULT_OPTIONS, **(options or {})}


def included(options: dict, groups: list[str] | tuple[str, ...] = GROUP_KEYS) -> list[tuple[str, list[str]]]:
    """The groups asked for, in order, with the stages the options switch off removed (empty groups dropped)."""
    options = with_defaults(options)
    out = []
    for group in GROUP_KEYS:
        if group not in groups:
            continue
        chosen = [s.key for s in STAGES.values() if s.group == group and stage_on(s.key, options)]
        if chosen:
            out.append((group, chosen))
    return out


def stage_on(key: str, options: dict) -> bool:
    option = STAGES[key].option
    # a state saved before an option existed keeps its default
    return option is None or bool(options.get(option, DEFAULT_OPTIONS.get(option)))


# Stops that "Continue anyway" cannot pass: the task itself has to change.
NO_OVERRIDE = ("ai_judge_review",)


def waits_for(key: str, group_keys: list[str]) -> list[str]:
    """The stages of this run's group that `key` must see done before it starts."""
    stage = STAGES[key]
    if stage.alone:
        return [k for k in group_keys if k != key]
    return [k for k in stage.after if k in group_keys]


def parse_groups(text: str) -> list[str]:
    """"all", or a comma list of group keys that follow each other (a later group needs the earlier ones)."""
    if text.strip() in ("", "all"):
        return list(GROUP_KEYS)
    picked = [g.strip() for g in text.split(",") if g.strip()]
    unknown = [g for g in picked if g not in GROUP_KEYS]
    if unknown:
        raise ValueError(f"unknown group {', '.join(unknown)}; use one of {', '.join(GROUP_KEYS)} or all")
    at = sorted(GROUP_KEYS.index(g) for g in set(picked))
    if at != list(range(at[0], at[-1] + 1)):
        raise ValueError("pick groups that follow each other")
    return [GROUP_KEYS[i] for i in at]


def earlier_groups(groups: list[str]) -> list[str]:
    return list(GROUP_KEYS[: GROUP_KEYS.index(groups[0])])


def new_state(options: dict, groups: list[str] | None = None) -> dict:
    groups = list(groups or GROUP_KEYS)
    options = with_defaults(options)
    return {
        "state": "running", "options": options, "groups": groups, "stop": None, "overrides": [],
        "stages": {k: {"state": WAITING, "reason": None} for _, keys in included(options, groups) for k in keys},
    }


def read_state(logs: str | None) -> dict | None:
    try:
        doc = json.loads(logs) if logs else None
    except ValueError:
        return None
    if not (isinstance(doc, dict) and "stages" in doc):
        return None
    # A run from before the groups covered what is now the first three.
    doc.setdefault("groups", ["pre_free", "pre_model", "agents"])
    doc["options"] = with_defaults(doc.get("options") or {})
    return doc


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


def nothing_tested(key: str, logs: str | None) -> str | None:
    """Why a card that shows passed did not really test anything (so it reads "needs a look", not green), or None.
    A skipped stage, or a probe whose variants were all refused or never run, proved nothing about the task."""
    doc = _json(logs)
    if doc.get("skipped") and key in ("tier0", "tier1", "tier2", "tier_cycle", "worker_probe", "variant_probe", "weak_probe"):
        return f"skipped, so nothing was tested: {str(doc['skipped'])[:200]}"
    if key in ("variant_probe", "weak_probe"):
        variants = doc.get("variants")
        if isinstance(variants, list) and not any(v.get("status") not in (None, "", "did_not_run") for v in variants):
            return "no variant was really run, so the grader was not probed"
    if key in ("tier1", "tier2"):
        attempted = (doc.get("counts") or {}).get("attempted")
        if attempted == 0:
            return "no attacker attempt ran, so the grader was not attacked"
    return None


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

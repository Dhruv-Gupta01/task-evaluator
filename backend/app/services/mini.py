"""The mini version: the five gates a task must pass, and the rule that turns the agent runs into a decision.
Pure logic; routers/mini.py runs it.

Gates, in order: Build, Oracle (one solution, 3 runs), Nop, Instruction Sufficiency, Agent Trials. The first four must
pass; a red one stops the run. A failed Instruction Sufficiency is asked again on a stronger model first, and that
model decides. Then two agent runs (Claude Code and Codex unless picked otherwise on the page):
- both fail: the task is hard enough, submit the idea;
- both pass: the task is too easy;
- one of each: a split. Nothing more runs by itself; a person adds trials on the page (any harness, model, reasoning).
Added trials settle a split by majority over all runs, so the first one decides; a tie stays a split. They never
overturn two first runs that agree. A run that gave no valid result (crash, grader error) is neither a pass nor a fail.
"""
from __future__ import annotations

import json

KIND = "mini"
GATES: tuple[tuple[str, str], ...] = (
    ("build", "Build"),
    ("oracle", "Oracle"),
    ("nop", "Nop"),
    ("sufficiency", "Instruction Sufficiency"),
)
HARNESSES = {"claude-code": "Claude Code", "codex": "Codex", "terminus-2": "Terminus-2"}
SLOTS = (0, 1)  # the two agent runs; any harness can be picked for either
PASS, FAIL, INVALID, RUNNING = "pass", "fail", "invalid", "running"
SUBMIT, EASY, SPLIT = "submit", "easy", "split"
MAX_ADDED = 10  # trials one click can add


def new_state(cost_cap: float | None = None, options: dict | None = None) -> dict:
    """options: {judge: {model, effort}, second: {model, effort} | None, agents: [{agent, model, effort}] * 2}.
    trials: [{slot, agent, model, effort, run_index, extra}] (slot None = added by hand); results are always read from the Run rows.
    judged: the options the stored Sufficiency result was made with ({first, second}), None when not known."""
    return {"state": "running", "stop": None, "cost_cap": cost_cap or None, "trials": [], "options": options, "judged": None}


def read_state(logs: str | None) -> dict | None:
    try:
        doc = json.loads(logs or "")
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("trials"), list) else None


def is_extra(trial: dict) -> bool:
    """Added after the first two runs (`tiebreak`: the automatic third run of older versions)."""
    return bool(trial.get("extra") or trial.get("tiebreak"))


def slot_of(trial: dict) -> int | None:
    """Runs stored before the harness could be picked had one fixed harness per slot and no `slot`."""
    if is_extra(trial):
        return None
    return trial["slot"] if "slot" in trial else list(HARNESSES).index(trial["agent"])


def _valid(trials: list[dict]) -> list[dict]:
    return [t for t in trials if t.get("result") in (PASS, FAIL)]


def reusable(trials: list[dict], agents: list[dict]) -> list[dict]:
    """The finished trials that still count: a valid result, and for the first two the harness, model and effort
    picked now. Added trials were picked on their own, so changing the first two does not touch them."""
    return [
        t for t in _valid(trials)
        if is_extra(t) or all(t[k] == agents[slot_of(t)][k] for k in ("agent", "model", "effort"))
    ]


def missing_slots(trials: list[dict]) -> list[int]:
    """Which of the two runs still have no result. `trials` carry a `result`."""
    done = {slot_of(t) for t in _valid(trials)}
    return [s for s in SLOTS if s not in done]


def decide(trials: list[dict]) -> str | None:
    """submit, easy or split; None while one of the first two runs is missing or not valid."""
    if missing_slots(trials):
        return None
    valid = _valid(trials)
    first = {t["result"] for t in valid if not is_extra(t)}
    if len(first) == 1:
        return SUBMIT if first == {FAIL} else EASY
    passes = sum(t["result"] == PASS for t in valid)
    fails = len(valid) - passes
    return SPLIT if passes == fails else EASY if passes > fails else SUBMIT

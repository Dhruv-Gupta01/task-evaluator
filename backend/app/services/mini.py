"""The mini version: the five gates a task must pass, and the rule that turns the agent runs into a decision.
Pure logic; routers/mini.py runs it.

Gates, in order: Build, Oracle (one solution, 3 runs), Nop, Instruction Sufficiency, Agent Trials. The first four must
pass; a red one stops the run. A failed Instruction Sufficiency is asked again on a stronger model first, and that
model decides. Then two agent runs (Claude Code and Codex unless picked otherwise on the page):
- both fail: the task is hard enough, submit the idea;
- both pass: the task is too easy;
- one of each: one more trial, of the agent that passed (was the pass luck?). It decides: fail = submit, pass = easy.
A run that gave no valid result (crash, grader error) is neither a pass nor a fail; it has to be repeated.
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
SUBMIT, EASY = "submit", "easy"


def new_state(cost_cap: float | None = None, options: dict | None = None) -> dict:
    """options: {judge: {model, effort}, second: {model, effort} | None, agents: [{agent, model, effort}] * 2}.
    trials: [{slot, agent, model, effort, run_index, tiebreak}]; results are always read from the Run rows.
    judged: the options the stored Sufficiency result was made with ({first, second}), None when not known."""
    return {"state": "running", "stop": None, "cost_cap": cost_cap or None, "trials": [], "options": options, "judged": None}


def read_state(logs: str | None) -> dict | None:
    try:
        doc = json.loads(logs or "")
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("trials"), list) else None


def slot_of(trial: dict) -> int:
    """Runs stored before the harness could be picked had one fixed harness per slot and no `slot`."""
    return trial["slot"] if "slot" in trial else list(HARNESSES).index(trial["agent"])


def reusable(trials: list[dict], agents: list[dict]) -> list[dict]:
    """The finished trials that still answer the question asked: a valid result, from the harness, model and effort
    picked now. The extra run of a split only counts together with the pair it was run for."""
    good = [
        t for t in trials
        if t.get("result") in (PASS, FAIL) and all(t[k] == agents[slot_of(t)][k] for k in ("agent", "model", "effort"))
    ]
    pair = [t for t in good if not t.get("tiebreak")]
    return good if {slot_of(t) for t in pair} == set(SLOTS) else pair


def missing_slots(trials: list[dict]) -> list[int]:
    """Which of the two runs still have no result. `trials` carry a `result`."""
    done = {slot_of(t) for t in trials if not t.get("tiebreak") and t.get("result") in (PASS, FAIL)}
    return [s for s in SLOTS if s not in done]


def decide(trials: list[dict]) -> tuple[str | None, int | None]:
    """(decision, slot to run once more). Both None while a run of the first pair is missing or not valid."""
    pair = {slot_of(t): t["result"] for t in trials if not t.get("tiebreak") and t.get("result") in (PASS, FAIL)}
    if set(pair) != set(SLOTS):
        return None, None
    results = set(pair.values())
    if results == {FAIL}:
        return SUBMIT, None
    if results == {PASS}:
        return EASY, None
    third = next((t["result"] for t in trials if t.get("tiebreak") and t.get("result") in (PASS, FAIL)), None)
    if third is None:
        return None, next(s for s, r in pair.items() if r == PASS)
    return (EASY if third == PASS else SUBMIT), None

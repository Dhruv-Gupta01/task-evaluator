"""The mini version: the five gates a task must pass, and the rule that turns the agent runs into a decision.
Pure logic; routers/mini.py runs it.

Gates, in order: Build, Oracle (one solution, 3 runs), Nop, Instruction Sufficiency, Agent Trials. The first four must
pass; a red one stops the run. Then one run of Claude Code and one of Codex:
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
AGENT_LABELS = {"claude-code": "Claude Code", "codex": "Codex"}
PASS, FAIL, INVALID, RUNNING = "pass", "fail", "invalid", "running"
SUBMIT, EASY = "submit", "easy"


def new_state(cost_cap: float | None = None) -> dict:
    # trials: [{agent, model, effort, run_index, tiebreak}], results are always read from the Run rows
    return {"state": "running", "stop": None, "cost_cap": cost_cap or None, "trials": []}


def read_state(logs: str | None) -> dict | None:
    try:
        doc = json.loads(logs or "")
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("trials"), list) else None


def missing_agents(trials: list[dict]) -> list[str]:
    """Which agents of the first pair still need a run. `trials` carry a `result`."""
    done = {t["agent"] for t in trials if not t.get("tiebreak") and t.get("result") in (PASS, FAIL)}
    return [a for a in AGENT_LABELS if a not in done]


def decide(trials: list[dict]) -> tuple[str | None, str | None]:
    """(decision, agent to run once more). Both None while a run of the first pair is missing or not valid."""
    pair = {t["agent"]: t["result"] for t in trials if not t.get("tiebreak") and t.get("result") in (PASS, FAIL)}
    if set(pair) != set(AGENT_LABELS):
        return None, None
    results = set(pair.values())
    if results == {FAIL}:
        return SUBMIT, None
    if results == {PASS}:
        return EASY, None
    third = next((t["result"] for t in trials if t.get("tiebreak") and t.get("result") in (PASS, FAIL)), None)
    if third is None:
        return None, next(a for a, r in pair.items() if r == PASS)
    return (EASY if third == PASS else SUBMIT), None

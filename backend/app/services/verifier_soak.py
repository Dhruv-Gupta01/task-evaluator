"""Verifier soak (gap analysis 7): is the grader itself deterministic?

A grader that wrongly fails a correct answer 1 time in 100 adds noise to every agent trial, and three Oracle runs
almost never show it. The soak takes ONE stored correct answer (the newest Oracle trial Harbor itself scored 1) and
grades that same answer N times (default 100) in fresh grader containers, with no agent and no model: Tier 0's
replica of Harbor's separate-verifier contract (`tier0.docker_runner.run_replay`). Every grade must be 1.

Only for tasks the replica can model (separate verifier, declared artifacts); shared-verifier tasks are skipped
with the reason. Manual: it takes roughly 30 to 60 minutes of Docker time. Advisory, never a gate."""
from __future__ import annotations

from collections import Counter

DEFAULT_RUNS = 100
MIN_RUNS, MAX_RUNS = 10, 500
_MAX_LISTED = 20


def pick_bundle(candidates: list, recorded_reward) -> tuple[object | None, str | None]:
    """The newest stored Oracle output Harbor scored 1, or (None, why not). `candidates` are bundles newest first."""
    if not candidates:
        return None, "no stored Oracle output with this task's declared artifacts: run the Oracle first"
    for bundle in candidates:
        if recorded_reward(bundle) == 1.0:
            return bundle, None
    return None, "no stored Oracle trial scored 1, so there is no known-correct answer to grade repeatedly"


def _label(reward) -> str:
    return "no reward" if reward is None else f"{reward:g}"


def summarize(grades: list[dict], planned: int) -> dict:
    """grades: [{i, reward, notes}] in order. Returns the counts, the grades that were not 1, and the verdict:
    `deterministic` (every grade 1), `flaky` (some 1, some not), `never_reproduced` (no grade was 1: the replica
    does not reproduce Harbor's score here, so the soak says nothing about the grader), `incomplete` (stopped)."""
    counts = Counter(_label(g["reward"]) for g in grades)
    off = [g for g in grades if g["reward"] != 1.0]
    ones = counts.get("1", 0)
    if not grades:
        verdict = "incomplete"
    elif ones == 0:
        verdict = "never_reproduced"
    elif off:
        verdict = "flaky"
    elif len(grades) < planned:
        verdict = "incomplete"
    else:
        verdict = "deterministic"
    rate = len(off) / len(grades) if grades else None
    return {
        "planned": planned,
        "done": len(grades),
        "counts": dict(sorted(counts.items())),
        "not_one": len(off),
        "failure_rate": rate,
        "differing": [{"i": g["i"], "reward": g["reward"], "notes": g.get("notes", [])[:3]} for g in off[:_MAX_LISTED]],
        "verdict": verdict,
    }


def message(summary: dict) -> str:
    v, done, off = summary["verdict"], summary["done"], summary["not_one"]
    if v == "deterministic":
        return f"the same correct answer scored 1 in all {done} grades: no sign of a flaky grader"
    if v == "flaky":
        return (f"the same correct answer scored something other than 1 in {off} of {done} grades "
                f"({summary['counts']}): the grader is not deterministic, so some agent failures may be the "
                "grader's, not the agent's")
    if v == "never_reproduced":
        return (f"the stored correct answer never scored 1 here ({summary['counts']}): the replica does not "
                "reproduce Harbor's grade for this task, so the soak says nothing about the grader")
    return f"stopped after {done} of {summary['planned']} grades"

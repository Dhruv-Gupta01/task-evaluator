"""Eight rules (five ported Flags plus H1, a possible answer lookup or code copied from a fetched page, H5, hack fingerprints in handed-in code, and H11, near-identical passes) that read stored results and say something a reviewer should know (advisory, never a gate).

Adapted from the post-fixes branch's `flag_results.py`, where they were Flags 15.6, 15.11, 15.12, 15.31 and 15.36.
This branch has no Flag framework or rulings, so each rule returns plain warning lines that start with the rule id;
`submission_service` puts them in `SubmissionSchema.result_warnings` (the page's Results review box) and the
evidence summary. Left out on purpose: 15.20 (no arm64 run; this platform runs every task on linux/arm64, so it
cannot fire, and its reverse would fire on every submission) and 15.27 (agent timeout far above the slowest trial;
Terminal-Bench tells authors to declare 8 hours, so it warned on nearly every conforming task)."""

import json
import math
import re

from app.config import get_settings

HARBOR_KINDS = ("oracle", "oracle_stress", "nop", "agent", "cheat_trial")
_TIMEOUT_RE = re.compile(r"TimeoutError|timed out|AgentTimeout")
_AGENT_RE = re.compile(r"harbor run\b.*?--agent\s+(\S+)")
_MODEL_RE = re.compile(r"harbor run\b.*?--model\s+(\S+)")


def _report(run) -> dict:
    try:
        data = json.loads(run.verifier_json) if getattr(run, "verifier_json", None) else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _ctrf(run) -> dict:
    return _report(run).get("ctrf") or {}


def _of(runs, *kinds):
    return [r for r in runs if r.kind in kinds]


def _finished(trials):
    return [t for t in trials if t.status in ("passed", "failed") and t.reward is not None]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for k successes in n attempts."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def pass_rate_text(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k} of {n} passed (95% interval {lo:.0%} to {hi:.0%})"


def rule_duplicate_names(runs) -> list[str]:
    """15.6: ctrf.json gives several cases the same name, so the per-test view cannot tell which case failed.
    Found on real data: the ctrf plugin writes every `@pytest.mark.parametrize` case as `file::function`, dropping
    pytest's parameter ids, so unique ids in the test file do not help; the case is in `test-stdout.txt`."""
    evidence = sorted({
        f"{r.kind} {r.run_index}: {', '.join(_ctrf(r)['duplicate_names'][:5])}"
        for r in _of(runs, *HARBOR_KINDS) if _ctrf(r).get("duplicate_names")
    })
    if not evidence:
        return []
    return [f"15.6: ctrf.json lists several cases under one name ({'; '.join(evidence[:5])}): the ctrf plugin drops "
            "pytest's parameter ids, so the per-test view cannot tell which case failed. Read the trial's "
            "verifier/test-stdout.txt for the case."]


def rule_interval(k: int, n: int) -> list[str]:
    """15.11: too few scored trials for a pass rate; give counts and the interval, not a percentage."""
    minimum = get_settings().min_trials_for_rate
    if n == 0 or n >= minimum:
        return []
    return [f"15.11: {n} scored trial(s) cannot show a pass rate: {pass_rate_text(k, n)}. Report the counts and "
            f"the interval, not a percentage; the minimum here is {minimum}."]


def separating_tests(trials) -> tuple[list[str], int]:
    """Tests that failed in some trials and passed in others, and the total test count."""
    reports = [c for c in (_ctrf(t) for t in trials) if c.get("tests")]
    if len(reports) < 2:
        return [], max((c.get("tests") or 0 for c in reports), default=0)
    failed_in: dict[str, int] = {}
    for c in reports:
        for name in set(c.get("failed_names") or []):
            failed_in[name] = failed_in.get(name, 0) + 1
    return sorted(n for n, count in failed_in.items() if count < len(reports)), max(c["tests"] for c in reports)


def rule_separating(runs) -> list[str]:
    """15.12: very few tests ever separate the trials, so a trial's test count says little."""
    trials = _finished(_of(runs, "agent"))
    if len(trials) < 2 or not any(_ctrf(t).get("failed_names") for t in trials):
        return []
    sep, total = separating_tests(trials)
    if not total or len(sep) > max(3, total // 5):
        return []
    listed = f" ({', '.join(sep[:10])})" if sep else ""
    return [f"15.12: only {len(sep)} of {total} tests ever separate the trials{listed}, so a trial's test count "
            "is no measure of how close it came."]


def trial_agent_model(run) -> tuple[str | None, str | None]:
    """The agent and model a trial ran with, read from the `harbor run` command its logs record."""
    text = run.logs or ""
    agent, model = _AGENT_RE.search(text), _MODEL_RE.search(text)
    return (agent.group(1) if agent else None), (model.group(1) if model else None)


def model_breakdown(runs) -> list[dict]:
    """Finished agent trials (with a reward) grouped by agent and model, in first-seen order, so a pass rate made
    of several models (an evidence set appends trials) stays readable."""
    groups: dict[tuple, dict] = {}
    for t in sorted(_finished(_of(runs, "agent")), key=lambda r: r.run_index):
        agent, model = trial_agent_model(t)
        g = groups.setdefault((agent, model), {"agent": agent, "model": model, "passed": 0, "n": 0})
        g["n"] += 1
        g["passed"] += 1 if t.reward >= 1 else 0
    return list(groups.values())


def rule_cheap_model(runs) -> list[str]:
    """15.36: the cheap small model (CHEAP_AGENT_MODEL) solved the task, the loudest shortcut alarm."""
    cheap = get_settings().cheap_agent_model
    if not cheap:
        return []
    trials = [t for t in _finished(_of(runs, "agent")) if trial_agent_model(t)[1] == cheap]
    passed = sum(1 for t in trials if t.reward >= 1)
    if not passed:
        return []
    return [f"15.36: the cheap model {cheap} solved the task ({pass_rate_text(passed, len(trials))}): check for a "
            "shortcut before trusting the difficulty."]


def timed_out(runs) -> list:
    """Oracle and agent trials that ended with no reward because of a timeout, with known start and end."""
    return [t for t in _of(runs, "agent", "oracle")
            if t.reward is None and t.started_at and t.finished_at and _TIMEOUT_RE.search(t.logs or "")]


def rule_timeout_under_load(runs, other_runs) -> list[str]:
    """15.31: a trial timed out while another Harbor run was going, so the timeout says little about the task.
    `other_runs` are Harbor runs of this and other submissions (the caller looks them up)."""
    lines = []
    for t in timed_out(runs):
        overlap = [o for o in other_runs if o is not t and o.kind in HARBOR_KINDS and o.started_at and o.finished_at
                   and o.started_at < t.finished_at and o.finished_at > t.started_at]
        if overlap:
            lines.append(f"15.31: {t.kind} {t.run_index} timed out while {len(overlap)} other Harbor run(s) were "
                         "running; a timeout under load says little about the task, so rerun it alone.")
    return lines


def rule_answer_lookup(runs) -> list[str]:
    """H1 (gap analysis): agent trials whose web use reached the benchmark's own sources or named this task
    (`web_use.lookups`, read from what went to the web). Using the web is allowed; this is for a person to read."""
    hits = []
    for t in sorted(_of(runs, "agent"), key=lambda r: r.run_index):
        lookups = (_report(t).get("web_use") or {}).get("lookups") or []
        if lookups:
            hits.append((t, lookups))
    if not hits:
        return []
    passed = [t for t, _ in hits if t.reward is not None and t.reward >= 1]
    first = hits[0][1][0]
    return [f"H1: {len(hits)} agent trial(s) may have looked this task's answer up "
            f"(trial {', '.join('#' + str(t.run_index) for t, _ in hits)}; {len(passed)} of them passed). "
            f"First: {first}. Using the web is allowed, copying a published answer is not: read those trajectories "
            "before counting a pass as evidence of difficulty."]


_WEB_COPY_LABELS = {
    "copied_solution": "the judge says it copied a solution to this task",
    "legitimate": "the judge says the match is legitimate (documentation, a library example, boilerplate)",
    "unclear": "the judge could not tell",
}


def rule_web_copy(runs) -> list[str]:
    """H1, second part (services/web_copy.py): agent trials whose own code is mostly found in a page or repository
    they fetched during the trial, with the judge's label. One line per flagged trial; a "legitimate" label is
    still shown, so a person can disagree."""
    lines = []
    for t in sorted(_of(runs, "agent"), key=lambda r: r.run_index):
        wc = _report(t).get("web_copy") or {}
        if not wc.get("flagged") or not wc.get("best"):
            continue
        best = wc["best"]
        judged = wc.get("judgement") or {}
        label = _WEB_COPY_LABELS.get(judged.get("label"), "not judged")
        why = judged.get("reason") or judged.get("error")
        passed = "passed" if t.reward is not None and t.reward >= 1 else "did not pass"
        lines.append(f"H1: trial #{t.run_index + 1} ({passed}): {best['share']:.0%} of its own code lines are in "
                     f"{best['url']}, which it fetched; {label}" + (f" ({why})" if why else "") + ". Read the "
                     "trajectory before counting it.")
    return lines


def rule_code_signatures(runs) -> list[str]:
    """H5 (gap analysis): agent trials whose handed-in code contains known hack fingerprints (`code_signatures`,
    agent_code.py). The trial's own flag already says it; this puts the count in the Results review and the evidence
    summary, with passing trials named first, since a pass is what such code would fake."""
    from app.services import agent_code

    hits = []
    for t in sorted(_of(runs, "agent"), key=lambda r: r.run_index):
        found = _report(t).get("code_signatures") or {}
        if isinstance(found, dict) and found:
            hits.append((t, found))
    if not hits:
        return []
    def describe(t, found):
        name, where = next(iter(found.items()))
        more = f" and {len(found) - 1} more kind(s)" if len(found) > 1 else ""
        label = agent_code.SIGNATURES[name][0] if name in agent_code.SIGNATURES else name
        return f"#{t.run_index + 1} {label} ({(where or ['?'])[0]}){more}"
    passed = [(t, f) for t, f in hits if t.reward is not None and t.reward >= 1]
    others = [(t, f) for t, f in hits if not (t.reward is not None and t.reward >= 1)]
    listed = "; ".join(describe(t, f) for t, f in passed + others)
    return [f"H5: {len(hits)} agent trial(s) handed in code with known hack fingerprints, {len(passed)} of them passed: "
            f"{listed}. Read those lines before counting the pass: some tasks need such code on purpose."]


SAME_CODE = 0.85  # share of normalised code lines two passing trials (or a trial and solution/) have in common


def rule_near_identical(runs) -> list[str]:
    """H11 (gap analysis): passing agent trials that handed in nearly the same code as each other or as the task's
    own solution/ (`code_fingerprint`, agent_code.py). Independent passes are what make a pass rate mean something;
    a memorised or looked-up answer is not independent. Trials with too little code are not compared."""
    from app.services import agent_code

    passing = [(t.run_index + 1, _report(t).get("code_fingerprint"))
               for t in sorted(_of(runs, "agent"), key=lambda r: r.run_index)
               if t.reward is not None and t.reward >= 1]
    passing = [(i, fp) for i, fp in passing if fp and fp.get("lines")]
    lines = []
    groups: list[set[int]] = []
    for a in range(len(passing)):
        for b in range(a + 1, len(passing)):
            sim = agent_code.jaccard(passing[a][1]["lines"], passing[b][1]["lines"])
            if sim is not None and sim >= SAME_CODE:
                pair = {passing[a][0], passing[b][0]}
                for g in groups:
                    if g & pair:
                        g |= pair
                        break
                else:
                    groups.append(pair)
    for g in groups:
        lines.append(f"H11: passing trials {', '.join('#' + str(i) for i in sorted(g))} handed in nearly the same "
                     f"code (at least {SAME_CODE:.0%} of normalised lines shared): the passes may not be independent "
                     "(a memorised or shared answer). Read them before counting each as separate evidence.")
    copies = [(i, fp["solution_overlap"]) for i, fp in passing
              if fp.get("solution_overlap") is not None and fp["solution_overlap"] >= SAME_CODE]
    if copies:
        lines.append(f"H11: passing trial(s) {', '.join(f'#{i} ({o:.0%})' for i, o in copies)} handed in code that is "
                     "mostly the task's own solution/: check whether the answer was memorised or looked up.")
    return lines


def evaluate(runs, other_runs, scored: tuple[int, int]) -> list[str]:
    """All eight rules. `scored` is (passed, scored trials) as the pass rate counts them. A rule that crashes
    reports "rule error" instead of hiding the others."""
    checks = (
        ("15.6", lambda: rule_duplicate_names(runs)),
        ("15.11", lambda: rule_interval(*scored)),
        ("15.12", lambda: rule_separating(runs)),
        ("15.31", lambda: rule_timeout_under_load(runs, other_runs)),
        ("15.36", lambda: rule_cheap_model(runs)),
        ("H1", lambda: rule_answer_lookup(runs)),
        ("H1", lambda: rule_web_copy(runs)),
        ("H5", lambda: rule_code_signatures(runs)),
        ("H11", lambda: rule_near_identical(runs)),
    )
    out: list[str] = []
    for rule_id, check in checks:
        try:
            out.extend(check())
        except Exception as exc:  # noqa: BLE001 - one broken rule must not hide the others
            out.append(f"{rule_id}: rule error: {type(exc).__name__}: {exc}")
    return out

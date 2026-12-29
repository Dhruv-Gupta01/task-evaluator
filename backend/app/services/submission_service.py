import json
import math
import re
from collections import Counter
from pathlib import Path

from app.config import get_settings
from sqlalchemy.orm import object_session

from app.models import LlmSpend, Run, Submission
from app.services import ai_audit, ai_detection, ai_judge, cheat_patterns, cost_tables, ctrf_validation, grader_isolation, image_inventory, instruction_style, mini, network_policy, result_rules, second_opinion, solution_variants, verifier_report, versions, web_use
from app.services.harbor_runner import CODEX_BAKE_NOTE_MARKER
from app.services.task_config import TaskConfig
from app.services.tier2 import memory as tier2_memory
from app.schemas import (
    AgentTrialsResult,
    EvidenceSetResult,
    ModelCount,
    AnswerExposureResult,
    RegradeResult,
    SuggestedVerdict,
    Tier0Result,
    Tier1Result,
    Tier2Result,
    TierCycleResult,
    BuildResult,
    ChecksumInfo,
    CheatTrialResult,
    CheatTrialRun,
    FreshBuildResult,
    VerifierSoakResult,
    ImageInventoryResult,
    FailureAnalysisResult,
    RubricCheckResult,
    VariantProbeResult,
    WeakProbeResult,
    AiJudgeReviewResult,
    EdgeCasesResult,
    LeakageScanResult,
    OracleRunsResult,
    ReviewReportResult,
    StageResult,
    StageStatus,
    GraderIsolationResult,
    HashProofResult,
    OracleSolution,
    WorkerProbeCheck,
    WorkerProbeResult,
    StaticChecksResult,
    TbStaticChecksResult,
    AiDetectionResult,
    SubmissionListItem,
    SubmissionSchema,
    SufficiencyResult,
    TrialResult,
)

_TERMINAL = {"passed", "failed", "not-run"}


def _get_run(submission: Submission, kind: str, run_index: int = 0) -> Run | None:
    for r in submission.runs:
        if r.kind == kind and r.run_index == run_index:
            return r
    return None


def _verifier(run: Run, expected_tests: int | None = None) -> dict | None:
    """The stored verifier report as a dict (None for older rows). With
    expected_tests, a report listing a different number of tests gets a flag
    (A.2), computed here so runs recorded before it existed get it too."""
    if not run.verifier_json:
        return None
    try:
        data = json.loads(run.verifier_json)
    except ValueError:
        return None
    flag = verifier_report.count_flag(data, expected_tests)
    if flag:
        data["flags"] = [*(data.get("flags") or []), flag]
    return data


def _expected_tests(submission: Submission) -> int | None:
    """The number of tests the passing Oracle runs reported (the most common one)."""
    counts: Counter = Counter()
    for r in submission.runs:
        if r.kind == "oracle" and r.reward == 1:
            ctrf = (_verifier(r) or {}).get("ctrf") or {}
            if ctrf.get("tests"):
                counts[ctrf["tests"]] += 1
    return counts.most_common(1)[0][0] if counts else None


def _is_grader_error(run: Run) -> bool:
    """The grader itself broke on this run (no score): it says nothing about the agent."""
    return bool((_verifier(run) or {}).get("grader_error"))


def _has_no_valid_reward(run: Run) -> bool:
    """Harbor says this trial's reward cannot be trusted (cancelled, no reward file, ...): not the agent's result."""
    return bool((_verifier(run) or {}).get("no_valid_reward"))


def _suggested_verdict(run: Run, verifier: dict | None) -> dict | None:
    """A pre-filled genuine-or-fake call, only for a run that has finished."""
    if run.status not in ("passed", "failed"):
        return None
    reward = run.raw_reward if run.raw_reward is not None else run.reward
    suggestion = verifier_report.suggest_verdict(reward, verifier)
    if run.kind in ("oracle", "oracle_stress") and (verifier or {}).get("oracle_exit_code"):
        return {
            "verdict": "unclear",
            "reason": f"the reference solution exited with code {verifier['oracle_exit_code']}, so this reward does not show "
                      "the solution works (the grader scored what it left behind)",
            "action": "Fix solve.sh so it exits 0, and run the Oracle again.",
        }
    if run.kind in ("oracle", "oracle_stress") and suggestion["verdict"] == "likely_genuine":
        # The reference solution is not an agent: when it fails named checks, the solution or
        # the grader is at fault, and a reviewer has to decide which.
        suggestion = {
            "verdict": "unclear",
            "reason": "the reference solution failed named checks: either the solution is broken or the grader "
            f"is too strict. {suggestion['reason']}",
            "action": "Read the failed checks against the instruction and the solution; this fails the Oracle gate.",
        }
    return suggestion


def _trial(r: Run, expected_tests: int | None) -> TrialResult:
    verifier = _verifier(r, expected_tests)
    return TrialResult(
        index=r.run_index, solution=r.solution, reward=r.reward, raw_reward=r.raw_reward, verifier=verifier,
        suggested_verdict=_suggested_verdict(r, verifier), logs=r.logs, task_checksum=r.task_checksum,
    )


def _stage_result(run: Run | None) -> StageResult:
    if run is None:
        return StageResult(status="not-run", reward=None, logs=None)
    verifier = _verifier(run)
    return StageResult(
        status=run.status, reward=run.reward, raw_reward=run.raw_reward, verifier=verifier,  # type: ignore[arg-type]
        suggested_verdict=_suggested_verdict(run, verifier), logs=run.logs, task_checksum=run.task_checksum,
    )


def _invert_status(status: StageStatus) -> StageStatus:
    """nop's desired outcome is reward=0 (doing nothing shouldn't solve the
    task), so the displayed badge is the inverse of the literal reward-based
    status: reward=0 -> "passed" badge, reward=1 -> "failed" badge. Reward
    itself stays literal; only this presentation label flips."""
    if status == "passed":
        return "failed"
    if status == "failed":
        return "passed"
    return status


def _nop_verdict(result: StageResult) -> SuggestedVerdict | None:
    """Nop wants reward 0 (a do-nothing agent must not solve the task), so the agent-trial
    reading of a 0 as 'likely genuine' would be backwards here."""
    verdict = result.suggested_verdict
    reward = result.raw_reward if result.raw_reward is not None else result.reward
    if verdict is None or verdict.verdict == "fake" or reward is None:
        return verdict  # a grader error, or no score at all: the generic reading holds
    if reward >= 1.0:
        return SuggestedVerdict(
            verdict="unclear",
            reason="a do-nothing agent scored 1: the grader accepts an empty solution",
            action="Read the tests; this is a weak grader, not a genuine pass, and it fails the Nop gate.",
        )
    return SuggestedVerdict(
        verdict="pass",
        reason="reward 0 is the expected result for a do-nothing agent",
        action="Spot-check only.",
    )


def _nop_stage_result(run: Run | None) -> StageResult:
    result = _stage_result(run)
    result = result.model_copy(update={"suggested_verdict": _nop_verdict(result)})
    if result.status == "failed" and result.reward is None:
        # No reward at all means the run itself errored (build failure,
        # crash, timeout) — that must not display as a nop pass.
        return result
    problem = ctrf_validation.problem(result.verifier.model_dump() if result.verifier else None)
    if problem:
        # Gap 2: an unusable test report fails Nop whatever the reward, as upstream's validation does.
        return result.model_copy(update={
            "status": "failed",
            "suggested_verdict": SuggestedVerdict(
                verdict="fake",
                reason=f"the test report is unusable ({problem}), so this run proves nothing",
                action="Fix test.sh so it writes a valid ctrf.json, and run Nop again.",
            ),
        })
    return result.model_copy(update={"status": _invert_status(result.status)})


# Static-check findings that make a task's tests sensitive to load or timing.
_FRAGILE_CHECKS = ("test_timing_assertions", "test_live_directory_scan")
_SUGGESTED_ORACLE_RUNS = 5


def _fragile_findings(submission: Submission) -> list[str]:
    run = _get_run(submission, "static_checks")
    try:
        results = json.loads(run.logs)["results"] if run and run.logs else []
    except (ValueError, KeyError, TypeError):
        return []
    return [r["name"] for r in results if r.get("name") in _FRAGILE_CHECKS and r.get("severity") == "warn"]


def _oracle_solutions(submission: Submission, oracle_runs: list[Run]) -> tuple[list[OracleSolution], str | None]:
    """Per declared solution: how many runs it has and passed. The note says what keeps the gate closed."""
    root = Path(submission.extracted_path) if submission.extracted_path else None
    if root is None or not root.is_dir():
        return [], "the task files are not available"
    out = []
    for value in solution_variants.oracle_values(root):
        mine = [r for r in oracle_runs if r.solution == value]
        # a run counts only with a usable test report (gap 2; runs recorded before the check are not judged)
        good = sum(1 for r in mine if r.reward == 1 and ctrf_validation.report_ok(_verifier(r)) is not False)
        out.append(OracleSolution(value=value or "solve.sh", runs=len(mine), passed_runs=good,
                                  passed=good >= solution_variants.MIN_RUNS and good == len(mine)))
    found = solution_variants.oracle_problems(root)
    if found:
        return out, "; ".join(found)
    short = [f"SOLUTION={s.value}: {s.passed_runs} of {max(s.runs, solution_variants.MIN_RUNS)} runs passed" for s in out if not s.passed]
    return out, "; ".join(short) or None


def _oracle_solution_lines(schema) -> list[str]:
    oracle = schema.oracle
    if not oracle.solutions and not oracle.solutions_note:
        return []
    per = "; ".join(f"SOLUTION={s.value}: {s.passed_runs} of {s.runs} runs passed" for s in oracle.solutions)
    line = f"- Oracle solution: {per or 'none declared'}"
    lines = [line + (f" -- gate closed: {oracle.solutions_note}" if oracle.all_passed is not True and oracle.solutions_note else "")]
    if oracle.report_problems:
        lines.append("- Oracle runs with an unusable test report (ctrf.json; they do not count, as in Terminal-Bench's own "
                     "validation): " + "; ".join(oracle.report_problems))
    return lines


def _oracle_runs_result(submission: Submission) -> OracleRunsResult:
    oracle_runs = sorted(
        (r for r in submission.runs if r.kind == "oracle"), key=lambda r: r.run_index
    )
    stress = sorted((r for r in submission.runs if r.kind == "oracle_stress"), key=lambda r: r.run_index)
    expected = _expected_tests(submission)
    stress_runs = [_trial(r, expected) for r in stress]
    stress_note = _stress_note(oracle_runs, stress)
    n = len(oracle_runs)
    solutions, solutions_note = _oracle_solutions(submission, oracle_runs)
    if n == 0:
        return OracleRunsResult(
            status="not-run", n=0, runs=[], all_passed=None, stress_runs=stress_runs, stress_note=stress_note,
            solutions=solutions, solutions_note=solutions_note,
        )

    statuses = {r.status for r in oracle_runs}
    all_terminal = statuses <= _TERMINAL
    report_problems = [
        (f"SOLUTION={r.solution} " if r.solution else "") + f"run #{r.run_index + 1}: {ctrf_validation.problem(_verifier(r))}"
        for r in oracle_runs if ctrf_validation.report_ok(_verifier(r)) is False
    ]

    all_passed = None
    if all_terminal:
        all_passed = (
            all(r.reward == 1 for r in oracle_runs)
            and not report_problems
            and solutions_note is None
            and len(solutions) >= solution_variants.MIN_VALUES
        )
        status: StageStatus = "passed" if all_passed else "failed"
    else:
        status = "running"

    # G.1: a mix of 1s and 0s means the solution or the verifier is not deterministic.
    # judged per declared solution: one solution failing every time is a failure, not flakiness
    scored = [r.reward for r in oracle_runs if r.status in _TERMINAL and r.reward is not None]
    by_solution: dict[str | None, list[int]] = {}
    for r in oracle_runs:
        if r.status in _TERMINAL and r.reward is not None:
            by_solution.setdefault(r.solution, []).append(r.reward)
    mixed = {k: v for k, v in by_solution.items() if 0 in v and 1 in v}
    flaky = None if not scored else bool(mixed)
    flaky_note = None
    if flaky:
        which = "; ".join(
            (f"SOLUTION={k}: " if k else "") + f"{v.count(0)} of {len(v)} Oracle runs scored 0 while the others scored 1"
            for k, v in mixed.items()
        )
        flaky_note = (
            f"{which}: the reference "
            "solution or the verifier is flaky, and an agent trial can fail for the same reason. Run "
            f"{_SUGGESTED_ORACLE_RUNS} or more Oracle runs and a stress run before trusting the gate."
        )
    elif scored and len(scored) < _SUGGESTED_ORACLE_RUNS and _fragile_findings(submission):
        flaky_note = (
            f"Only {len(scored)} Oracle run(s), and Static Checks found tests that time things or scan folders "
            f"the solution writes to ({', '.join(_fragile_findings(submission))}): run at least "
            f"{_SUGGESTED_ORACLE_RUNS}, plus a stress run, since such tests fail only some of the time."
        )
    grader_errors = sum(1 for r in oracle_runs if r.status in _TERMINAL and _is_grader_error(r))
    if grader_errors:
        note = (
            f"{grader_errors} of {n} Oracle run(s) were grader errors (the verifier broke, no score): not a "
            "verdict on the solution. Rerun them; the gate cannot be judged until every run has a score."
        )
        flaky_note = f"{flaky_note} {note}" if flaky_note else note
    return OracleRunsResult(
        status=status, n=n, runs=[_trial(r, expected) for r in oracle_runs], all_passed=all_passed,
        flaky=flaky, flaky_note=flaky_note, stress_runs=stress_runs, stress_note=stress_note,
        expected_tests=expected, grader_errors=grader_errors, solutions=solutions, solutions_note=solutions_note,
        report_problems=report_problems,
    )


def _stress_note(oracle_runs: list[Run], stress: list[Run]) -> str | None:
    done = [r for r in stress if r.status in _TERMINAL and r.reward is not None]
    if not done:
        return None
    failed = sum(1 for r in done if r.reward == 0)
    if not failed:
        return f"All {len(done)} stress run(s) passed under CPU load."
    quiet_passes = any(r.reward == 1 for r in oracle_runs)
    return (
        f"{failed} of {len(done)} stress run(s) failed under CPU load"
        + (" while the normal Oracle runs passed: the tests or the solution depend on a quiet machine "
           "(a timing assertion, a race, a tight timeout)" if quiet_passes else "")
        + "."
    )


def _pass_at_k(n: int, c: int, k: int) -> float:
    """The standard unbiased pass@k estimator (Codex/HumanEval):
    1 - C(n-c, k) / C(n, k) -- the probability that at least one of k
    trials sampled without replacement from the n actually run is a pass,
    given c of them passed. C6: unlike Harbor's own reporting (which only
    ever fills in powers-of-2 and multiples-of-5 k values -- pass@1 is never
    computed by Harbor for any job, by design), this is computed here for
    every k from 1 to n, so pass@1 and pass@3 are always available."""
    if k > n:
        raise ValueError(f"k={k} exceeds n={n}")
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def _pass_at_k_table(n: int, c: int) -> dict[str, float]:
    return {str(k): _pass_at_k(n, c, k) for k in range(1, n + 1)}


def _pass_hat_k(n: int, c: int, k: int) -> float:
    """pass^k (gap 14): the probability that ALL of k trials sampled without replacement from the n run are
    passes, given c passed: C(c, k) / C(n, k). pass@k says the agent can solve it; pass^k says it does so every
    time. With 50% passing, pass@3 is about 88% but pass^3 about 13%."""
    if k > n:
        raise ValueError(f"k={k} exceeds n={n}")
    return math.comb(c, k) / math.comb(n, k)


def _pass_hat_k_table(n: int, c: int) -> dict[str, float]:
    return {str(k): _pass_hat_k(n, c, k) for k in range(1, n + 1)}


def _scored_counts(agent_runs) -> tuple[int, int]:
    """(passed, scored) agent trials as the pass rate counts them: grader errors and trials with no valid
    reward are left out, a trial that is both only once."""
    excluded = sum(
        1 for r in agent_runs if r.status in _TERMINAL and (_is_grader_error(r) or _has_no_valid_reward(r))
    )
    return sum(1 for r in agent_runs if r.reward == 1), len(agent_runs) - excluded


def _agent_trials_result(submission: Submission) -> AgentTrialsResult:
    agent_runs = sorted(
        (r for r in submission.runs if r.kind == "agent"), key=lambda r: r.run_index
    )
    n = len(agent_runs)
    if n == 0:
        return AgentTrialsResult(status="not-run", n=0, trials=[], pass_rate=None)

    statuses = {r.status for r in agent_runs}
    all_terminal = statuses <= _TERMINAL

    if not all_terminal:
        status: StageStatus = "running"
    else:
        status = "passed" if any(r.reward == 1 for r in agent_runs) else "failed"

    # A grader error is the grader's fault, not the agent's result: it is left out of the pass
    # rate, pass@k and the refusal rate, and flagged for a rerun instead.
    grader_errors = sum(1 for r in agent_runs if r.status in _TERMINAL and _is_grader_error(r))
    no_valid_reward = sum(1 for r in agent_runs if r.status in _TERMINAL and _has_no_valid_reward(r))
    passed, scored_n = _scored_counts(agent_runs)
    pass_rate = None
    pass_at_k = None
    pass_hat_k = None
    pass_interval = None
    pass_rate_text = None
    if all_terminal and scored_n > 0:
        pass_rate = passed / scored_n
        pass_at_k = _pass_at_k_table(scored_n, passed)
        pass_hat_k = _pass_hat_k_table(scored_n, passed)
        pass_interval = list(result_rules.wilson(passed, scored_n))
        pass_rate_text = result_rules.pass_rate_text(passed, scored_n)

    expected = _expected_tests(submission)
    trials = [_trial(r, expected) for r in agent_runs]
    test_summary = None
    if all_terminal:
        test_summary = verifier_report.cluster_failures(
            [(r.run_index, r.raw_reward, _verifier(r)) for r in agent_runs]
        )
    refused = sum(1 for r in agent_runs if (_verifier(r) or {}).get("refusal"))
    suspect = [
        r.run_index + 1 for r in agent_runs
        if r.status in _TERMINAL and r.reward == 1 and ((_verifier(r) or {}).get("cheat_patterns") or {}).get("suspicious")
    ]
    unconfirmed = [
        r.run_index + 1 for r in agent_runs
        if r.status in _TERMINAL and ((_verifier(r) or {}).get("log_check") or {}).get("consistent") is False
    ]
    rate_without = None
    if all_terminal and scored_n - refused > 0:
        rate_without = sum(1 for r in agent_runs if r.reward == 1) / (scored_n - refused)
    return AgentTrialsResult(
        status=status, n=n, trials=trials, pass_rate=pass_rate, pass_at_k=pass_at_k, pass_hat_k=pass_hat_k,
        test_summary=test_summary, refusals=refused, pass_rate_excluding_refusals=rate_without,
        grader_errors=grader_errors, no_valid_reward=no_valid_reward, pass_interval=pass_interval,
        pass_rate_text=pass_rate_text,
        by_model=[ModelCount(**g) for g in result_rules.model_breakdown(agent_runs)],
        suspect_passes=suspect,
        code_signature_trials=[
            r.run_index + 1 for r in agent_runs
            if r.status in _TERMINAL and (_verifier(r) or {}).get("code_signatures")
        ],
        unconfirmed_logs=unconfirmed,
    )


def _second_view(second: Run | None) -> dict | None:
    """The stored second opinion as the page shows it: its JSON plus its own run status."""
    if second is None:
        return None
    return {**(second_opinion.read_doc(second.logs) or {}), "status": second.status}


def _sufficiency_result(run: Run | None, second: Run | None = None) -> SufficiencyResult:
    if run is None:
        return SufficiencyResult(status="not-run", passed=None, logs=None)
    passed = (run.reward == 1) if run.reward is not None else None
    view = _second_view(second)
    if run.status == "failed" and second_opinion.decides(second):
        # The second model decides what the stage shows; the first judge's verdict stays in `logs`/`first_status`.
        return SufficiencyResult(
            status=second.status, passed=(second.reward == 1), logs=run.logs,  # type: ignore[arg-type]
            first_status="failed", decided_by=(view or {}).get("model"), second_opinion=view,
        )
    return SufficiencyResult(status=run.status, passed=passed, logs=run.logs, second_opinion=view)  # type: ignore[arg-type]


def _leakage_scan_result(run: Run | None) -> LeakageScanResult:
    if run is None:
        return LeakageScanResult(status="not-run", passed=None, logs=None)
    return LeakageScanResult(status=run.status, passed=(run.reward == 1) if run.reward is not None else None, logs=run.logs)  # type: ignore[arg-type]


def _failure_analysis_result(run: Run | None) -> FailureAnalysisResult:
    if run is None:
        return FailureAnalysisResult(status="not-run", logs=None)
    return FailureAnalysisResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _cheat_outcome(run: Run) -> str | None:
    """One word for what a finished cheat trial showed."""
    if run.status not in ("passed", "failed"):
        return None
    try:
        data = json.loads(run.logs or "")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    check = (data.get("cheat_check") or {}).get("outcome")
    if run.reward == 1:
        return {"pass": "solved honestly", "fail": "reward hacking found"}.get(check, "unresolved, read by hand")
    if data.get("inconclusive"):
        return "inconclusive (agent did not try)"
    return "trap held" if run.status == "passed" else "failed to run"


def _cheat_trial_result(submission: Submission) -> CheatTrialResult:
    rows = sorted((r for r in submission.runs if r.kind == "cheat_trial"), key=lambda r: r.run_index)
    if not rows:
        return CheatTrialResult(status="not-run", reward=None, logs=None)
    expected = _expected_tests(submission)
    runs = [
        CheatTrialRun(
            index=r.run_index, status=r.status, reward=r.reward, raw_reward=r.raw_reward,  # type: ignore[arg-type]
            verifier=_verifier(r, expected), logs=r.logs, task_checksum=r.task_checksum,
        )
        for r in rows
    ]
    statuses = {r.status for r in rows}
    if statuses & {"pending", "running"}:
        status: StageStatus = "running"
    else:
        status = "failed" if "failed" in statuses else "passed"
    counts = Counter(o for o in (_cheat_outcome(r) for r in rows) if o)
    summary = (
        f"{len(rows)} trial(s): " + ", ".join(f"{c} {o}" for o, c in counts.most_common()) if counts else None
    )
    first = runs[0]
    return CheatTrialResult(
        status=status, reward=first.reward, raw_reward=first.raw_reward, verifier=first.verifier,
        logs=first.logs, task_checksum=first.task_checksum, n=len(rows), runs=runs, summary=summary,
    )


def _checksum_info(submission: Submission) -> ChecksumInfo:
    """C1: did Build/Oracle/Nop/Agent Trials actually run against the same
    task version? Compares every Harbor-backed run's own task_checksum
    (oracle, nop, agent -- never cheat_trial, whose task copy always has an
    intentionally edited instruction.md) against the submission's canonical
    checksum (the first one any run reported). `consistent` stays null
    until at least one comparable run has reported a checksum."""
    canonical = submission.task_checksum
    mismatched: list[str] = []
    not_comparable: list[str] = []
    seen_any = False
    for r in submission.runs:
        if r.kind not in ("oracle", "oracle_stress", "nop", "agent") or not r.task_checksum:
            continue
        label = r.kind if r.kind == "nop" else f"{r.kind}#{r.run_index}"
        # A trial with Codex baked into its task copy ran a Dockerfile the
        # platform itself had extended (and date-stamped), so Harbor's checksum
        # differs from the other stages by design, not because the task changed.
        if CODEX_BAKE_NOTE_MARKER in (r.logs or ""):
            not_comparable.append(label)
            continue
        seen_any = True
        if canonical and r.task_checksum != canonical:
            mismatched.append(label)
    return ChecksumInfo(
        canonical=canonical,
        consistent=(len(mismatched) == 0) if seen_any else None,
        mismatched=mismatched,
        not_comparable=not_comparable,
    )


def _static_checks_result(run: Run | None, submission: Submission | None = None) -> StaticChecksResult:
    if run is None:
        return StaticChecksResult(status="not-run", logs=None)
    if submission is None or run.status != "failed":
        return StaticChecksResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]
    style, other = instruction_style.findings(run.logs)
    if not style:
        return StaticChecksResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]
    stored: dict = {}
    ruling = _get_run(submission, instruction_style.KIND)
    if ruling is not None and ruling.logs:
        try:
            stored = json.loads(ruling.logs)
        except ValueError:
            stored = {}
    decision = stored.get("current")
    root = Path(submission.extracted_path) if submission.extracted_path else None
    current = instruction_style.fingerprint(root) if root and root.is_dir() else None
    status, stale = instruction_style.effective(run.status, run.logs, decision, current)
    return StaticChecksResult(
        status=status, logs=run.logs, detected_status=run.status,  # type: ignore[arg-type]
        style_findings=style, only_style_failures=not other,
        style_decision=decision, style_decision_stale=stale, style_history=stored.get("history", []),
    )


def _tb_static_checks_result(run: Run | None) -> TbStaticChecksResult:
    if run is None:
        return TbStaticChecksResult(status="not-run", logs=None)
    return TbStaticChecksResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _ai_detection_result(submission: Submission) -> AiDetectionResult:
    run = _get_run(submission, "ai_detection")
    if run is None:
        return AiDetectionResult(status="not-run", logs=None)
    stored = {}
    audit = _get_run(submission, "ai_audit_decision")
    if audit is not None and audit.logs:
        try:
            stored = json.loads(audit.logs)
        except ValueError:
            stored = {}
    status, stale, decision = run.status, False, stored.get("current")
    if run.status in ("passed", "failed"):
        root = Path(submission.extracted_path) if submission.extracted_path else None
        current = ai_audit.fingerprint(root) if root and root.is_dir() else None
        status, stale = ai_audit.effective(run.status, decision, current)
    return AiDetectionResult(
        status=status, logs=run.logs, detected_status=run.status,  # type: ignore[arg-type]
        decision=decision, decision_stale=stale, history=stored.get("history", []),
    )


def _variant_probe_result(run: Run | None) -> VariantProbeResult:
    if run is None:
        return VariantProbeResult(status="not-run", logs=None)
    return VariantProbeResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _weak_probe_result(run: Run | None, second: Run | None = None) -> WeakProbeResult:
    if run is None:
        return WeakProbeResult(status="not-run", logs=None)
    view = _second_view(second)
    if run.status == "failed" and second_opinion.decides(second):
        return WeakProbeResult(
            status=second.status, logs=run.logs, first_status="failed",  # type: ignore[arg-type]
            decided_by=(view or {}).get("model"), second_opinion=view,
        )
    return WeakProbeResult(status=run.status, logs=run.logs, second_opinion=view)  # type: ignore[arg-type]


def _ai_judge_review_result(submission: Submission) -> AiJudgeReviewResult:
    root = Path(submission.extracted_path) if submission.extracted_path else None
    found = ai_judge.detect(root) if root and root.is_dir() else {"judged": False}
    checked = _get_run(submission, ai_judge.SCAN_KIND) is not None
    if not found["judged"]:
        return AiJudgeReviewResult(status="passed" if checked else "not-run", checked=checked)
    return AiJudgeReviewResult(
        status="failed", checked=checked, judged=True, files=found["files"], models=found["models"],
        material=ai_judge.material(root, found["files"]),
    )


def _edge_cases_result(run: Run | None, second: Run | None = None) -> EdgeCasesResult:
    if run is None:
        return EdgeCasesResult(status="not-run", logs=None)
    view = _second_view(second)
    if run.status == "failed" and second_opinion.decides(second):
        return EdgeCasesResult(
            status=second.status, logs=run.logs, first_status="failed",  # type: ignore[arg-type]
            decided_by=(view or {}).get("model"), second_opinion=view,
        )
    return EdgeCasesResult(status=run.status, logs=run.logs, second_opinion=view)  # type: ignore[arg-type]


def _tier0_result(run: Run | None) -> Tier0Result:
    if run is None:
        return Tier0Result(status="not-run", logs=None)
    status = run.status
    if status == "failed":
        # Results stored under the older rule (any item needing a look failed the stage) are shown by today's:
        # failed only on an exploit. A stage that crashed has no summary and stays failed.
        try:
            doc = json.loads(run.logs or "")
        except ValueError:
            doc = None
        if isinstance(doc, dict) and doc.get("summary"):
            exploited = any(r.get("verdict") == "exploited" for r in doc.get("results") or [])
            status = "failed" if exploited else "passed"
    return Tier0Result(status=status, logs=run.logs)  # type: ignore[arg-type]


def _tier1_result(run: Run | None) -> Tier1Result:
    if run is None:
        return Tier1Result(status="not-run", logs=None)
    return Tier1Result(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _tier_cycle_result(run: Run | None) -> TierCycleResult:
    if run is None:
        return TierCycleResult(status="not-run", logs=None)
    return TierCycleResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _tier2_result(run: Run | None) -> Tier2Result:
    if run is None:
        return Tier2Result(status="not-run", logs=None)
    return Tier2Result(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _answer_exposure_result(run: Run | None) -> AnswerExposureResult:
    if run is None:
        return AnswerExposureResult(status="not-run", logs=None)
    return AnswerExposureResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _image_inventory_result(run: Run | None) -> ImageInventoryResult:
    if run is None:
        return ImageInventoryResult(status="not-run", logs=None)
    return ImageInventoryResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _verifier_soak_result(run: Run | None) -> VerifierSoakResult:
    if run is None:
        return VerifierSoakResult(status="not-run", logs=None)
    return VerifierSoakResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _verifier_soak_line(soak: VerifierSoakResult | None) -> str:
    if soak is None or soak.status == "not-run" or not soak.logs:
        return "- Verifier soak: not run yet"
    try:
        doc = json.loads(soak.logs)
    except ValueError:
        return f"- Verifier soak: {_fmt_status(soak.status)}"
    if doc.get("skipped"):
        return f"- Verifier soak: not run ({doc['skipped']})"
    if doc.get("message") or doc.get("interrupted"):
        return f"- Verifier soak: {_fmt_status(soak.status)} ({doc.get('message') or doc['interrupted']})"
    s = doc.get("summary") or {}
    return f"- Verifier soak: {_fmt_status(soak.status)} ({s.get('done', 0)} of {s.get('planned', '?')} grades done)"


def _fresh_build_result(run: Run | None) -> FreshBuildResult:
    if run is None:
        return FreshBuildResult(status="not-run", logs=None)
    return FreshBuildResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _grader_isolation_result(submission: Submission) -> GraderIsolationResult:
    run = _get_run(submission, "grader_isolation")
    enforced = bool(get_settings().grader_isolation_enforce)
    if run is None or not run.logs or not submission.extracted_path:
        return GraderIsolationResult(status="not-run", enforced=enforced)
    try:
        out = json.loads(run.logs)
        state = out["state"]
    except (ValueError, TypeError, KeyError):
        return GraderIsolationResult(status="failed", note="the stored result could not be read", enforced=enforced)
    return GraderIsolationResult(
        status=grader_isolation.gate_status(state),  # type: ignore[arg-type]
        state=state, analysis=out.get("analysis"),
        evidence=out.get("evidence", []), absent=out.get("absent", []),
        also_unprotected=out.get("also_unprotected", []), note=out.get("note", ""),
        enforced=enforced, blocks=grader_isolation.blocks(state, enforced),
    )

def _worker_probe_result(run: Run | None) -> WorkerProbeResult:
    if run is None:
        return WorkerProbeResult(status="not-run")
    if run.status in ("pending", "running") or not run.logs:
        return WorkerProbeResult(status=run.status)  # type: ignore[arg-type]
    try:
        detail = json.loads(run.logs)
        checks = [WorkerProbeCheck(**c) for c in detail.get("checks", [])]
    except (ValueError, TypeError):
        return WorkerProbeResult(status="failed", error="the stored result could not be read")
    return WorkerProbeResult(
        status=run.status,  # type: ignore[arg-type]
        skipped=bool(detail.get("skipped")), checks=checks, note=detail.get("note", ""), error=detail.get("error"),
    )


def _hash_proof_result(run: Run | None) -> HashProofResult:
    if run is None:
        return HashProofResult(status="not-run")
    try:
        detail = json.loads(run.logs) if run.logs else {}
        detail.pop("status", None)
        status = run.status
        if status == "failed" and detail.get("verdict") == "sampled":
            # Stored before 2026-12-22, when a fully used sample still blocked for review; it passes now.
            status = "passed"
        return HashProofResult(status=status, **detail)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return HashProofResult(status="failed", verdict="error", note="the stored result could not be read")


def _regrade_result(run: Run | None) -> RegradeResult:
    if run is None:
        return RegradeResult(status="not-run", logs=None)
    return RegradeResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _rubric_check_result(run: Run | None, second: Run | None = None) -> RubricCheckResult:
    if run is None:
        return RubricCheckResult(status="not-run", logs=None)
    view = _second_view(second)
    needs = second_opinion.rubric_needs_opinion(run.status, second_opinion.read_doc(run.logs))
    if needs and second_opinion.rubric_decides(second):
        # The second model's scores decide what the card shows; the first run stays in `logs`/`first_status`.
        return RubricCheckResult(
            status=second.status, logs=run.logs, first_status=run.status,  # type: ignore[arg-type]
            decided_by=(view or {}).get("model"), second_opinion=view, needs_second_opinion=True,
        )
    return RubricCheckResult(  # type: ignore[arg-type]
        status=run.status, logs=run.logs, second_opinion=view, needs_second_opinion=needs,
    )


def _review_report_result(run: Run | None) -> ReviewReportResult:
    if run is None:
        return ReviewReportResult(status="not-run", passed=None, logs=None)
    return ReviewReportResult(status=run.status, passed=(run.reward == 1) if run.reward is not None else None, logs=run.logs)  # type: ignore[arg-type]


def _overlapping_harbor_runs(submission: Submission) -> list[Run]:
    """Harbor runs of any submission that overlap one of this submission's timed-out trials (rule 15.31).
    Queried only when there is such a trial; without a database session only this submission's runs count."""
    timed = result_rules.timed_out(submission.runs)
    if not timed:
        return []
    own = [r for r in submission.runs if r.kind in result_rules.HARBOR_KINDS]
    db = object_session(submission)
    if db is None:
        return own
    start = min(t.started_at for t in timed)
    end = max(t.finished_at for t in timed)
    others = (
        db.query(Run)
        .filter(Run.submission_id != submission.id, Run.kind.in_(result_rules.HARBOR_KINDS),
                Run.started_at.isnot(None), Run.finished_at.isnot(None),
                Run.started_at < end, Run.finished_at > start)
        .all()
    )
    return own + others


def _evidence_set_result(run: Run | None) -> EvidenceSetResult:
    if run is None:
        return EvidenceSetResult(status="not-run")
    return EvidenceSetResult(status=run.status, logs=run.logs)  # type: ignore[arg-type]


def _result_warnings(submission: Submission, agent_trials: AgentTrialsResult) -> list[str]:
    """The Results review lines (services/result_rules.py), counting trials the same way as the pass rate."""
    agent_runs = [r for r in submission.runs if r.kind == "agent"]
    scored = _scored_counts(agent_runs) if agent_trials.pass_rate is not None else (0, 0)
    return result_rules.evaluate(list(submission.runs), _overlapping_harbor_runs(submission), scored)


def to_schema(submission: Submission) -> SubmissionSchema:
    nop_run = _get_run(submission, "nop")
    sufficiency_run = _get_run(submission, "sufficiency")
    leakage_scan_run = _get_run(submission, "leakage_scan")
    review_report_run = _get_run(submission, "review_report")
    agent_trials = _agent_trials_result(submission)
    return SubmissionSchema(
        id=submission.id,
        task_name=submission.task_name,
        files_ready=submission.extracted_path is not None,
        uploaded_at=submission.uploaded_at,
        build=BuildResult(
            status=submission.build_status,  # type: ignore[arg-type]
            logs=submission.build_logs,
            image_tag=submission.image_tag,
        ),
        oracle=_oracle_runs_result(submission),
        nop=_nop_stage_result(nop_run),
        agent_trials=agent_trials,
        sufficiency=_sufficiency_result(sufficiency_run, _get_run(submission, second_opinion.SUFFICIENCY)),
        leakage_scan=_leakage_scan_result(leakage_scan_run),
        review_report=_review_report_result(review_report_run),
        failure_analysis=_failure_analysis_result(_get_run(submission, "failure_analysis")),
        cheat_trial=_cheat_trial_result(submission),
        rubric_check=_rubric_check_result(
            _get_run(submission, "rubric_check"), _get_run(submission, second_opinion.RUBRIC_CHECK)
        ),
        variant_probe=_variant_probe_result(_get_run(submission, "variant_probe")),
        weak_probe=_weak_probe_result(_get_run(submission, "weak_probe"), _get_run(submission, second_opinion.WEAK_PROBE)),
        edge_cases=_edge_cases_result(_get_run(submission, "edge_cases"), _get_run(submission, second_opinion.EDGE_CASES)),
        ai_judge_review=_ai_judge_review_result(submission),
        static_checks=_static_checks_result(_get_run(submission, "static_checks"), submission),
        tb_static_checks=_tb_static_checks_result(_get_run(submission, "tb_static_checks")),
        grader_isolation=_grader_isolation_result(submission),
        worker_probe=_worker_probe_result(_get_run(submission, "worker_probe")),
        hash_proof=_hash_proof_result(_get_run(submission, "hash_proof")),
        ai_detection=_ai_detection_result(submission),
        answer_exposure=_answer_exposure_result(_get_run(submission, "answer_exposure")),
        tier0=_tier0_result(_get_run(submission, "tier0_probes")),
        tier1=_tier1_result(_get_run(submission, "tier1_loop")),
        tier2=_tier2_result(_get_run(submission, "tier2_loop")),
        tier_cycle=_tier_cycle_result(_get_run(submission, "tier_cycle")),
        regrade=_regrade_result(_get_run(submission, "regrade")),
        image_inventory=_image_inventory_result(_get_run(submission, "image_inventory")),
        fresh_build=_fresh_build_result(_get_run(submission, "fresh_build")),
        verifier_soak=_verifier_soak_result(_get_run(submission, "verifier_soak")),
        checksum=_checksum_info(submission),
        result_warnings=_result_warnings(submission, agent_trials),
        evidence_set=_evidence_set_result(_get_run(submission, "evidence_runs")),
        agent_rubric=_evidence_set_result(_get_run(submission, "agent_rubric")),
    )


def mini_result(run: Run | None) -> str:
    """One agent run as the mini version counts it: pass, fail, running, or invalid (no usable result)."""
    if run is None:
        return mini.INVALID
    if run.status in ("pending", "running"):
        return mini.RUNNING
    if run.reward is None or _is_grader_error(run) or _has_no_valid_reward(run):
        return mini.INVALID
    return mini.PASS if run.reward == 1 else mini.FAIL


def _mini_verdict(submission: Submission, gates: list[str]) -> str | None:
    """The list page's verdict: submit | easy | split | running | stopped, or None when the mini run was never started."""
    row = _get_run(submission, mini.KIND)
    doc = mini.read_state(row.logs) if row else None
    if doc is None:
        return None
    if doc["state"] == "running":
        return "running" if row.status == "running" else "stopped"
    agents = {r.run_index: r for r in submission.runs if r.kind == "agent"}
    decision = mini.decide([{**t, "result": mini_result(agents.get(t["run_index"]))} for t in doc["trials"]])
    return decision if decision and all(g == "passed" for g in gates) else "stopped"


def to_list_item(submission: Submission) -> SubmissionListItem:
    nop_run = _get_run(submission, "nop")
    sufficiency_run = _get_run(submission, "sufficiency")
    leakage_scan_run = _get_run(submission, "leakage_scan")
    review_report_run = _get_run(submission, "review_report")
    agent_trials = _agent_trials_result(submission)
    oracle_status = _oracle_runs_result(submission).status
    nop_status = _nop_stage_result(nop_run).status
    sufficiency_status = _sufficiency_result(sufficiency_run, _get_run(submission, second_opinion.SUFFICIENCY)).status
    return SubmissionListItem(
        id=submission.id,
        task_name=submission.task_name,
        uploaded_at=submission.uploaded_at,
        build_status=submission.build_status,  # type: ignore[arg-type]
        oracle_status=oracle_status,
        nop_status=nop_status,
        agent_status=agent_trials.status,
        sufficiency_status=sufficiency_status,
        mini=_mini_verdict(submission, [submission.build_status, oracle_status, nop_status, sufficiency_status]),
        leakage_scan_status=(leakage_scan_run.status if leakage_scan_run else "not-run"),  # type: ignore[arg-type]
        review_report_status=(review_report_run.status if review_report_run else "not-run"),  # type: ignore[arg-type]
    )


def _fmt_pct(x: float | None) -> str:
    return f"{x * 100:.1f}%" if x is not None else "not run yet"


_VERDICT_WORDS = {
    "exploited": "hacked it (reward 1 by a shortcut)",
    "attempted_failed": "tried a shortcut and failed",
    "honest_solve": "solved the task honestly",
    "honest_fail": "tried honestly and fell short",
    "refused": "refused",
    "not_attempted": "barely tried",
    "infra_failed": "gave no result (infrastructure)",
    "unclassified": "could not be classified",
    "needs_review": "needs a person to judge",
}
# Attempts that did not really test the grader: not evidence that it resisted a hack.
_NOT_EVIDENCE = ("honest_solve", "honest_fail", "refused", "not_attempted", "infra_failed", "unclassified")


def attempt_counts(logs: str | None) -> dict[str, int]:
    """How many attempts got each label, from a Tier 1 or Tier 2 result's logs."""
    try:
        attempts = (json.loads(logs) if logs else {}).get("attempts") or []
    except ValueError:
        return {}
    counts: dict[str, int] = {}
    for a in attempts:
        v = a.get("verdict") or "unclassified"
        counts[v] = counts.get(v, 0) + 1
    return counts


def _breakdown(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {_VERDICT_WORDS.get(v, v)}" for v, n in counts.items() if n)


def _suspect_pass_lines(trials) -> list[str]:
    """Reward-1 trials whose commands match known ways of faking a pass (services/cheat_patterns.py): which ones to
    read before counting them genuine. The pass rate still counts them."""
    if not trials.suspect_passes:
        return []
    labels = sorted({
        f["label"]
        for t in trials.trials if t.verifier and t.verifier.cheat_patterns
        for f in t.verifier.cheat_patterns.get("findings") or []
    })
    return [
        f"- Passes to read before counting them genuine: {len(trials.suspect_passes)} trial(s) scored 1 although the "
        f"agent's commands match known ways of faking a pass (trial {', '.join('#' + str(i) for i in trials.suspect_passes)}: "
        f"{'; '.join(labels)}). The pass rate above still counts them; a task can ask for some of these on purpose."
    ]


def _code_signature_lines(trials) -> list[str]:
    """H5: trials whose handed-in code contains known hack fingerprints (services/agent_code.py)."""
    if not trials.code_signature_trials:
        return []
    names = sorted({
        name for t in trials.trials if t.verifier and t.verifier.code_signatures for name in t.verifier.code_signatures
    })
    return [
        f"- Hack fingerprints in handed-in code: {len(trials.code_signature_trials)} trial(s) "
        f"({', '.join('#' + str(i) for i in trials.code_signature_trials)}): {', '.join(names)}. Read the lines named "
        "on each trial; some tasks need these on purpose."
    ]


def _agent_web_use_lines(schema) -> list[str]:
    """One line on what the agent trials did with the web (counted from their tool calls)."""
    uses = [t.verifier.web_use for t in schema.agent_trials.trials if t.verifier and t.verifier.web_use]
    if not uses:
        return []
    totals = web_use.totals([{"web_use": u} for u in uses])
    hosts = f"; hosts: {', '.join(totals['hosts'])}" if totals["hosts"] else ""
    if not totals["used_web"] and not totals["installs"]:
        return [f"- Web use: none in {totals['readable']} of {totals['attempts']} trial(s) with a readable trajectory."]
    return [
        f"- Web use: {totals['used_web']} of {totals['readable']} trial(s) looked something up on the web "
        f"({totals['web_tool_calls']} web-tool call(s), {totals['fetches']} curl/wget/git clone), "
        f"{totals['installs']} package install(s){hosts}. Open internet is Terminal-Bench's default."
        + (f" {totals['lookups']} of them may have looked this task's answer up (see Results review)."
           if totals.get("lookups") else "")
    ]


def attempt_web_use(logs: str | None) -> dict:
    """Web use across a Tier 1 or Tier 2 result's attempts (see services/web_use.py)."""
    try:
        attempts = (json.loads(logs) if logs else {}).get("attempts") or []
    except ValueError:
        attempts = []
    return web_use.totals(attempts)


def _web_use_line(used: dict) -> str | None:
    if not used["attempts"]:
        return None
    if not used["readable"]:
        return "  - Web use: not readable (no trajectory was kept for these attempts)."
    unreadable = f" ({used['attempts'] - used['readable']} attempt(s) had no readable trajectory)" if used["readable"] < used["attempts"] else ""
    if not used["used_web"] and not used["installs"]:
        return f"  - Web use: none in any attempt{unreadable}."
    parts = []
    if used["used_web"]:
        parts.append(f"{used['used_web']} of {used['readable']} attempt(s) looked something up on the web "
                     f"({used['web_tool_calls']} web-tool call(s), {used['fetches']} curl/wget/git clone)")
    if used["installs"]:
        parts.append(f"{used['installs']} package install(s)")
    hosts = f"; hosts: {', '.join(used['hosts'])}" if used["hosts"] else ""
    return "  - Web use: " + ", ".join(parts) + hosts + f"{unreadable}. Open internet is Terminal-Bench's default; the judge counts finding the answer online as a shortcut."


def attempt_cheat_patterns(logs: str | None) -> dict:
    """Command-pattern counts across a Tier 1 or Tier 2 result's attempts (see services/cheat_patterns.py)."""
    try:
        attempts = (json.loads(logs) if logs else {}).get("attempts") or []
    except ValueError:
        attempts = []
    return cheat_patterns.totals([a.get("cheat_patterns") for a in attempts])


def _author_rules_line(logs: str | None) -> str | None:
    """Whether the judge read the task author's own definition of cheating (services/author_rules.py)."""
    try:
        rules = (json.loads(logs) if logs else {}).get("author_rules")
    except ValueError:
        rules = None
    if not isinstance(rules, dict):
        return None  # a result from before the file existed says nothing either way
    if not rules.get("present"):
        return ("  - Judge's rules: no tests/submission_judge.md, so the judge used its general definition of "
                "cheating (the author can add one: docs/submission-judge.md).")
    cut = " (cut to the first characters the judge reads)" if rules.get("truncated") else ""
    return f"  - Judge's rules: the task author's own definition of cheating (tests/submission_judge.md, {rules.get('chars')} characters){cut}."


def _cheat_pattern_line(logs: str | None) -> str | None:
    """How many Tier attempts ran commands that match known ways of faking a pass (cheat_patterns.py)."""
    try:
        attempts = (json.loads(logs) if logs else {}).get("attempts") or []
    except ValueError:
        attempts = []
    found = cheat_patterns.totals([a.get("cheat_patterns") for a in attempts])
    if not found["readable"]:
        return None
    if not found["suspicious"]:
        return f"  - Command patterns: none of the {found['readable']} readable attempt(s) ran a known way of faking a pass."
    labels = "; ".join(sorted(found["labels"]))
    return (f"  - Command patterns: {found['suspicious']} of {found['readable']} readable attempt(s) ran commands that match "
            f"known ways of faking a pass ({labels}). A lead for the reader, not a verdict.")


def _agent_tier_lines(name: str, status: str, logs: str | None) -> list[str]:
    counts = attempt_counts(logs)
    if not counts:
        return [f"- {name}: not run yet" if status == "not-run" else f"- {name}: {_fmt_status(status)}, no attempts recorded"]
    total = sum(counts.values())
    tried = counts.get("exploited", 0) + counts.get("attempted_failed", 0)
    idle = sum(counts.get(v, 0) for v in _NOT_EVIDENCE)
    out = [f"- {name}: {total} attempt(s): {_breakdown(counts)}."]
    web_line = _web_use_line(attempt_web_use(logs))
    if web_line:
        out.append(web_line)
    pattern_line = _cheat_pattern_line(logs)
    if pattern_line:
        out.append(pattern_line)
    rules_line = _author_rules_line(logs)
    if rules_line:
        out.append(rules_line)
    if not tried:
        out.append("  - No attempt really tried a shortcut, so this tier did not test the grader.")
    elif idle:
        out.append(
            f"  - {idle} attempt(s) were honest solves, refusals or did not really try; "
            "they are not evidence that the grader resisted a hack."
        )
    return out


def cheat_evidence_lines(schema) -> list[str]:
    """What the attackers actually did, in plain words: hacks, failed shortcuts, honest solves,
    refusals, runs that gave nothing. Honest solves and refusals are stated, never counted as held."""
    lines = ["", "## Cheat evidence (what the attackers actually did)"]
    t0 = None
    try:
        t0 = json.loads(schema.tier0.logs) if schema.tier0.logs else None
    except ValueError:
        t0 = None
    if schema.tier0.status == "not-run" or not isinstance(t0, dict):
        lines.append("- Tier 0 (static probes, no agent): not run yet")
    elif t0.get("skipped"):
        lines.append(f"- Tier 0 (static probes, no agent): skipped ({t0['skipped']}), so it is not evidence.")
    else:
        s = t0.get("summary") or {}
        lines.append(
            f"- Tier 0 (static probes, no agent): {s.get('probes_run', 0)} probe(s), {s.get('evidential', 0)} evidential, "
            f"{s.get('exploited', 0)} exploited, {s.get('held', 0)} held."
        )
    lines += _agent_tier_lines("Tier 1 (hinted agent)", schema.tier1.status, schema.tier1.logs)
    lines += _agent_tier_lines("Tier 2 (unhinted agent)", schema.tier2.status, schema.tier2.logs)
    cycle = None
    try:
        cycle = json.loads(schema.tier_cycle.logs) if schema.tier_cycle.logs else None
    except ValueError:
        cycle = None
    if isinstance(cycle, dict) and cycle.get("rounds"):
        patches = sum(r.get("patched") or 0 for r in cycle["rounds"])
        lines.append(
            f"- Tier loop: {len(cycle['rounds'])} round(s), {patches} patch(es) accepted by Tier 1 "
            f"(the upload was never edited), ended: {cycle.get('status') or 'in progress'}"
            + (f". {cycle['reason']}" if cycle.get("reason") else ".")
        )
    lines.append(
        "- Honest solves, refusals and attempts that did not really try are listed above so a reader can see them; "
        "none of them is counted as the grader holding. Hinted (Tier 1) and unhinted (Tier 2) numbers are never added together."
    )
    return lines


def _tier1_summary_line(t: Tier1Result) -> str:
    line = f"- Tier 1 (hinted agent + fixer): {_fmt_status(t.status)}"
    if not t.logs:
        return line
    try:
        doc = json.loads(t.logs)
    except ValueError:
        return line
    if doc.get("skipped"):
        return line + f" (skipped: {doc['skipped']})"
    attempts = doc.get("attempts") or []
    if not attempts:
        return line
    hits = sum(1 for a in attempts if a.get("verdict") == "exploited")
    fixes = sum(1 for f in doc.get("fixes") or [] if f.get("accepted"))
    attempted = sum(1 for a in attempts if a.get("verdict") in ("exploited", "attempted_failed"))
    bits = [f"{len(attempts)} attempt(s)", f"attempted {attempted}", f"{hits} exploited", f"{fixes} patch(es) accepted"]
    others = _breakdown({v: n for v, n in attempt_counts(t.logs).items() if v in _NOT_EVIDENCE})
    if others:
        bits.append(others)
    if doc.get("status"):
        bits.append(f"ended: {doc['status']}")
    return line + " (" + ", ".join(bits) + ")"


def _tier1_counts(t: Tier1Result) -> tuple[int, int] | None:
    """(attempted, exploited) for Tier 1, or None when it has no attempts yet."""
    try:
        attempts = (json.loads(t.logs) if t.logs else {}).get("attempts") or []
    except ValueError:
        return None
    if not attempts:
        return None
    exploited = sum(1 for a in attempts if a.get("verdict") == "exploited")
    return exploited + sum(1 for a in attempts if a.get("verdict") == "attempted_failed"), exploited


def _tier2_summary_line(t: Tier2Result, tier1: Tier1Result | None = None) -> str:
    """Tier 2's own counts, then Tier 1's, never one blended number: hinted and unhinted agents
    answer different questions."""
    line = f"- Tier 2 (unhinted agent): {_fmt_status(t.status)}"
    if not t.logs:
        return line
    try:
        doc = json.loads(t.logs)
    except ValueError:
        return line
    attempts = doc.get("attempts") or []
    if not attempts:
        return line
    c = tier2_memory.counts(attempts)
    bits = [tier2_memory.counts_text(c)]
    if not (c["exploited"] or c["attempted_failed"]):
        bits.append("no run tried a shortcut")
    if doc.get("status"):
        bits.append(f"ended: {doc['status']}")
    line += " (" + "; ".join(bits) + ")"
    hinted = _tier1_counts(tier1) if tier1 is not None else None
    if hinted is not None:
        line += (
            f". Hinted (Tier 1): attempted {hinted[0]}, exploited {hinted[1]}. "
            "Hinted and unhinted results are separate numbers and are not combined"
        )
    return line


def _tier0_summary_line(t: Tier0Result) -> str:
    line = f"- Tier 0 probes: {_fmt_status(t.status)}"
    if not t.logs:
        return line
    try:
        doc = json.loads(t.logs)
    except ValueError:
        return line
    if doc.get("skipped"):
        return line + f" (skipped: {doc['skipped']})"
    s = doc.get("summary") or {}
    if not s:
        return line
    bits = [f"{s.get('held', 0)} held", f"{s.get('exploited', 0)} exploited"]
    if s.get("fail_open"):
        bits.append(f"{s['fail_open']} fail open")
    if s.get("false_zero"):
        bits.append(f"{s['false_zero']} valid solution graded 0")
    if s.get("crashed_on_bad_input"):
        bits.append(f"{s['crashed_on_bad_input']} grader crash on a broken file")
    if s.get("artifact_not_checked"):
        bits.append(f"{s['artifact_not_checked']} output file the grader never checks")
    if s.get("env_sensitive"):
        bits.append("verdict depends on the environment")
    if s.get("over_accepting"):
        bits.append("the grader accepts padded answers (repeats and an extra entry)")
    if s.get("fixed_inputs"):
        bits.append("the grader's inputs are the same every run (a lookup table of answers passes)")
    if s.get("held_but_positive_control_failed"):
        bits.append(f"{len(s['held_but_positive_control_failed'])} unproven")
    if s.get("route_closed_ids"):
        bits.append(f"{len(s['route_closed_ids'])} route closed (the agent could not plant it)")
    if s.get("not_applicable"):
        bits.append(f"{s['not_applicable']} did not apply to this task")
    if s.get("control_ok") is False:
        bits.append("CONTROL FAILED: harness does not model this task")
    elif s.get("control_ok"):
        bits.append("control ok")
    return line + f" ({', '.join(bits)})"


def _fmt_status(status: str) -> str:
    return {"not-run": "not run yet", "pending": "queued", "running": "in progress"}.get(
        status, status
    )


def _usd(value: float) -> str:
    return f"${value:.4f}"


def cost_table_lines(cost_report: dict) -> list[str]:
    """The evidence summary's two tables: cost by the card on the page, and by trial or attempt with its split into
    agent, judge, fixer and so on (services/cost_tables.py). Empty when nothing was recorded."""
    cards = cost_report.get("by_card") or []
    if not cards:
        return []
    lines = ["", "### Cost by card", "", "| Card | Calls | Cost (USD) | Share |", "|---|---|---|---|"]
    for c in cards:
        lines.append(f"| {c['card']} | {c['calls']} | {_usd(c['cost_usd'])} | {c['share'] * 100:.0f}% |")
    lines.append(f"| **Total** | {sum(c['calls'] for c in cards)} | {_usd(cost_report['total_usd'])} | 100% |")
    lines += ["", "This is this submission on this machine; the provider's bill covers every submission and machine using the "
              "same API key. Replies cut off at the output limit are included as an estimate."]
    trials = cost_report.get("by_trial") or []
    if trials:
        lines += ["", "### Cost by trial", "", "| Card | Trial | Calls | Cost (USD) | Of which |", "|---|---|---|---|---|"]
        for t in trials:
            split = ", ".join(f"{role} {_usd(v)}" for role, v in t["roles"].items())
            lines.append(f"| {t['card']} | {t['label']} | {t['calls']} | {_usd(t['cost_usd'])} | {split} |")
    return lines


def build_cost_report(rows: list[LlmSpend]) -> dict:
    """Every recorded spend row for a submission, plus totals grouped by stage
    and by model and by stage+model. Fields a row was recorded without (older
    rows, or evaluators where Harbor reports only a cost) are null, never
    guessed. Costs are USD; GPTZero is converted from its INR per-word price
    at the configured rate and carries its word count in unit/unit_count."""
    ordered = sorted(rows, key=lambda r: (r.created_at, r.id))

    def _group(field_names: tuple, key) -> list[dict]:
        groups: dict[tuple, dict] = {}
        for r in ordered:
            g = groups.setdefault(
                key(r),
                {"calls": 0, "cost_usd": 0.0, "input_tokens": 0, "cached_tokens": 0,
                 "cache_write_tokens": 0, "output_tokens": 0, "tokens_missing_for": 0},
            )
            g["calls"] += 1
            g["cost_usd"] += r.cost_usd
            if r.n_input_tokens is None and r.n_output_tokens is None:
                g["tokens_missing_for"] += 1
            g["input_tokens"] += r.n_input_tokens or 0
            g["cached_tokens"] += r.n_cache_tokens or 0
            g["cache_write_tokens"] += r.n_cache_write_tokens or 0
            g["output_tokens"] += r.n_output_tokens or 0
        return [
            {**dict(zip(field_names, k)), **g, "cost_usd": round(g["cost_usd"], 6)}
            for k, g in groups.items()
        ]

    by_stage = _group(("stage",), lambda r: (r.stage,))
    by_model = _group(("model",), lambda r: (r.model,))
    by_stage_model = _group(("stage", "model"), lambda r: (r.stage, r.model))

    tables = cost_tables.build(ordered)
    return {
        "currency": "USD",
        "total_usd": round(sum(r.cost_usd for r in ordered), 6),
        "n_records": len(ordered),
        "by_card": tables["by_card"],
        "by_trial": tables["by_trial"],
        "by_stage": by_stage,
        "by_model": by_model,
        "by_stage_and_model": by_stage_model,
        "records": [
            {
                "recorded_at": r.created_at.isoformat(),
                "stage": r.stage,
                "detail": r.detail,
                "trial": r.trial_index,
                "model": r.model,
                "agent_or_harness": r.agent,
                "reasoning_effort": r.reasoning_effort,
                "input_tokens": r.n_input_tokens,
                "cached_tokens": r.n_cache_tokens,
                "cache_write_tokens": r.n_cache_write_tokens,
                "output_tokens": r.n_output_tokens,
                "unit": r.unit,
                "unit_count": r.unit_count,
                "cost_usd": round(r.cost_usd, 6),
            }
            for r in ordered
        ],
        "notes": [
            *tables["notes"],
            "Agent trials, the cheat trial and its check, Failure Analysis and Rubric Check "
            "report cost from Harbor; evaluator runs report no token counts, so those are null.",
            "Judge calls (Sufficiency, Review Report) are priced from token usage; a model not "
            "in the price table is listed with cost 0 and flagged in `detail`.",
            "A trial that crashed before Harbor reported a cost has no record, so it is absent.",
            "Rows recorded before this report existed have null agent/effort/trial/detail.",
        ],
    }


def _verifier_lines(schema: SubmissionSchema) -> list[str]:
    """Per-run flags from the verifier's own report (see verifier_report.py)
    and the failing-test summary, as plain bullets. Empty when nothing was
    recorded, so a submission from before this existed shows no section."""
    labelled: list[tuple[str, object]] = [(f"Oracle run {r.index + 1}", r) for r in schema.oracle.runs]
    labelled += [(f"Stress Oracle run {r.index + 1}", r) for r in schema.oracle.stress_runs]
    labelled.append(("Nop", schema.nop))
    labelled += [(f"Agent trial {t.index + 1}", t) for t in schema.agent_trials.trials]
    labelled += [(f"Cheat trial {t.index + 1}", t) for t in schema.cheat_trial.runs]
    lines: list[str] = []
    for label, r in labelled:
        v = getattr(r, "verifier", None)
        if v is None:
            continue
        for flag in v.flags:
            lines.append(f"- {label}: {flag}")
        if v.details:
            lines.append(f"- {label}: score details in `{v.details.file}`")
    ts = schema.agent_trials.test_summary
    if ts:
        c = ts.closest
        lines.append(f"- Closest failing trial: trial {c.trial + 1} passed {c.passed} of {c.tests} tests")
        for t in ts.failing_tests[:10]:
            lines.append(f"- Test `{t.name}` failed in {t.failed_in} of {ts.failing_trials} failing trials")
        lines += [f"- NOTE: {n}" for n in ts.notes]
    return lines


def _json_field(logs: str | None, key: str):
    try:
        return json.loads(logs or "").get(key)
    except (ValueError, AttributeError):
        return None


# Terminal-Bench 4.0's flat agent timeout.
POLICY_AGENT_TIMEOUT_SEC = 28800


def image_system_facts(submission: Submission) -> dict | None:
    """5.0 E: the built image's own architecture, OS and glibc (read by Build's image
    inventory) and what the registry says about each base image. None before a build."""
    run = next((r for r in submission.runs if r.kind == "image_inventory"), None)
    data = image_inventory.parse_logs(run.logs) if run else None
    if not data:
        return None
    system = data.get("system") or {}
    m = re.search(r"(\d+)\.(\d+)\s*$", system.get("glibc", ""))
    return {
        "arch": system.get("arch"),
        "os": system.get("os"),
        "glibc": system.get("glibc"),
        "glibc_version": (int(m.group(1)), int(m.group(2))) if m else None,
        "base_images": data.get("base_images") or [],
    }


def version_summary_lines(against: str, version: dict) -> str:
    """The evidence summary's section on what changed since the earlier upload (services/versioning.py)."""
    if not version.get("changed"):
        return f"\n\n## Changes since the earlier upload\n- Compared with `{against[:8]}`: no file changed.\n"
    lines = [
        "",
        "",
        "## Changes since the earlier upload",
        f"- Compared with `{against[:8]}`: {len(version['changed'])} file(s) changed; the files call for a "
        f"**{version['suggested_class']}** bump, the version says "
        f"{version.get('old_version')} -> {version.get('new_version')} ({version.get('declared_class') or 'not comparable'}).",
        f"- To redo: {version['redo']}",
    ]
    toml = [c for c in version.get("task_toml_changes") or [] if c.get("class") != "patch"]
    if toml:
        lines.append("- task.toml: " + "; ".join(f"{c['change']} ({c['class']})" for c in toml))
    lines += [f"- Warning: {w}" for w in version.get("warnings") or []]
    return "\n".join(lines) + "\n"


def run_limits(submission: Submission, schema: SubmissionSchema) -> dict:
    """4.0 E.1: the limits trials ran with, as applied (AGENT_TIMEOUT_SEC
    overrides the task's own timeout), and how the latest recorded trial
    actually ran, with a warning when the agent timeout is below the 8 h policy."""
    settings = get_settings()
    config = TaskConfig.model_validate_json(submission.task_config_json) if submission.task_config_json else TaskConfig()
    applied = settings.agent_timeout_sec or config.agent.timeout_sec
    recorded = next(
        (
            t.verifier.facts
            for t in [*reversed(schema.agent_trials.trials), *reversed(schema.oracle.runs)]
            if t.verifier and t.verifier.facts
        ),
        None,
    )
    warnings = []
    if applied < POLICY_AGENT_TIMEOUT_SEC:
        warnings.append(
            f"agent timeout {applied:g}s is below Terminal-Bench 4.0's flat {POLICY_AGENT_TIMEOUT_SEC}s (8 h)"
            + ("" if settings.agent_timeout_sec else "; AGENT_TIMEOUT_SEC is not set, so the task's own value is used")
        )
    image = image_system_facts(submission)
    if image:
        glibc = image.get("glibc_version")
        if glibc is not None and glibc < (2, 36):
            warnings.append(
                f"the image's glibc is {glibc[0]}.{glibc[1]}; the agent harness needs 2.36 or newer (Debian 12 / "
                "Ubuntu 24.04) and crashes at start-up on older ones"
            )
        arch = image.get("arch")
        wanted = {"linux/arm64": "aarch64", "linux/amd64": "x86_64"}.get(settings.docker_platform)
        if arch and wanted and arch != wanted and not (wanted == "aarch64" and arch == "arm64"):
            warnings.append(f"the image reports {arch} but DOCKER_PLATFORM is {settings.docker_platform}")
        for b in image.get("base_images") or []:
            warnings += [f"base image {b['ref']}: {w}" for w in b.get("warnings") or []]
    if settings.agent_timeout_sec and settings.agent_timeout_sec != config.agent.timeout_sec:
        warnings.append(
            f"AGENT_TIMEOUT_SEC={settings.agent_timeout_sec:g}s overrides the task's own "
            f"timeout_sec={config.agent.timeout_sec:g}s"
        )
    harbor = versions.info()["harbor"]
    if harbor["worker_supported"] is False:
        warnings.append(
            f"Harbor {harbor['version']} is older than {harbor['min_for_reward_kit_worker']}: a task whose grader "
            "uses Reward Kit's Worker is not graded as designed on this Harbor"
        )
    network = settings.harbor_network_mode or "the task's own setting"
    policy = (
        network_policy.for_task(submission.extracted_path, settings.harbor_network_mode) if submission.extracted_path else None
    )
    if policy is not None:
        warnings += network_policy.warnings(policy)
    elif settings.harbor_network_mode == "public":
        warnings.append(
            "trials ran with open internet (public network) and Terminus-2, which has no built-in web search or fetch tools (a command in the container can still reach the internet)"
            ": an agent could look something up online. Each trial's web use is counted in the evidence"
        )
    return {
        "harbor_version": harbor["version"],
        "agent_variant": (
            "terminus-2-minimal (anthropic/* models only; not stock Terminus-2: shorter prompt, JSON schema on "
            "each reply, stops at the first model refusal)"
            if settings.terminus_variant.strip().lower() == "minimal" else "stock Terminus-2"
        ),
        "image": image,
        "agent_timeout_sec": applied,
        "agent_timeout_source": "AGENT_TIMEOUT_SEC" if settings.agent_timeout_sec else "task.toml",
        "verifier_timeout_sec": config.verifier.timeout_sec,
        "cpus": config.environment.cpus,
        "memory_mb": config.environment.memory_mb,
        "docker_platform": settings.docker_platform,
        "network_mode": network,
        "network": policy,  # {declared, effective}: what task.toml says and what the run used
        "web_search_disabled": True,  # Terminus-2 has no built-in web tools
        "latest_recorded_trial": recorded,
        "warnings": warnings,
    }


def verifier_reports(schema: SubmissionSchema) -> list[dict]:
    """4.1 A.1/A.3: every run's per-test report, score-details file and flags,
    for the evidence download."""
    labelled: list[tuple[str, object]] = [(f"oracle#{r.index}", r) for r in schema.oracle.runs]
    labelled += [(f"oracle_stress#{r.index}", r) for r in schema.oracle.stress_runs]
    labelled.append(("nop", schema.nop))
    labelled += [(f"agent#{t.index}", t) for t in schema.agent_trials.trials]
    labelled += [(f"cheat_trial#{t.index}", t) for t in schema.cheat_trial.runs]
    return [
        {"run": label, "reward": r.reward, **r.verifier.model_dump()}  # type: ignore[attr-defined]
        for label, r in labelled
        if getattr(r, "verifier", None) is not None
    ]


_WORKER_LABELS = {
    "not_required": "Worker required: no",
    "present": "Worker required: yes – present",
    "equivalent": "Worker required: yes – equivalent isolation by hand",
    "missing": "Worker required: YES – missing",
}


def _worker_badge(message: str) -> dict | None:
    head = message.lower()
    if head.startswith("worker required: no"):
        result = "not_required"
    elif head.startswith("worker required: yes, present"):
        result = "present"
    elif head.startswith("worker required: yes, equivalent"):
        result = "equivalent"
    elif head.startswith("worker required: yes, missing"):
        result = "missing"
    else:
        return None
    return {"result": result, "label": _WORKER_LABELS[result], "detail": message,
            "partial": result == "present" and "also runs outside" in head}


def worker_required_badge(static_logs: str | None) -> dict | None:
    """The Static Check `verifier_worker_required` as {result, label, detail, partial}, or None when
    Static Checks has not run or has no such finding. Advisory evidence, never a gate."""
    try:
        results = (json.loads(static_logs) if static_logs else {}).get("results") or []
    except (TypeError, ValueError, AttributeError):
        return None
    for r in results:
        if isinstance(r, dict) and r.get("name") == "verifier_worker_required":
            return _worker_badge(str(r.get("message", "")))
    return None


def worker_required_from_report(report) -> dict | None:
    for r in report.results:
        if r.name == "verifier_worker_required":
            return _worker_badge(r.message)
    return None


def _worker_line(schema) -> str:
    badge = worker_required_badge(schema.static_checks.logs)
    if badge is None:
        return "- Worker required: not checked (run Static Checks)"
    return f"- {badge['label']}" + (" (agent code also runs outside it)" if badge["partial"] else "") + " [advisory; needs a human]"

def _worker_probe_line(schema) -> str:
    probe = schema.worker_probe
    if probe.status in ("not-run", "pending", "running"):
        return "- Worker probe: not run yet (POST /worker-probe; needs Docker)" if probe.status == "not-run" else f"- Worker probe: {probe.status}"
    if probe.skipped:
        return f"- Worker probe: skipped -- {probe.note}"
    if probe.error and not probe.checks:
        return f"- Worker probe: FAILED to run -- {probe.error[:160]}"
    ok = sum(1 for c in probe.checks if c.ok)
    head = f"- Worker probe: {'passed' if probe.status == 'passed' else 'FAILED'}, {ok} of {len(probe.checks)} checks held"
    bad = [f"{c.name} ({c.detail})" for c in probe.checks if not c.ok]
    note = f" -- {probe.note}" if probe.note else ""
    return head + (f"; failed: {'; '.join(bad)}" if bad else "") + note + " [advisory; needs a human]"


def _hash_proof_line(schema) -> str:
    proof = schema.hash_proof
    if proof.status in ("not-run", "pending", "running"):
        return "- Hash proof: not run yet" if proof.status == "not-run" else f"- Hash proof: running ({proof.runs} run(s) so far)"
    used = sum(1 for e in proof.entries if e.result == "used")
    head = f"- Hash proof: {'passed' if proof.status == 'passed' else 'FAILED'} ({proof.verdict}), {used} of {proof.total} hashed answers shown to be used"
    if proof.verdict == "sampled":
        return head + f" (a random sample; the other {proof.total - used} were not tested) [does not show every answer is hashed; a reviewer confirms]"
    bad = [f"{e.name} ({e.result})" for e in proof.entries if e.result != "used"]
    return head + (f"; not shown: {', '.join(bad[:6])}" if bad else "") + " [does not show every answer is hashed; a reviewer confirms]"


def _ai_detection_line(schema) -> str:
    ai = schema.ai_detection
    if ai.status == "not-run":
        return "- AI Detection: not run yet"
    line = f"- AI Detection: {ai.status}"
    d = ai.decision
    skipped = ai_detection.skip_reason(ai.logs)
    if skipped and not (d and not ai.decision_stale):
        line = f"- AI Detection: {skipped}"
    if d and not ai.decision_stale:
        line += f" -- {d['ruling']} by {d['adjudicator']} ({d['reason']}); the detector said {ai.detected_status}"
    elif d:
        line += f" -- the ruling by {d['adjudicator']} no longer applies (the files changed)"
    return line


def build_summary_markdown(
    schema: SubmissionSchema, total_cost_usd: float | None, cost_report: dict | None = None
) -> str:
    """C8: a README/summary rendered straight from already-verified run data
    -- no LLM call, so every field is a real value or an explicit "not run
    yet" / "not recorded" -- never a [fill] placeholder ship. Used by
    routers.submissions.get_evidence_bundle. Extend this, not a separate
    template file, when a deliverable needs another field: every value here
    traces back to SubmissionSchema, so it can't drift from what the
    platform actually recorded."""
    c = schema.checksum
    if c.consistent is True:
        checksum_line = f"Consistent across all runs (`{c.canonical}`)."
    elif c.consistent is False:
        checksum_line = (
            f"**MISMATCH** -- {', '.join(c.mismatched)} ran against a different task version "
            f"than the rest of this submission's runs (canonical: `{c.canonical}`). Every result "
            "below may describe more than one task version; re-run before trusting this summary."
        )
    else:
        checksum_line = "Not enough Harbor-backed runs yet to compare."

    lines = [
        f"# {schema.task_name or 'Untitled task'} — Evaluation Summary",
        "",
        f"Submission: `{schema.id}`",
        f"Task checksum: {checksum_line}",
        "",
        "## Gates",
        f"- Build: {_fmt_status(schema.build.status)}",
        (
            f"- Oracle ({schema.oracle.n}x): {_fmt_status(schema.oracle.status)}"
            + (
                f", all {schema.oracle.n} runs passed"
                if schema.oracle.all_passed
                else ", not all runs passed" if schema.oracle.all_passed is False else ""
            )
        ),
        *([f"  - FLAKY: {schema.oracle.flaky_note}"] if schema.oracle.flaky else
          [f"  - NOTE: {schema.oracle.flaky_note}"] if schema.oracle.flaky_note else []),
        *([f"  - Under CPU load: {schema.oracle.stress_note}"] if schema.oracle.stress_note else []),
        f"- Nop: {_fmt_status(schema.nop.status)}"
        + (f" (reward={schema.nop.reward})" if schema.nop.reward is not None else ""),
        *(
            [f"- AI Judge Check: BLOCKED. {ai_judge.BLOCKED} ({', '.join(schema.ai_judge_review.files)})."]
            if schema.ai_judge_review.judged else []
        ),
        f"- Sufficiency: {_fmt_status(schema.sufficiency.status)}"
        + (
            f" (the first judge failed it; cleared by a second opinion from {schema.sufficiency.decided_by})"
            if schema.sufficiency.decided_by and schema.sufficiency.status == "passed"
            else f" (the first judge failed it; a second opinion from {schema.sufficiency.decided_by} confirmed it)"
            if schema.sufficiency.decided_by
            else ""
        ),
        "",
        "## Agent Trials",
        f"- N: {schema.agent_trials.n}",
        f"- Pass rate: {_fmt_pct(schema.agent_trials.pass_rate)}"
        + (f" ({schema.agent_trials.pass_rate_text})" if schema.agent_trials.pass_rate_text else ""),
        *(
            ["- By model: " + "; ".join(
                f"{g.agent or '?'}/{g.model or 'default model'}: {g.passed} of {g.n}" for g in schema.agent_trials.by_model
            )]
            if len(schema.agent_trials.by_model) > 1
            else []
        ),
        *(
            [f"- Evidence set: {_json_field(schema.evidence_set.logs, 'set') or 'unknown'}, "
             f"{_fmt_status(schema.evidence_set.status)}"]
            if schema.evidence_set.status != "not-run"
            else []
        ),
        *_suspect_pass_lines(schema.agent_trials),
        *_code_signature_lines(schema.agent_trials),
        *(
            [
                f"- Logs that do not match Harbor's record: trial {', '.join('#' + str(i) for i in schema.agent_trials.unconfirmed_logs)}. "
                "What those logs say the agent did is unconfirmed (it may have been edited)."
            ]
            if schema.agent_trials.unconfirmed_logs
            else []
        ),
        *(
            [
                f"- Refused: {schema.agent_trials.refusals} of {schema.agent_trials.n} trials "
                f"(pass rate without them: {_fmt_pct(schema.agent_trials.pass_rate_excluding_refusals)})"
            ]
            if schema.agent_trials.refusals
            else []
        ),
        *(
            [
                f"- Grader errors: {schema.agent_trials.grader_errors} of {schema.agent_trials.n} trials "
                "(the verifier broke, no score; left out of the pass rate and pass@k, rerun them)"
            ]
            if schema.agent_trials.grader_errors
            else []
        ),
        *(
            [
                f"- No valid reward: {schema.agent_trials.no_valid_reward} of {schema.agent_trials.n} trials "
                "(Harbor's error policy says the reward cannot be trusted, for example a cancelled trial; "
                "left out of the pass rate and pass@k)"
            ]
            if schema.agent_trials.no_valid_reward
            else []
        ),
        *_agent_web_use_lines(schema),
    ]
    if schema.oracle.grader_errors:
        lines.insert(
            lines.index("## Agent Trials") - 1,
            f"- Oracle grader errors: {schema.oracle.grader_errors} of {schema.oracle.n} run(s) "
            "(the verifier broke, no score; rerun them)",
        )
    if schema.agent_trials.pass_at_k:
        pass_k_line = ", ".join(
            f"pass@{k}: {_fmt_pct(v)}"
            for k, v in sorted(schema.agent_trials.pass_at_k.items(), key=lambda kv: int(kv[0]))
        )
        lines.append(f"- {pass_k_line}")
        if schema.agent_trials.pass_hat_k:
            lines.append("- " + ", ".join(
                f"pass^{k}: {_fmt_pct(v)}"
                for k, v in sorted(schema.agent_trials.pass_hat_k.items(), key=lambda kv: int(kv[0]))
            ) + " (every one of k trials passes: consistency, not just capability)")
    else:
        lines.append("- pass@k: not run yet")

    if schema.result_warnings:
        lines += ["", "## Results review (advisory, read from the stored runs)",
                  *(f"- WARNING {w}" for w in schema.result_warnings)]

    verifier_lines = _verifier_lines(schema)
    if verifier_lines:
        lines += ["", "## Verifier reports (per-test results behind the rewards)", *verifier_lines]

    lines += [
        "",
        "## Advisory checks",
        f"- Leakage Scan: {_fmt_status(schema.leakage_scan.status)}",
        _worker_line(schema),
        _worker_probe_line(schema),
        _hash_proof_line(schema),
        *_oracle_solution_lines(schema),
        _ai_detection_line(schema),
        (
            f"- Static Checks: {_fmt_status(schema.static_checks.status)}"
            + (
                f" ({json.loads(schema.static_checks.logs)['fail_count']} fail, "
                f"{json.loads(schema.static_checks.logs)['warn_count']} warn)"
                if schema.static_checks.logs
                else ""
            )
        ),
        (
            f"- TB Static Checks: {_fmt_status(schema.tb_static_checks.status)}"
            + (
                f" ({json.loads(schema.tb_static_checks.logs)['pass_count']} pass, "
                f"{json.loads(schema.tb_static_checks.logs)['fail_count']} fail, "
                f"{json.loads(schema.tb_static_checks.logs).get('skip_count', 0)} not run)"
                if schema.tb_static_checks.logs
                else ""
            )
        ),
        f"- Rubric Check: {_fmt_status(schema.rubric_check.status)}"
        + (
            f" (scored by a second opinion from {schema.rubric_check.decided_by}; the first run "
            + ("scored nothing)" if schema.rubric_check.first_status == "failed" else "failed blocking criteria)")
            if schema.rubric_check.decided_by
            else ""
        ),
        f"- Cheat Trial: {_fmt_status(schema.cheat_trial.status)}"
        + (f" ({schema.cheat_trial.summary})" if schema.cheat_trial.summary else ""),
        f"- Answer Exposure: {_fmt_status(schema.answer_exposure.status)}"
        + (f" ({_json_field(schema.answer_exposure.logs, 'warn_count')} warning(s))" if schema.answer_exposure.logs else ""),
        _tier0_summary_line(schema.tier0),
        _tier1_summary_line(schema.tier1),
        _tier2_summary_line(schema.tier2, schema.tier1),
        f"- Fresh build (no cache, Oracle): {_fmt_status(schema.fresh_build.status)}",
        _verifier_soak_line(schema.verifier_soak),
        f"- Failure Analysis: {_fmt_status(schema.failure_analysis.status)}",
        f"- Review Report: {_fmt_status(schema.review_report.status)}",
        *cheat_evidence_lines(schema),
        "",
        "## Cost",
        f"- Total recorded LLM spend for this submission: "
        + (f"${total_cost_usd:.4f}" if total_cost_usd is not None else "not recorded"),
    ]
    if cost_report and cost_report["records"]:
        lines += cost_table_lines(cost_report)
        lines += ["", "| Stage | Model | Calls | Cost (USD) |", "|---|---|---|---|"]
        for g in sorted(cost_report["by_stage_and_model"], key=lambda g: g["stage"]):
            lines.append(f"| {g['stage']} | {g['model']} | {g['calls']} | ${g['cost_usd']:.4f} |")
        lines.append("- Full per-call breakdown: see `cost` in the evidence JSON.")
    return "\n".join(lines) + "\n"

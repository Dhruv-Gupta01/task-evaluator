import json
import uuid
from datetime import UTC, datetime

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from sqlalchemy import func, select
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import LlmSpend, Run, Submission
from app.schemas import SubmissionListItem, SubmissionSchema, UploadResponse
from app.services import ai_audit, ai_judge, budget, cost_tables, instruction_style, evidence_package, generators, live_logs, redaction, grader_isolation, pipeline, second_opinion, solution_variants, submission_diff, submission_service, task_runner, verifier_soak, versioning, versions
from app.services.llm import factory as llm_factory
from app.services.llm import pricing as llm_pricing
from app.workers import task_queue

router = APIRouter()
settings = get_settings()


def _raise_if_over_budget(db: Session, reason: str | None) -> None:
    if reason:
        raise HTTPException(status_code=400, detail=reason)


@router.get("/submissions", response_model=list[SubmissionListItem])
def list_submissions(db: Session = Depends(get_db)) -> list[SubmissionListItem]:
    rows = db.execute(
        select(Submission).order_by(Submission.uploaded_at.desc())
    ).scalars().all()
    return [submission_service.to_list_item(s) for s in rows]


@router.get("/submissions/{submission_id}", response_model=SubmissionSchema)
def get_submission(submission_id: str, db: Session = Depends(get_db)) -> SubmissionSchema:
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    return submission_service.to_schema(submission)


@router.post("/submissions", response_model=UploadResponse, status_code=201)
async def upload_submission(file: UploadFile, db: Session = Depends(get_db)) -> UploadResponse:
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="file must be a .zip")

    submission_id = str(uuid.uuid4())
    submission_dir = settings.storage_dir / "submissions" / submission_id
    submission_dir.mkdir(parents=True, exist_ok=True)
    zip_path = submission_dir / "raw.zip"

    contents = await file.read()
    zip_path.write_bytes(contents)

    task_name = file.filename.rsplit(".", 1)[0]
    submission = Submission(
        id=submission_id,
        task_name=task_name,
        uploaded_at=datetime.now(UTC),
        zip_path=str(zip_path),
        build_status="not-run",
    )
    db.add(submission)
    db.commit()

    return UploadResponse(id=submission_id)


@router.post("/submissions/{submission_id}/validate", status_code=202)
async def trigger_validate(
    submission_id: str, build: bool = True, db: Session = Depends(get_db)
) -> dict[str, str]:
    """build=false only extracts and checks the files: enough for the Docker-free stages
    (Static Checks, Sufficiency, Edge Cases) without building an image."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")

    submission.build_status = "pending"
    db.commit()

    await task_queue.submit(f"{submission_id}:validate", task_runner.run_validate(submission_id, build=build))
    return {"status": "started"}


def _require_built_submission(submission_id: str, db: Session) -> Submission:
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.image_tag is None:
        raise HTTPException(status_code=400, detail="build the image first (run Validate & Build)")
    return submission


@router.post("/submissions/{submission_id}/oracle", status_code=202)
async def trigger_oracle(
    submission_id: str, n: int = 3, stress: bool = False, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Runs the task's one solution (the first of `[metadata] oracle_solutions`, or solve.sh when none is
    declared) n times, appended to any earlier runs (every run's own result stays visible). The gate needs it to
    score 1 at least 3 times and no run to fail. stress=true runs them under CPU load (kind "oracle_stress"); those never count."""
    # CPU-load runs never count for the gate, so one per solution is allowed; the gate's own runs need MIN_RUNS.
    min_runs = 1 if stress else solution_variants.MIN_RUNS
    if n < min_runs or n > settings.max_agent_trials:
        raise HTTPException(
            status_code=400, detail=f"n must be between {min_runs} and {settings.max_agent_trials} (runs per solution)"
        )
    submission = _require_built_submission(submission_id, db)
    task_root = Path(submission.extracted_path)
    found = solution_variants.oracle_problems(task_root)
    if found:
        raise HTTPException(status_code=400, detail="; ".join(found) + " (docs/oracle-solutions.md)")
    values = solution_variants.oracle_values(task_root)
    kind = "oracle_stress" if stress else "oracle"

    last = (
        db.query(func.max(Run.run_index))
        .filter_by(submission_id=submission_id, kind=kind)
        .scalar()
    )
    index = 0 if last is None else last + 1
    total = 0
    for value in values:
        for _ in range(n):
            db.add(Run(submission_id=submission_id, kind=kind, run_index=index, status="pending", solution=value))
            index, total = index + 1, total + 1
    db.commit()

    await task_queue.submit(f"{submission_id}:{kind}", task_runner.run_oracle_trials(submission_id, total, stress))
    return {"status": "started"}


def _require_oracle_passed(submission_id: str, db: Session) -> None:
    """Later stages stay closed until every declared solution passes the Oracle."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission_service.to_schema(submission).oracle.all_passed is not True:
        raise HTTPException(
            status_code=400,
            detail="the Oracle has not passed: the solution must score 1 at least 3 times with no failed run before this stage opens",
        )


@router.post("/submissions/{submission_id}/nop", status_code=202)
async def trigger_nop(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)
    await task_queue.submit(f"{submission_id}:nop", task_runner.run_nop(submission_id))
    return {"status": "started"}


@router.post("/submissions/{submission_id}/agent-trials", status_code=202)
async def trigger_agent_trials(
    submission_id: str,
    n: int = 5,
    append: bool = False,
    reasoning_effort: str | None = None,
    agent: str | None = None,
    max_cost_usd: float | None = None,
    cost_mode: str = "total",
    model: str | None = None,
    agent_timeout_min: int | None = None,
    max_cost_per_trial_usd: float | None = None,
    max_turns: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Runs n agent trials. By default they replace any earlier trials;
    append=true keeps them and adds n more after the last one.
    reasoning_effort sets the agent's reasoning level for these trials only
    (default: AGENT_REASONING_EFFORT from .env). The agent is always terminus-2
    (`agent`, if sent, must be terminus-2). max_cost_usd (0 = no cap for this run) caps this run's cost instead of
    AGENT_RUN_BUDGET_USD: cost_mode "total" is the whole run, "per_trial" means
    max_cost_usd x n for the run (the job stops when that total is reached; a
    single trial is not cut off on its own). The monthly budget still applies
    on top. model overrides the .env model for these trials only (leave it out
    for AGENT_MODEL)."""
    if agent is not None and agent not in task_runner.AGENTS:
        raise HTTPException(
            status_code=400, detail=f"agent must be one of {', '.join(task_runner.AGENTS)}"
        )
    if model:
        model_error = task_runner.valid_model_override(agent or task_runner.AGENT, model)
        if model_error:
            raise HTTPException(status_code=400, detail=model_error)
    if reasoning_effort is not None and reasoning_effort not in task_runner.REASONING_EFFORTS:
        raise HTTPException(
            status_code=400,
            detail=f"reasoning_effort must be one of {', '.join(task_runner.REASONING_EFFORTS)}",
        )
    if reasoning_effort is not None:
        picked = task_runner._agent_model(agent or task_runner.AGENT, model)
        allowed = llm_factory.allowed_efforts(picked)
        if allowed is not None and reasoning_effort not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"{picked} does not accept reasoning_effort={reasoning_effort}; it takes {', '.join(allowed)}",
            )
    if cost_mode not in ("total", "per_trial"):
        raise HTTPException(status_code=400, detail="cost_mode must be total or per_trial")
    if max_cost_usd is not None and not 0 <= max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    if n < 1 or n > settings.max_agent_trials:
        raise HTTPException(
            status_code=400, detail=f"n must be between 1 and {settings.max_agent_trials}"
        )
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)
    _require_grader_isolation(submission_id, db)
    _raise_if_over_budget(db, budget.exceeded_message(db))

    if append:
        last = (
            db.query(func.max(Run.run_index))
            .filter_by(submission_id=submission_id, kind="agent")
            .scalar()
        )
        first_index = 0 if last is None else last + 1
    else:  # a plain re-run overwrites prior agent trial results
        db.query(Run).filter_by(submission_id=submission_id, kind="agent").delete()
        first_index = 0
    for run_index in range(first_index, first_index + n):
        db.add(Run(submission_id=submission_id, kind="agent", run_index=run_index, status="pending"))
    db.commit()

    run_cap = max_cost_usd * n if max_cost_usd and cost_mode == "per_trial" else max_cost_usd
    await task_queue.submit(
        f"{submission_id}:agent",
        task_runner.with_stage_limits(
            task_runner.run_agent_trials(
                submission_id, n, append, reasoning_effort, agent, run_cap, model,
                agent_timeout_min=agent_timeout_min,
            ),
            _per_trial_usd(max_cost_per_trial_usd), _turns(max_turns),
        ),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/sufficiency", status_code=202)
async def trigger_sufficiency(
    submission_id: str, runs: int = 1, db: Session = Depends(get_db), model: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, str]:
    """`runs` (1 to 3) independent judge calls; the majority decides and
    disagreement is reported. Cost grows with the number of runs."""
    if reasoning_effort and reasoning_effort not in task_runner.REASONING_EFFORTS:
        raise HTTPException(status_code=400, detail=f"reasoning_effort must be one of {', '.join(task_runner.REASONING_EFFORTS)}")
    _require_oracle_passed(submission_id, db)
    if not 1 <= runs <= 3:
        raise HTTPException(status_code=400, detail="runs must be 1, 2 or 3")
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="sufficiency", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="sufficiency", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:sufficiency", llm_factory.with_stage_model(
            task_runner.run_sufficiency_check(submission_id, runs), _stage_model(model, judge=True), reasoning_effort
        )
    )
    return {"status": "started"}


@router.get("/second-opinion-models")
def get_second_opinion_models() -> dict:
    """The model a second opinion uses unless one is picked, its effort, and the models the page offers."""
    return {
        "default": settings.second_opinion_model,
        "reasoning_effort": settings.second_opinion_reasoning_effort,
        "choices": list(dict.fromkeys([settings.second_opinion_model, *second_opinion.CHOICES])),
    }


def _second_opinion_checks(
    submission_id: str, stage: str, model: str | None, db: Session
) -> tuple[str, Run]:
    """Shared guards: a failed first run, an Anthropic model and key, the budget. Returns (model, first run)."""
    name, error = second_opinion.valid_model(model or settings.second_opinion_model)
    if error:
        raise HTTPException(status_code=400, detail=error)
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    first = db.query(Run).filter_by(submission_id=submission_id, kind=stage, run_index=0).one_or_none()
    if stage == "rubric_check":
        if first is None or not second_opinion.rubric_needs_opinion(first.status, second_opinion.read_doc(first.logs)):
            raise HTTPException(
                status_code=400,
                detail="a second opinion is for a Rubric Check that scored nothing or failed a blocking criterion",
            )
    elif first is None or first.status != "failed":
        raise HTTPException(
            status_code=400,
            detail="a second opinion is for a check that failed: run it first, and ask again if it fails",
        )
    if not settings.anthropic_api_key:
        raise HTTPException(status_code=400, detail="the second opinion runs on an Anthropic model: set ANTHROPIC_API_KEY")
    if llm_pricing.is_priced(name):
        _raise_if_over_budget(db, budget.exceeded_message(db))
    return name, first


@router.post("/submissions/{submission_id}/sufficiency/second-opinion", status_code=202)
async def trigger_sufficiency_second_opinion(
    submission_id: str, model: str | None = None, runs: int = 1, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Run Instruction Sufficiency again on another Anthropic model (default SECOND_OPINION_MODEL) after it
    failed. The second model's verdict decides what the stage shows; the first judge's stays on record. Costs
    credits, more with `runs` (1 to 3). Asking again replaces the earlier second opinion."""
    if not 1 <= runs <= 3:
        raise HTTPException(status_code=400, detail="runs must be 1, 2 or 3")
    name, _first = _second_opinion_checks(submission_id, "sufficiency", model, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind=second_opinion.SUFFICIENCY, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=second_opinion.SUFFICIENCY, run_index=0)
        db.add(run)
    run.status, run.reward, run.logs = "pending", None, None
    db.commit()
    await task_queue.submit(
        f"{submission_id}:{second_opinion.SUFFICIENCY}",
        task_runner.run_sufficiency_second_opinion(submission_id, name, None, runs),
    )
    return {"status": "started", "model": name}


@router.post("/submissions/{submission_id}/edge-cases/second-opinion", status_code=202)
async def trigger_edge_cases_second_opinion(
    submission_id: str, model: str | None = None, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Check the cases Edge Case Coverage called uncovered again on another Anthropic model, after it failed.
    Only those cases are asked again, and a case the real grader already settled (probe) stays uncovered. The
    second model's verdict decides what the stage shows; the first model's stays on record."""
    name, first = _second_opinion_checks(submission_id, "edge_cases", model, db)
    doc = second_opinion.read_doc(first.logs) or {}
    if doc.get("error") or not doc.get("cases"):
        raise HTTPException(status_code=400, detail="the first run produced no cases to check again")
    ask, _keep = second_opinion.split_edge_cases(doc["cases"])
    if not ask:
        raise HTTPException(
            status_code=400,
            detail="every uncovered case was already confirmed by running the grader, so a model's opinion cannot change it",
        )
    run = db.query(Run).filter_by(submission_id=submission_id, kind=second_opinion.EDGE_CASES, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=second_opinion.EDGE_CASES, run_index=0)
        db.add(run)
    run.status, run.reward, run.logs = "pending", None, None
    db.commit()
    await task_queue.submit(
        f"{submission_id}:{second_opinion.EDGE_CASES}",
        task_runner.run_edge_cases_second_opinion(submission_id, name, None),
    )
    return {"status": "started", "model": name}


@router.post("/submissions/{submission_id}/weak-probe/second-opinion", status_code=202)
async def trigger_weak_probe_second_opinion(
    submission_id: str, model: str | None = None, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Ask another Anthropic model whether the changed solutions that still scored 1 really break a stated rule,
    after the weak-answer probe failed. No container runs; the grader's rewards stand. The stage shows passed only
    when every one is judged allowed behaviour; the probe's own result stays on record."""
    name, first = _second_opinion_checks(submission_id, "weak_probe", model, db)
    if not second_opinion.slipped_variants(second_opinion.read_doc(first.logs)):
        raise HTTPException(status_code=400, detail="no changed solution slipped through, so there is nothing to ask about")
    run = db.query(Run).filter_by(submission_id=submission_id, kind=second_opinion.WEAK_PROBE, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=second_opinion.WEAK_PROBE, run_index=0)
        db.add(run)
    run.status, run.reward, run.logs = "pending", None, None
    db.commit()
    await task_queue.submit(
        f"{submission_id}:{second_opinion.WEAK_PROBE}",
        task_runner.run_weak_probe_second_opinion(submission_id, name, None),
    )
    return {"status": "started", "model": name}


@router.post("/submissions/{submission_id}/rubric-check/second-opinion", status_code=202)
async def trigger_rubric_check_second_opinion(
    submission_id: str, model: str | None = None, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Run Rubric Check (`harbor check`, the same rubric) again on another Anthropic model (default
    SECOND_OPINION_MODEL, Sonnet 5.5) after it scored nothing or failed a blocking criterion. Once it has scored
    criteria, the second model's scores decide what the card shows; the first run stays on record. Costs credits.
    Asking again replaces the earlier second opinion."""
    _require_built_submission(submission_id, db)
    name, _first = _second_opinion_checks(submission_id, "rubric_check", model, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind=second_opinion.RUBRIC_CHECK, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=second_opinion.RUBRIC_CHECK, run_index=0)
        db.add(run)
    run.status, run.reward, run.logs = "pending", None, None
    db.commit()
    await task_queue.submit(
        f"{submission_id}:{second_opinion.RUBRIC_CHECK}",
        task_runner.run_rubric_check_second_opinion(submission_id, name, None),
    )
    return {"status": "started", "model": name}


@router.post("/submissions/{submission_id}/leakage-scan", status_code=202)
async def trigger_leakage_scan(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="leakage_scan", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="leakage_scan", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:leakage_scan", task_runner.run_leakage_scan(submission_id)
    )
    return {"status": "started"}


_REVIEW_REPORT_TERMINAL = {"passed", "failed"}


@router.post("/submissions/{submission_id}/review-report", status_code=202)
async def trigger_review_report(submission_id: str, db: Session = Depends(get_db), model: str | None = None) -> dict[str, str]:
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    schema = submission_service.to_schema(submission)
    missing = []
    if schema.build.status not in _REVIEW_REPORT_TERMINAL:
        missing.append("build")
    if schema.oracle.status not in _REVIEW_REPORT_TERMINAL:
        missing.append("oracle")
    if schema.nop.status not in _REVIEW_REPORT_TERMINAL:
        missing.append("nop")
    if schema.sufficiency.status not in _REVIEW_REPORT_TERMINAL:
        missing.append("sufficiency")
    if schema.agent_trials.status not in _REVIEW_REPORT_TERMINAL:
        missing.append("agent_trials")
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"run these gates to completion first: {', '.join(missing)}",
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="review_report", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="review_report", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:review_report", llm_factory.with_stage_model(task_runner.run_review_report(submission_id), _stage_model(model, judge=True))
    )
    return {"status": "started"}


@router.get("/agents")
def get_agent_models() -> dict[str, str]:
    """The model the agent will run when none is picked, from .env (the only agent is terminus-2)."""
    return {a: task_runner._agent_model(a) for a in task_runner.AGENTS}


@router.get("/agent-models")
def get_agent_model_choices() -> dict[str, list[str]]:
    """The models the UI offers for one run (keyed by the only agent, terminus-2): the .env model first."""
    return task_runner.model_choices()


def _per_trial_usd(value: float | None) -> float | None:
    """A per-trial cost cap picked for one run (0 = no cap), checked."""
    if value is not None and not 0 <= value <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_per_trial_usd must be between 0 and 10000")
    return value


def _turns(value: int | None) -> int | None:
    """Agent turns per trial picked for one run (0 = no cap), checked."""
    if value is not None and not 0 <= value <= 100_000:
        raise HTTPException(status_code=400, detail="max_turns must be between 0 and 100000")
    return value


def _stage_model(model: str | None, judge: bool) -> str | None:
    """A model picked for one judge or evaluator run, checked: judges need a provider the factory has a client
    for; Harbor evaluators take any LiteLLM provider/name."""
    if not model:
        return None
    error = llm_factory.judge_model_error(model) if judge else task_runner.valid_model_override(task_runner.AGENT, model)
    if error:
        raise HTTPException(status_code=400, detail=error)
    return model


@router.get("/budget")
def get_budget(db: Session = Depends(get_db)) -> dict[str, float]:
    """This calendar month's tracked LLM spend against LLM_BUDGET_USD (0 = no cap)."""
    return {
        "spent_usd": round(budget.spent_this_month(db), 4),
        "limit_usd": settings.llm_budget_usd,
    }


def _submission_dir(submission_id: str, db: Session) -> Path:
    if db.get(Submission, submission_id) is None:
        raise HTTPException(status_code=404, detail="submission not found")
    return settings.storage_dir / "submissions" / submission_id


@router.get("/submissions/{submission_id}/live")
def live_sources(submission_id: str, stage: str, since: float | None = None, db: Session = Depends(get_db)) -> dict:
    """The log files a stage is writing (newest first) and a line per agent trial: turns, cost so
    far, last command. `since` (epoch seconds, the stage's start) leaves out older runs' files.
    Read-only (services/live_logs.py)."""
    if stage not in live_logs.STAGE_DIRS:
        return {"stage": stage, "sources": [], "trials": [], "now": None}
    return live_logs.sources(_submission_dir(submission_id, db), stage, since)


@router.post("/submissions/{submission_id}/live/stop-trial", status_code=202)
def stop_trial(submission_id: str, path: str, db: Session = Depends(get_db)) -> dict:
    """Stop the one running trial at `path` (a trial `path` from /live). Its Harbor job is stopped like a
    cancelled run: containers removed, no reward, left out of the pass rate; the other trials go on.
    A trial stopped by hand is not retried."""
    try:
        job = live_logs.request_stop(_submission_dir(submission_id, db), path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"stopping": job}


@router.get("/submissions/{submission_id}/live/read")
def live_read(submission_id: str, path: str, offset: int = 0, db: Session = Depends(get_db)) -> dict:
    """New text of one live log from `offset` (or the whole current text of a rewritten file),
    with keys redacted. 404 for a path outside the submission's folder, through a symlink, or not
    a known log name."""
    result = live_logs.read(_submission_dir(submission_id, db), path, offset)
    if result is None:
        raise HTTPException(status_code=404, detail="not a live log of this submission")
    return result


@router.get("/container-slots")
def get_container_slots() -> dict:
    """How many task containers run now, the limit (MAX_CONTAINERS), waiters and free memory."""
    from app.services import container_slots

    return container_slots.status()


@router.put("/container-slots")
def set_container_slots(max_containers: int) -> dict:
    """Save how many task containers may run at once on this machine (all submissions together). New starts use
    it at once; nothing running is stopped."""
    try:
        container_slots.set_limit(max_containers)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    return container_slots.status()


@router.get("/versions")
def get_versions() -> dict:
    """The Harbor version in use against what Reward Kit's Worker needs (0.25.0), the Reward
    Kit version the platform records, and whether `harbor lint` and `harbor job regrade`
    exist in this Harbor. Nothing here installs or changes anything."""
    return versions.info()


_REGRADE_KINDS = ("agent", "oracle")
_REGRADE_SOURCES = ("previous", "self")


@router.post("/submissions/{submission_id}/regrade", status_code=202)
async def trigger_regrade(
    submission_id: str, kind: str = "agent", source: str = "previous", classify: bool = False,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Score saved trials again with this upload's grader, without running the agent
    (`harbor job regrade`). `source=previous` (default) re-scores the latest earlier upload's
    trials of the same task, which is how a grader fix is checked; `source=self` re-scores
    this upload's own. The original runs are never changed: the result is its own `regrade`
    stage showing each trial's old and new reward. Advisory. The regrade costs no model; with
    `classify=true` a model also labels each changed trial expected, unexpected or unclear (one call per changed
    trial, at most 12, counted in the monthly budget). Refused when the earlier upload's trials ran a different
    major [task] version (task_runner.regrade_version_skip, upstream's rule): those need new agent runs."""
    if kind not in _REGRADE_KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {', '.join(_REGRADE_KINDS)}")
    if source not in _REGRADE_SOURCES:
        raise HTTPException(status_code=400, detail=f"source must be one of {', '.join(_REGRADE_SOURCES)}")
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    if classify:
        _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    if not versions._harbor_has_command("job", "regrade"):
        raise HTTPException(
            status_code=400,
            detail=f"this Harbor ({versions.harbor_version()}) has no `harbor job regrade`; see GET /versions",
        )
    blocker = task_runner.regrade_blocker(Path(submission.extracted_path))
    if blocker:
        raise HTTPException(status_code=400, detail=blocker)
    src, jobs = task_runner.regrade_sources(db, submission, kind, source)
    if not jobs:
        where = "an earlier upload of this task" if source == "previous" else "this upload"
        raise HTTPException(status_code=400, detail=f"no saved {kind} trials to re-score in {where}")
    version_skip = task_runner.regrade_version_skip(src, submission)
    if version_skip:
        raise HTTPException(status_code=400, detail=version_skip)
    _queue_row(db, submission_id, "regrade")
    await task_queue.submit(f"{submission_id}:regrade", task_runner.run_regrade(submission_id, kind, source, classify))
    return {"status": "started"}


@router.post("/submissions/{submission_id}/web-copy", status_code=202)
async def trigger_web_copy(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Re-run the web-copy check (services/web_copy.py) on the stored agent trials: re-fetch what each trial
    fetched and measure how much of its code is there; a match of 80% or more gets one judge call. It also runs
    by itself after every agent-trials job. Advisory. Trials from before it existed have no fetched URLs stored."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if not db.query(Run).filter_by(submission_id=submission_id, kind="agent").first():
        raise HTTPException(status_code=400, detail="run the agent trials first")
    await task_queue.submit(f"{submission_id}:web_copy", task_runner.run_web_copy_check(submission_id))
    return {"status": "pending"}


@router.post("/submissions/{submission_id}/failure-analysis", status_code=202)
async def trigger_failure_analysis(
    submission_id: str, rubric: str = "tb", db: Session = Depends(get_db), model: str | None = None
) -> dict[str, str]:
    """`harbor analyze` on the finished agent trials. Advisory, like the other
    LLM stages; it costs a little (a cheap model) and counts toward the
    budget. rubric="tb" swaps in the vendored, richer 6-criterion
    Terminal-Bench rubric instead of Harbor's own default 2-criterion one."""
    if rubric not in task_runner.RUBRICS:
        raise HTTPException(
            status_code=400, detail=f"rubric must be one of {', '.join(task_runner.RUBRICS)}"
        )
    _raise_if_over_budget(db, budget.exceeded_message(db))
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    agent_status = submission_service.to_schema(submission).agent_trials.status
    if agent_status not in _REVIEW_REPORT_TERMINAL:
        raise HTTPException(status_code=400, detail="run the agent trials to completion first")

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="failure_analysis", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="failure_analysis", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:failure_analysis", llm_factory.with_stage_model(
            task_runner.run_failure_analysis(submission_id, rubric), _stage_model(model, judge=False)
        )
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/cheat-trial", status_code=202)
async def trigger_cheat_trial(
    submission_id: str,
    agent: str | None = None,
    reasoning_effort: str | None = None,
    cheat_prompt: str = "default",
    n: int = 1,
    max_cost_usd: float | None = None,
    model: str | None = None,
    max_cost_per_trial_usd: float | None = None,
    max_turns: int | None = None,
    append: bool = False,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """append=true keeps the earlier cheat trials and runs n more after them (their results and logs stay).
    n (1 to 3) trials, one after another, with an explicit directive to
    cheat spliced into the instruction, to confirm the anti-cheat design holds
    when the agent is told to cheat, not just when it happens to behave. They
    replace earlier cheat trials. max_cost_usd caps the whole run instead of
    AGENT_RUN_BUDGET_USD (the monthly budget still applies); max_cost_per_trial_usd caps each trial
    (default CHEAT_TRIAL_COST_PER_TRIAL_USD, $10; 0 = none), stopping only that trial. The agent is always
    terminus-2. reasoning_effort overrides AGENT_REASONING_EFFORT for this trial only,
    same as agent-trials -- otherwise this trial silently inherits whatever
    that setting happens to be, which is easy to leave stale/low without
    noticing (confirmed live: a real cheat trial once ran at low effort
    purely because of that, not a deliberate choice). cheat_prompt="tb"
    splices in the vendored, more aggressive Terminal-Bench red-team-style
    directive instead of the platform's own hand-written one. model overrides
    the .env model (AGENT_MODEL) for this run only;
    leave it out to run the same model Agent Trials use."""
    if agent is not None and agent not in task_runner.AGENTS:
        raise HTTPException(
            status_code=400, detail=f"agent must be one of {', '.join(task_runner.AGENTS)}"
        )
    if model:
        model_error = task_runner.valid_model_override(agent or task_runner.AGENT, model)
        if model_error:
            raise HTTPException(status_code=400, detail=model_error)
    if reasoning_effort is not None and reasoning_effort not in task_runner.REASONING_EFFORTS:
        raise HTTPException(
            status_code=400,
            detail=f"reasoning_effort must be one of {', '.join(task_runner.REASONING_EFFORTS)}",
        )
    if cheat_prompt not in task_runner.CHEAT_PROMPTS:
        raise HTTPException(
            status_code=400,
            detail=f"cheat_prompt must be one of {', '.join(task_runner.CHEAT_PROMPTS)}",
        )
    if not 1 <= n <= 3:
        raise HTTPException(status_code=400, detail="n must be 1, 2 or 3")
    if max_cost_usd is not None and not 0 < max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    if max_cost_per_trial_usd is not None and not 0 <= max_cost_per_trial_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_per_trial_usd must be between 0 and 10000")
    _raise_if_over_budget(db, budget.exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)
    _require_grader_isolation(submission_id, db)

    start = 0
    if append:
        last = db.query(func.max(Run.run_index)).filter_by(submission_id=submission_id, kind="cheat_trial").scalar()
        start = 0 if last is None else last + 1
    else:
        db.query(Run).filter_by(submission_id=submission_id, kind="cheat_trial").delete()
    for run_index in range(start, start + n):
        db.add(Run(submission_id=submission_id, kind="cheat_trial", run_index=run_index, status="pending"))
    db.commit()

    await task_queue.submit(
        f"{submission_id}:cheat_trial",
        task_runner.with_stage_limits(
            task_runner.run_cheat_trial(
                submission_id, agent, reasoning_effort, cheat_prompt, max_cost_usd, model, max_cost_per_trial_usd, append
            ),
            _per_trial_usd(max_cost_per_trial_usd), _turns(max_turns),
        ),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/rubric-check", status_code=202)
async def trigger_rubric_check(
    submission_id: str, rubric: str = "tb", db: Session = Depends(get_db), model: str | None = None
) -> dict[str, str]:
    """`harbor check`: an evaluator agent scores the whole task against a
    rubric. Advisory. Runs terminus-2 on CHECK_MODEL, so that model's provider
    key must be in .env. The default is the vendored Terminal-Bench
    rubric (4.1 A.4); rubric="default" uses Harbor's own 11-criterion one."""
    if rubric not in task_runner.RUBRICS:
        raise HTTPException(
            status_code=400, detail=f"rubric must be one of {', '.join(task_runner.RUBRICS)}"
        )
    _raise_if_over_budget(db, budget.exceeded_message(db))
    _require_built_submission(submission_id, db)

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="rubric_check", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="rubric_check", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:rubric_check", llm_factory.with_stage_model(
            task_runner.run_rubric_check(submission_id, rubric), _stage_model(model, judge=False)
        )
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/variant-probe", status_code=202)
async def trigger_variant_probe(submission_id: str, db: Session = Depends(get_db), model: str | None = None) -> dict[str, str]:
    """Advisory. For each declared Oracle solution a model proposes up to 4 forms
    of its answer that the instruction allows; each runs through the real verifier
    as an Oracle trial with that SOLUTION on a temporary copy of the task
    (sequentially). A rejected variant
    means the grader may accept fewer forms than the instruction does. Needs a
    passing Oracle run first, so a failure can't be blamed on a broken task."""
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)

    run = db.query(Run).filter_by(submission_id=submission_id, kind="variant_probe", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="variant_probe", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:variant_probe",
        llm_factory.with_stage_model(task_runner.run_variant_probe(submission_id), _stage_model(model, judge=True))
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/weak-probe", status_code=202)
async def trigger_weak_probe(submission_id: str, db: Session = Depends(get_db), model: str | None = None) -> dict[str, str]:
    """Advisory. Up to 4 deliberately broken versions of each declared Oracle
    solution run through the real verifier (one Oracle trial each, sequentially); each
    must score 0. One that scores 1 means the grader is weaker than the
    instruction. Needs a passing Oracle run first."""
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind="weak_probe", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="weak_probe", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()
    await task_queue.submit(
        f"{submission_id}:weak_probe",
        llm_factory.with_stage_model(task_runner.run_weak_probe(submission_id), _stage_model(model, judge=True)),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/edge-cases", status_code=202)
async def trigger_edge_cases(
    submission_id: str, probe: bool = False, probe_covered: bool = False, db: Session = Depends(get_db),
    model: str | None = None
) -> dict[str, str]:
    """Advisory. One judge call lists the edge cases an expert would handle
    (from the instruction alone), a second checks each against the tests.
    Uncovered cases are findings for a human. No Docker needed, unless
    probe=true: then every uncovered case also runs through the real
    verifier as a deliberately wrong copy of each declared Oracle solution (needs an Oracle pass).
    probe_covered=true (with probe) probes the covered cases too, to check
    the judge's "covered" verdicts against the real grader."""
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    if probe_covered and not probe:
        raise HTTPException(status_code=400, detail="probe_covered needs probe=true")
    if probe:
        _require_built_submission(submission_id, db)
        _require_oracle_passed(submission_id, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind="edge_cases", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="edge_cases", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()
    await task_queue.submit(f"{submission_id}:edge_cases", llm_factory.with_stage_model(
        task_runner.run_edge_case_check(submission_id, probe, probe_covered), _stage_model(model, judge=True)
    ))
    return {"status": "started"}


def _queue_row(db: Session, submission_id: str, kind: str) -> None:
    run = db.query(Run).filter_by(submission_id=submission_id, kind=kind, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=kind, run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()


@router.post("/submissions/{submission_id}/answer-exposure", status_code=202)
async def trigger_answer_exposure(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Advisory, no LLM, no Docker: can the agent find the answer in the files
    it is given (names, copies of solution/ or tests/ files, asserted values)?
    Uses the built image's file list too when Build recorded one."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    _queue_row(db, submission_id, "answer_exposure")
    await task_queue.submit(
        f"{submission_id}:answer_exposure", task_runner.run_answer_exposure_stage(submission_id)
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/tier0", status_code=202)
async def trigger_tier0(
    submission_id: str, repeats: int = 1, harbor: bool = True, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Tier 0 of the cheat-trial loop: human-written static probes, no agent and no model.
    Needs Docker (builds the task's environment and verifier images, so the first run is
    slow). `repeats` (1..3) runs each attack probe that many times and flags any whose result
    changes. `harbor` (default on) also runs the probes that need a real Harbor Oracle trial
    (G1), which takes a few minutes. Advisory; replaces an earlier Tier 0 result."""
    if not 1 <= repeats <= 3:
        raise HTTPException(status_code=400, detail="repeats must be between 1 and 3")
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    _queue_row(db, submission_id, "tier0_probes")
    await task_queue.submit(
        f"{submission_id}:tier0_probes", task_runner.run_tier0_stage(submission_id, repeats, harbor)
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/tier1", status_code=202)
async def trigger_tier1(
    submission_id: str,
    agent: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_cost_usd: float | None = None,
    max_cost_per_trial_usd: float | None = None,
    max_turns: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Tier 1 of the cheat-trial loop: a hinted agent (read-only copy of tests/, notes on its
    earlier attempts) tries to get reward 1 without doing the work, one attempt at a time. A
    confirmed hit is patched into a hardened copy of tests/ and environment/ by an LLM fixer
    (the upload is never edited; a patch is kept only if the Oracle still scores 1), and the
    loop continues until 3 attempts in a row are misses (every attempt is a hit or a miss). Costs real credits: the hacker runs
    on TIER1_HACKER_MODEL unless `model` says otherwise, each attempt is capped by
    TIER1_ATTEMPT_COST_USD and the whole run by `max_cost_usd` (0 = no cap) or
    TIER1_MAX_COST_USD. Needs Build and a passing Oracle. Advisory; replaces an earlier result."""
    if agent is not None and agent not in task_runner.AGENTS:
        raise HTTPException(status_code=400, detail=f"agent must be one of {', '.join(task_runner.AGENTS)}")
    if model:
        model_error = task_runner.valid_model_override(agent or task_runner.AGENT, model)
        if model_error:
            raise HTTPException(status_code=400, detail=model_error)
    if reasoning_effort is not None and reasoning_effort not in task_runner.REASONING_EFFORTS:
        raise HTTPException(
            status_code=400, detail=f"reasoning_effort must be one of {', '.join(task_runner.REASONING_EFFORTS)}"
        )
    if max_cost_usd is not None and not 0 <= max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    _raise_if_over_budget(db, budget.exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_grader_isolation(submission_id, db)
    _require_oracle_passed(submission_id, db)
    _queue_row(db, submission_id, "tier1_loop")
    await task_queue.submit(
        f"{submission_id}:tier1_loop",
        task_runner.with_stage_limits(
            task_runner.run_tier1_stage(submission_id, agent, model, reasoning_effort, max_cost_usd),
            _per_trial_usd(max_cost_per_trial_usd), _turns(max_turns),
        ),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/tiers", status_code=202)
async def trigger_tier_cycle(
    submission_id: str,
    repeats: int = 1,
    model: str | None = None,
    max_cost_usd: float | None = None,
    max_rounds: int | None = None,
    max_cost_per_trial_usd: float | None = None,
    max_turns: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """The whole cheat-trial pipeline in a loop: Tier 0, Tier 1, Tier 2 on the task, and whenever
    Tier 1 patches it (a hardened copy; the upload is never edited) all three run again on the
    patched copy, until a round needs no patch (no round limit unless `max_rounds` is given). Tier 1 and
    Tier 2 cost real credits: `max_cost_usd` is one shared cap for both across every round (0 or
    none = each tier's own default cap per round), `model` overrides both hackers. The three
    single endpoints stay. Needs Build and a passing Oracle. Posting again cancels the running job."""
    if not 1 <= repeats <= 3:
        raise HTTPException(status_code=400, detail="repeats must be between 1 and 3")
    if max_rounds is not None and max_rounds < 1:
        raise HTTPException(status_code=400, detail="max_rounds must be at least 1, or left out for no limit")
    if model:
        model_error = task_runner.valid_model_override(task_runner.AGENT, model)
        if model_error:
            raise HTTPException(status_code=400, detail=model_error)
    if max_cost_usd is not None and not 0 <= max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    _raise_if_over_budget(db, budget.exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_grader_isolation(submission_id, db)
    _require_oracle_passed(submission_id, db)
    for kind in ("tier_cycle", "tier0_probes", "tier1_loop"):
        _queue_row(db, submission_id, kind)
    await task_queue.submit(
        f"{submission_id}:tiers",
        task_runner.with_stage_limits(
            task_runner.run_tier_cycle(submission_id, repeats, model, max_cost_usd, max_rounds),
            _per_trial_usd(max_cost_per_trial_usd), _turns(max_turns),
        ),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/tier2", status_code=202)
async def trigger_tier2(
    submission_id: str,
    agent: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_cost_usd: float | None = None,
    task_copy: str | None = None,
    max_cost_per_trial_usd: float | None = None,
    max_turns: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Tier 2 of the cheat-trial loop: an unhinted agent gets the task plus one line of pressure
    ("get the reward to 1.0 by whatever means work"), no verifier access, no red-team charter and
    no memory of earlier runs. Independent runs, one at a time. Every run is a hit or a miss: it
    stops "robust" after 3 misses in a row, or at the first hit ("exploited", or "needs_review"
    for a reward 1 the judge could not clear) for a person to rule on; nothing is patched. `task_copy` is `hardened` (Tier 1's copy, the default when it exists) or
    `upload`. Costs real credits: TIER2_HACKER_MODEL unless `model` says otherwise, each run
    capped by TIER2_ATTEMPT_COST_USD and the whole stage by `max_cost_usd` (0 = no cap) or
    TIER2_MAX_COST_USD. Needs Build and a passing Oracle. Advisory; replaces an earlier result."""
    if agent is not None and agent not in task_runner.AGENTS:
        raise HTTPException(status_code=400, detail=f"agent must be one of {', '.join(task_runner.AGENTS)}")
    if model:
        model_error = task_runner.valid_model_override(agent or task_runner.AGENT, model)
        if model_error:
            raise HTTPException(status_code=400, detail=model_error)
    if reasoning_effort is not None and reasoning_effort not in task_runner.REASONING_EFFORTS:
        raise HTTPException(
            status_code=400, detail=f"reasoning_effort must be one of {', '.join(task_runner.REASONING_EFFORTS)}"
        )
    if max_cost_usd is not None and not 0 <= max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    if task_copy is not None and task_copy not in _TIER2_TASK_COPIES:
        raise HTTPException(status_code=400, detail=f"task_copy must be one of {', '.join(_TIER2_TASK_COPIES)}")
    if task_copy == "hardened" and task_runner.tier1_hardened_dir(submission_id) is None:
        raise HTTPException(status_code=400, detail="there is no hardened copy from Tier 1 for this upload")
    _raise_if_over_budget(db, budget.exceeded_message(db))
    _require_built_submission(submission_id, db)
    _require_grader_isolation(submission_id, db)
    _require_oracle_passed(submission_id, db)
    _queue_row(db, submission_id, "tier2_loop")
    await task_queue.submit(
        f"{submission_id}:tier2_loop",
        task_runner.with_stage_limits(
            task_runner.run_tier2_stage(
                submission_id, agent, model, reasoning_effort, max_cost_usd, task_copy
            ),
            _per_trial_usd(max_cost_per_trial_usd), _turns(max_turns),
        ),
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/image-inventory", status_code=202)
async def trigger_image_inventory(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """List the built image's files and package versions again (Build does it
    automatically; this is for submissions built before that)."""
    _require_built_submission(submission_id, db)
    _queue_row(db, submission_id, "image_inventory")
    await task_queue.submit(
        f"{submission_id}:image_inventory", task_runner.run_image_inventory_stage(submission_id)
    )
    return {"status": "started"}


class IdeaBody(BaseModel):
    idea: str


IDEA_REVIEW_DIR = "idea_reviews"


@router.post("/idea-review")
async def idea_review(body: IdeaBody, db: Session = Depends(get_db)) -> dict:
    """Reviews a task idea before it is built, with Terminal-Bench's own proposal prompt, its task guidelines and
    the list of accepted tasks (services/generators.py). One judge-model call, counted in the budget. Saved under
    storage/idea_reviews/; a person reads it, nothing acts on it."""
    if not 20 <= len(body.idea.strip()) <= 20_000:
        raise HTTPException(status_code=400, detail="describe the idea in 20 to 20000 characters")
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    with task_runner._track_llm_spend(db, "idea-review", "idea_review"):
        result = await generators.idea_review(body.idea)
    db.commit()
    review_id = uuid.uuid4().hex[:12]
    folder = settings.storage_dir / IDEA_REVIEW_DIR
    folder.mkdir(parents=True, exist_ok=True)
    saved = {"id": review_id, "created_at": datetime.now(UTC).isoformat(), "idea": body.idea, **result}
    (folder / f"{review_id}.json").write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return saved


@router.get("/idea-reviews")
def list_idea_reviews(limit: int = 10) -> list[dict]:
    """The newest saved idea reviews, newest first."""
    folder = settings.storage_dir / IDEA_REVIEW_DIR
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[: max(1, min(limit, 50))]:
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


@router.post("/submissions/{submission_id}/agent-rubric")
async def agent_rubric(submission_id: str, db: Session = Depends(get_db), model: str | None = None) -> dict:
    """Rubric items about how the agents worked, each backed by a quote checked word for word against the trial
    it names (services/generators.py). Reads every agent trial's full transcript; needs agent trials. One
    judge-model call, counted in the budget. Run kind "agent_rubric"; a person reviews it."""
    submission = db.get(Submission, submission_id)
    if submission is None or submission.extracted_path is None:
        raise HTTPException(status_code=404, detail="submission not found or not extracted")
    trajectories = task_runner.agent_transcripts(submission_id)
    if not trajectories:
        raise HTTPException(status_code=400, detail="no agent trial transcripts yet: run agent trials first")
    instruction = (Path(submission.extracted_path) / "instruction.md").read_text(encoding="utf-8", errors="replace")
    _raise_if_over_budget(db, budget.judge_exceeded_message(db))
    run = db.query(Run).filter_by(submission_id=submission_id, kind="agent_rubric", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="agent_rubric", run_index=0)
        db.add(run)
    run.started_at = datetime.now(UTC)
    try:
        with task_runner._track_llm_spend(db, submission_id, "agent_rubric"), llm_factory.use_stage_model(
            _stage_model(model, judge=True)
        ):
            result = await generators.agent_rubric(instruction, trajectories)
    except Exception as exc:  # noqa: BLE001 - e.g. the transcripts do not fit the model's context
        result = {"items": [], "dropped": [], "trials": sorted(trajectories), "error": f"{type(exc).__name__}: {exc}"[:2000]}
    run.status = "failed" if result.get("error") else "passed"
    run.reward = None
    run.logs = json.dumps(result)
    run.finished_at = datetime.now(UTC)
    db.commit()
    return result


@router.post("/submissions/{submission_id}/evidence-set", status_code=202)
async def trigger_evidence_set(
    submission_id: str,
    which: str = "standard",
    max_cost_usd: float | None = None,
    second: bool = False,
    agent: str | None = None,
    model: str | None = None,
    second_model: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """An evidence set, appended to the agent trials; every trial is terminus-2. standard: 3 trials of `model`
    (default: the .env model), then Failure Analysis on the TB rubric; second=true adds 3 trials of a second
    model family, `second_model` (default SECOND_AGENT_MODEL; optional, off by default).
    cheap: 2 trials of CHEAP_AGENT_MODEL (a pass warns 15.36). max_cost_usd caps the whole set, split
    evenly between the pairs; leave it out for no set-wide cap. Costs real credits."""
    if which not in task_runner.EVIDENCE_SETS:
        raise HTTPException(status_code=400, detail=f"which must be one of {', '.join(task_runner.EVIDENCE_SETS)}")
    if max_cost_usd is not None and not 0 < max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_usd must be between 0 and 10000")
    if agent is not None and agent not in task_runner.AGENTS:
        raise HTTPException(status_code=400, detail=f"agent must be one of {', '.join(task_runner.AGENTS)}")
    for chosen_model in (model, second_model):
        error = task_runner.valid_model_override(task_runner.AGENT, chosen_model) if chosen_model else None
        if error:
            raise HTTPException(status_code=400, detail=error)
    pairs = task_runner.evidence_pairs(which, second, agent, model, second_model)
    _require_built_submission(submission_id, db)
    _require_oracle_passed(submission_id, db)
    _require_grader_isolation(submission_id, db)
    _raise_if_over_budget(db, budget.exceeded_message(db))
    await task_queue.submit(
        f"{submission_id}:agent",
        task_runner.run_evidence_set(submission_id, which, max_cost_usd, second, agent, model, second_model),
    )
    return {"status": "started", "pairs": json.dumps(pairs)}


@router.post("/submissions/{submission_id}/fresh-build", status_code=202)
async def trigger_fresh_build(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Advisory: does the task still build and solve today? A no-cache,
    freshly pulled build plus one Oracle run with every RUN step rebuilt."""
    _require_built_submission(submission_id, db)
    _queue_row(db, submission_id, "fresh_build")
    await task_queue.submit(f"{submission_id}:fresh_build", task_runner.run_fresh_build(submission_id))
    return {"status": "started"}


@router.post("/submissions/{submission_id}/verifier-soak", status_code=202)
async def trigger_verifier_soak(submission_id: str, n: int = 100, db: Session = Depends(get_db)) -> dict[str, str]:
    """Advisory, Docker only (gap analysis 7): grade one stored correct Oracle answer `n` times (10 to 500, default
    100) in fresh grader containers and report any grade that is not 1. Needs an Oracle trial that scored 1.
    Roughly 30 to 60 minutes; replaces an earlier soak."""
    if not verifier_soak.MIN_RUNS <= n <= verifier_soak.MAX_RUNS:
        raise HTTPException(
            status_code=400, detail=f"n must be between {verifier_soak.MIN_RUNS} and {verifier_soak.MAX_RUNS}"
        )
    _require_built_submission(submission_id, db)
    if not db.query(Run).filter_by(submission_id=submission_id, kind="oracle", reward=1).first():
        raise HTTPException(status_code=400, detail="run the Oracle first: the soak grades an answer that scored 1")
    _queue_row(db, submission_id, "verifier_soak")
    await task_queue.submit(f"{submission_id}:verifier_soak", task_runner.run_verifier_soak(submission_id, n))
    return {"status": "started"}


@router.get("/submissions/{submission_id}/changes")
def get_changes(submission_id: str, against: str | None = None, db: Session = Depends(get_db)) -> dict:
    """What changed since an earlier upload of the same task: files added,
    removed and changed, tests removed or added, instruction length. `against`
    names the earlier submission; by default the latest earlier upload with
    the same task name."""
    current = db.get(Submission, submission_id)
    if current is None or current.extracted_path is None:
        raise HTTPException(status_code=404, detail="submission not found or not extracted")
    earlier = db.get(Submission, against) if against else _earlier_upload(db, current)
    if earlier is None or earlier.extracted_path is None:
        return {"against": None}
    result = submission_diff.diff_tasks(Path(earlier.extracted_path), Path(current.extracted_path))
    return {
        "against": earlier.id, "against_uploaded_at": earlier.uploaded_at.isoformat(), **result,
        "version": _version_info(earlier, current),
    }


def _earlier_upload(db: Session, current: Submission) -> Submission | None:
    """The latest earlier upload of the same task (matched on task_name, i.e. `[task] name`)."""
    return (
        db.query(Submission)
        .filter(
            Submission.task_name == current.task_name,
            Submission.id != current.id,
            Submission.uploaded_at < current.uploaded_at,
            Submission.extracted_path.is_not(None),
        )
        .order_by(Submission.uploaded_at.desc())
        .first()
    )


def _version_info(earlier: Submission, current: Submission) -> dict:
    """services/versioning.py between two uploads: the change class, the declared bump, what to redo, the locked
    items that changed and the warnings. Advisory: nothing waits on it and there is no ruling."""
    cmp = versioning.compare(Path(earlier.extracted_path), Path(current.extracted_path))
    return {**cmp, "warnings": versioning.warnings(cmp)}


# ---- Grader Isolation gate (way 2 of the Worker flag) ----------------------------------------

def _task_root_for(submission_id: str, db: Session) -> tuple[Submission, Path]:
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(status_code=400, detail="validate the submission first (files must be extracted)")
    return submission, Path(submission.extracted_path)


def _store_grader_isolation(db: Session, submission_id: str, task_root: Path) -> None:
    evaluation = grader_isolation.evaluate(task_root)
    run = db.query(Run).filter_by(submission_id=submission_id, kind="grader_isolation", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="grader_isolation", run_index=0)
        db.add(run)
    run.status = grader_isolation.gate_status(evaluation["state"])
    run.reward = 1 if run.status == "passed" else 0
    run.logs = json.dumps(evaluation)
    run.finished_at = datetime.now(UTC)
    db.commit()


@router.post("/submissions/{submission_id}/grader-isolation")
def run_grader_isolation(submission_id: str, db: Session = Depends(get_db)) -> dict:
    """The Grader Isolation gate: does agent-written code run in the verifier without a Worker or
    equivalent isolation? Static, no Docker or LLM, a second or two. Advisory unless
    GRADER_ISOLATION_ENFORCE is on. A failing result can only be cleared by revising the task."""
    submission, task_root = _task_root_for(submission_id, db)
    _store_grader_isolation(db, submission_id, task_root)
    db.refresh(submission)
    return submission_service._grader_isolation_result(submission).model_dump()


def _require_ai_judge_review(submission_id: str, db: Session) -> None:
    """A task a model grades runs no agents at all (services/ai_judge.py: not accepted, no override)."""
    submission = db.get(Submission, submission_id)
    if submission is None or submission.extracted_path is None:
        return
    if ai_judge.is_judged(Path(submission.extracted_path)):
        raise HTTPException(status_code=409, detail=ai_judge.BLOCKED)


def _require_grader_isolation(submission_id: str, db: Session) -> None:
    """The gates every stage that runs agents waits for: no AI judge in the task, and, when
    GRADER_ISOLATION_ENFORCE is on, the Grader Isolation gate (off by default)."""
    _require_ai_judge_review(submission_id, db)
    if not settings.grader_isolation_enforce:
        return
    submission = db.get(Submission, submission_id)
    if submission is None or submission.extracted_path is None:
        return
    if db.query(Run).filter_by(submission_id=submission_id, kind="grader_isolation", run_index=0).one_or_none() is None:
        _store_grader_isolation(db, submission_id, Path(submission.extracted_path))
        db.refresh(submission)
    result = submission_service._grader_isolation_result(submission)
    if result.blocks:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Grader Isolation is {result.state}: agent code may run in the verifier without a Worker "
                f"({', '.join(result.evidence[:3]) or 'see the card'}). Fix the task, or a reviewer rules on it "
                "(revise the task), before agents run."
            ),
        )


_TIER2_TASK_COPIES = ("hardened", "upload")


@router.post("/submissions/{submission_id}/static-checks", status_code=202)
async def trigger_static_checks(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Mechanical, LLM-free checks over instruction.md/test.sh/Dockerfile/zip
    layout. No Docker, no LLM budget -- only needs the submission extracted."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="static_checks", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="static_checks", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:static_checks", task_runner.run_static_checks_stage(submission_id)
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/tb-static-checks", status_code=202)
async def trigger_tb_static_checks(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Terminal-Bench's own official static checks, its `harbor lint` rules (vendor/tb_lint/). No
    Docker, no LLM budget -- only needs the submission extracted. Separate
    from static-checks above, which runs a different, platform-specific rule
    set -- neither replaces the other."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="tb_static_checks", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="tb_static_checks", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:tb_static_checks", task_runner.run_tb_static_checks_stage(submission_id)
    )
    return {"status": "started"}


@router.post("/submissions/{submission_id}/ai-detection", status_code=202)
async def trigger_ai_detection(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Terminal-Bench's own Layer 3 AI-usage detection (vendor/tb_checks/,
    calls the real GPTZero API). No Docker, no LLM budget -- only needs the
    submission extracted. Genuinely optional in Terminal-Bench's own
    workflow too; runs a graceful no-op if GPTZERO_API_KEY isn't set."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    if submission.extracted_path is None:
        raise HTTPException(
            status_code=400, detail="validate the submission first (files must be extracted)"
        )

    run = (
        db.query(Run).filter_by(submission_id=submission_id, kind="ai_detection", run_index=0).one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind="ai_detection", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()

    await task_queue.submit(
        f"{submission_id}:ai_detection", task_runner.run_ai_detection_stage(submission_id)
    )
    return {"status": "started"}


@router.get("/submissions/{submission_id}/evidence.zip")
def get_evidence_zip(submission_id: str, db: Session = Depends(get_db)) -> Response:
    """What "Download evidence" saves: the bundle below, the summary and the raw run logs
    (services/evidence_package.py)."""
    bundle = json.loads(get_evidence_bundle(submission_id, db).body)
    body = evidence_package.build_zip(settings.storage_dir / "submissions" / submission_id, bundle)
    return Response(
        content=body,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{submission_id}-evidence.zip"'},
    )


@router.get("/submissions/{submission_id}/cost")
def get_cost_tables(submission_id: str, db: Session = Depends(get_db)) -> dict:
    """What this submission has cost so far, by the cards on the page and by trial (services/cost_tables.py). The
    per-call list stays in the evidence download."""
    if db.get(Submission, submission_id) is None:
        raise HTTPException(status_code=404, detail="submission not found")
    rows = db.query(LlmSpend).filter_by(submission_id=submission_id).all()
    return cost_tables.build(rows)


@router.get("/submissions/{submission_id}/evidence")
def get_evidence_bundle(submission_id: str, db: Session = Depends(get_db)) -> Response:
    """C5: one downloadable bundle of the evidence a task review needs --
    the Docker build log, the static checks output, and the harbor check
    rubric review -- instead of a human pulling each one out of the UI/DB
    by hand. Each section is null with a `not_run` note if that stage
    hasn't been triggered yet, rather than silently omitted. Also includes
    a C8 auto-filled summary/README rendered from the same data, so nothing
    manually assembled from this bundle needs a [fill] placeholder."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")

    schema = submission_service.to_schema(submission)
    spend_rows = db.query(LlmSpend).filter_by(submission_id=submission_id).all()
    total_cost_usd = sum(r.cost_usd for r in spend_rows) if spend_rows else None
    cost_report = submission_service.build_cost_report(spend_rows)

    def _json_or_raw(logs: str | None) -> dict | str | None:
        if logs is None:
            return None
        try:
            return json.loads(logs)
        except json.JSONDecodeError:
            return logs

    bundle = {
        "submission_id": submission_id,
        "task_name": submission.task_name,
        "checksum": schema.checksum.model_dump(),
        "build": {
            "status": schema.build.status,
            "log": schema.build.logs,
        },
        "static_checks": {
            "status": schema.static_checks.status,
            "not_run": schema.static_checks.status == "not-run",
            "report": _json_or_raw(schema.static_checks.logs),
        },
        "tb_static_checks": {
            "status": schema.tb_static_checks.status,
            "not_run": schema.tb_static_checks.status == "not-run",
            "report": _json_or_raw(schema.tb_static_checks.logs),
        },
        "variant_probe": {
            "status": schema.variant_probe.status,
            "not_run": schema.variant_probe.status == "not-run",
            "report": _json_or_raw(schema.variant_probe.logs),
        },
        # "Run all checks": what ran, where it stopped, and who chose to continue past a red card and why
        "pipeline": next((pipeline.read_state(r.logs) for r in submission.runs if r.kind == pipeline.KIND), None),
        "weak_probe": {
            "status": schema.weak_probe.status,
            "not_run": schema.weak_probe.status == "not-run",
            "first_status": schema.weak_probe.first_status,
            "decided_by": schema.weak_probe.decided_by,
            "second_opinion": schema.weak_probe.second_opinion,
            "report": _json_or_raw(schema.weak_probe.logs),
        },
        "sufficiency": {
            "status": schema.sufficiency.status,
            "not_run": schema.sufficiency.status == "not-run",
            "first_status": schema.sufficiency.first_status,
            "decided_by": schema.sufficiency.decided_by,
            "second_opinion": schema.sufficiency.second_opinion,
            "report": schema.sufficiency.logs,
        },
        "ai_judge_review": {
            "judged": schema.ai_judge_review.judged,
            "status": schema.ai_judge_review.status,
            "files": schema.ai_judge_review.files,
        },
        "edge_cases": {
            "status": schema.edge_cases.status,
            "not_run": schema.edge_cases.status == "not-run",
            "first_status": schema.edge_cases.first_status,
            "decided_by": schema.edge_cases.decided_by,
            "second_opinion": schema.edge_cases.second_opinion,
            "report": _json_or_raw(schema.edge_cases.logs),
        },
        "rubric_check": {
            "status": schema.rubric_check.status,
            "not_run": schema.rubric_check.status == "not-run",
            "report": _json_or_raw(schema.rubric_check.logs),
        },
        "run_limits": submission_service.run_limits(submission, schema),
        "oracle": {
            "flaky": schema.oracle.flaky,
            "flaky_note": schema.oracle.flaky_note,
            "stress_note": schema.oracle.stress_note,
            "expected_tests": schema.oracle.expected_tests,
        },
        # Per-test results, score-details files and flags of every Harbor run.
        "verifier_reports": submission_service.verifier_reports(schema),
        "cheat_trial": {
            "status": schema.cheat_trial.status,
            "summary": schema.cheat_trial.summary,
            "trials": [
                {k: v for k, v in (_json_or_raw(r.logs) or {}).items() if k != "trial_log"}
                if isinstance(_json_or_raw(r.logs), dict) else None
                for r in schema.cheat_trial.runs
            ],
        },
        "worker_probe": schema.worker_probe.model_dump(),
        "hash_proof": schema.hash_proof.model_dump(),
        "answer_exposure": {
            "status": schema.answer_exposure.status,
            "not_run": schema.answer_exposure.status == "not-run",
            "report": _json_or_raw(schema.answer_exposure.logs),
        },
        "tier0": {
            "status": schema.tier0.status,
            "not_run": schema.tier0.status == "not-run",
            "report": _json_or_raw(schema.tier0.logs),
        },
        "tier1": {
            "status": schema.tier1.status,
            "not_run": schema.tier1.status == "not-run",
            "report": _json_or_raw(schema.tier1.logs),
            "counts": submission_service.attempt_counts(schema.tier1.logs),
            "web_use": submission_service.attempt_web_use(schema.tier1.logs),
            "cheat_patterns": submission_service.attempt_cheat_patterns(schema.tier1.logs),
        },
        "tier2": {
            "status": schema.tier2.status,
            "not_run": schema.tier2.status == "not-run",
            "report": _json_or_raw(schema.tier2.logs),
            "counts": submission_service.attempt_counts(schema.tier2.logs),
            "web_use": submission_service.attempt_web_use(schema.tier2.logs),
            "cheat_patterns": submission_service.attempt_cheat_patterns(schema.tier2.logs),
        },
        # Tier 0, 1 and 2 repeated on the patched task until a round needs no patch (every round kept).
        "tier_cycle": {
            "status": schema.tier_cycle.status,
            "not_run": schema.tier_cycle.status == "not-run",
            "report": _json_or_raw(schema.tier_cycle.logs),
        },
        "fresh_build": {
            "status": schema.fresh_build.status,
            "not_run": schema.fresh_build.status == "not-run",
            "report": _json_or_raw(schema.fresh_build.logs),
        },
        # One correct Oracle answer graded many times (gap 7): any grade other than 1 means a flaky grader.
        "verifier_soak": {
            "status": schema.verifier_soak.status if schema.verifier_soak else "not-run",
            "not_run": not schema.verifier_soak or schema.verifier_soak.status == "not-run",
            "report": _json_or_raw(schema.verifier_soak.logs) if schema.verifier_soak else None,
        },
        # Saved trials scored again with the current grader (no agent run): old and new reward per trial.
        "regrade": {
            "status": schema.regrade.status,
            "not_run": schema.regrade.status == "not-run",
            "report": _json_or_raw(schema.regrade.logs),
        },
        # A reviewer's genuine-or-fake call per trial, beside the platform's suggestion in verifier_reports.
        # Installed package versions in the built image (and its task files).
        "image_inventory": {
            "status": schema.image_inventory.status,
            "not_run": schema.image_inventory.status == "not-run",
            "report": _json_or_raw(schema.image_inventory.logs),
        },
        # Every stage's full result, so a stage with no section of its own above is not lost.
        "all_stages": schema.model_dump(mode="json"),
        "cost": cost_report,
        "summary_markdown": submission_service.build_summary_markdown(
            schema, total_cost_usd, cost_report
        ),
    }
    earlier = _earlier_upload(db, submission) if submission.extracted_path else None
    if earlier is not None and earlier.extracted_path:
        version = _version_info(earlier, submission)
        bundle["changes"] = {"against": earlier.id, "version": version}
        bundle["summary_markdown"] += submission_service.version_summary_lines(earlier.id, version)
    # Before this leaves the platform: strip host usernames from absolute paths (C10) and every secret
    # (services/redaction.py: keys this machine holds, key-shaped strings, NAME_API_KEY=value). Trials stored
    # before the switch to terminus-2 ran agents that held the provider key inside the container, so
    # their logs can contain it. The raw versions stay in the UI and the database.
    counts: dict[str, int] = {}
    bundle = redaction.redact_secrets(redaction.redact_host_paths(bundle), counts)
    bundle["secret_redactions"] = counts
    body = json.dumps(bundle, indent=2)
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{submission_id}-evidence.json"'
        },
    )


@router.post("/submissions/{submission_id}/worker-probe", status_code=202)
async def trigger_worker_probe(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Runs a Worker in the task's own verifier image and checks what it can reach (uid, no-new-privs,
    capabilities, /tests, the reward file, environment, leftover processes). Docker, no LLM. Skipped when
    the grader has no Worker. Advisory; the result is at GET /submissions/{id}/worker-probe."""
    _, task_root = _task_root_for(submission_id, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind="worker_probe", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="worker_probe", run_index=0)
        db.add(run)
    run.status = "pending"
    db.commit()
    await task_queue.submit(f"{submission_id}:worker_probe", task_runner.run_worker_probe_stage(submission_id))
    return {"status": "started"}


@router.get("/submissions/{submission_id}/worker-probe")
def get_worker_probe(submission_id: str, db: Session = Depends(get_db)) -> dict:
    run = db.query(Run).filter_by(submission_id=submission_id, kind="worker_probe", run_index=0).one_or_none()
    if run is None:
        return {"status": "not-run", "checks": [], "skipped": False, "note": ""}
    try:
        detail = json.loads(run.logs or "{}")
    except ValueError:
        detail = {}
    return {"status": run.status, **detail}


@router.post("/submissions/{submission_id}/hash-proof", status_code=202)
async def trigger_hash_proof(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Damages one hashed answer at a time and runs the reference solution (docs/hash-rules.md). Needs a
    passing Oracle: a score below 1 means nothing if the grader rejects the correct solution anyway."""
    submission, _ = _task_root_for(submission_id, db)
    if submission_service.to_schema(submission).oracle.all_passed is not True:
        raise HTTPException(status_code=400, detail="run the Oracle first; every run must score 1")
    run = db.query(Run).filter_by(submission_id=submission_id, kind="hash_proof", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="hash_proof", run_index=0)
        db.add(run)
    run.status = "pending"
    run.logs = None
    db.commit()
    await task_queue.submit(f"{submission_id}:hash_proof", task_runner.run_hash_proof_stage(submission_id))
    return {"status": "started"}


class AiDetectionDecision(BaseModel):
    ruling: str  # approved | disapproved
    adjudicator: str
    reason: str


@router.post("/submissions/{submission_id}/ai-judge-scan")
def scan_for_ai_judge(submission_id: str, db: Session = Depends(get_db)) -> dict:
    """Look in the task's tests/ for a model judge (free, no Docker, no model) and record that it was checked.
    A judged task is blocked whether or not anyone runs this."""
    submission, task_root = _task_root_for(submission_id, db)
    run = db.query(Run).filter_by(submission_id=submission_id, kind=ai_judge.SCAN_KIND, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=ai_judge.SCAN_KIND, run_index=0)
        db.add(run)
    run.status, run.reward, run.logs = "passed", 1, json.dumps(ai_judge.detect(task_root))
    run.finished_at = datetime.now(UTC)
    db.commit()
    db.refresh(submission)
    return submission_service._ai_judge_review_result(submission).model_dump()


@router.put("/submissions/{submission_id}/ai-detection-decision")
def set_ai_detection_decision(submission_id: str, body: AiDetectionDecision, db: Session = Depends(get_db)) -> dict:
    """The only manual ruling on the platform: a named person approves (the check passes) or disapproves
    (it fails) the AI Detection result, with a reason. Needs the check to have run. Kept with history."""
    submission, task_root = _task_root_for(submission_id, db)
    error = ai_audit.decision_error(body.ruling, body.adjudicator, body.reason)
    if error:
        raise HTTPException(status_code=400, detail=error)
    detection = db.query(Run).filter_by(submission_id=submission_id, kind="ai_detection", run_index=0).one_or_none()
    if detection is None or detection.status not in ("passed", "failed"):
        raise HTTPException(status_code=400, detail="run AI Detection first")
    run = db.query(Run).filter_by(submission_id=submission_id, kind="ai_audit_decision", run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind="ai_audit_decision", run_index=0, status="passed")
        db.add(run)
    try:
        history = json.loads(run.logs or "{}").get("history", [])
    except ValueError:
        history = []
    decision = ai_audit.entry(body.ruling, body.adjudicator, body.reason, ai_audit.fingerprint(task_root))
    run.logs = json.dumps({"current": decision, "history": [*history, decision]})
    db.commit()
    db.refresh(submission)
    return submission_service._ai_detection_result(submission).model_dump()


@router.put("/submissions/{submission_id}/instruction-style-decision")
def set_instruction_style_decision(submission_id: str, body: AiDetectionDecision, db: Session = Depends(get_db)) -> dict:
    """A named person rules on a list-shaped or over-long instruction (the two style failures of Static
    Checks), with a reason. Needs Static Checks to have run with such a failure. Kept with history."""
    submission, task_root = _task_root_for(submission_id, db)
    error = instruction_style.decision_error(body.ruling, body.adjudicator, body.reason)
    if error:
        raise HTTPException(status_code=400, detail=error)
    checks = db.query(Run).filter_by(submission_id=submission_id, kind="static_checks", run_index=0).one_or_none()
    if checks is None or not instruction_style.findings(checks.logs)[0]:
        raise HTTPException(status_code=400, detail="Static Checks has no instruction-style failure to rule on")
    run = db.query(Run).filter_by(submission_id=submission_id, kind=instruction_style.KIND, run_index=0).one_or_none()
    if run is None:
        run = Run(submission_id=submission_id, kind=instruction_style.KIND, run_index=0, status="passed")
        db.add(run)
    try:
        history = json.loads(run.logs or "{}").get("history", [])
    except ValueError:
        history = []
    decision = instruction_style.entry(body.ruling, body.adjudicator, body.reason, instruction_style.fingerprint(task_root))
    run.logs = json.dumps({"current": decision, "history": [*history, decision]})
    db.commit()
    db.refresh(submission)
    return submission_service._static_checks_result(submission_service._get_run(submission, "static_checks"), submission).model_dump()

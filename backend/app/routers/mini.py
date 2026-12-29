"""Runs the mini version (services/mini.py) on one submission through the same stage functions as the full page. The
state is one Run row (kind "mini"); every gate and trial result is read from its own rows, so a stage run from the
full console counts too."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.models import LlmSpend, Run, Submission
from app.routers import pipeline as pipeline_api
from app.routers import submissions as stages_api
from app.services import budget, mini, pipeline, second_opinion, submission_service, task_runner
from app.services.llm import factory as llm_factory
from app.workers import task_queue

router = APIRouter()
_POLL_SEC = 3
_QUEUE = {"build": "validate"}  # gate -> its task_queue suffix, where it is not the gate's own name


def _row(db: Session, sid: str) -> Run | None:
    return db.query(Run).filter_by(submission_id=sid, kind=mini.KIND, run_index=0).one_or_none()


def _save(db: Session, sid: str, doc: dict) -> None:
    row = _row(db, sid)
    if row is None:
        row = Run(submission_id=sid, kind=mini.KIND, run_index=0)
        db.add(row)
    row.status = {"running": "running", "done": "passed"}.get(doc["state"], "failed")
    row.started_at = row.started_at or datetime.now(UTC)
    row.logs = json.dumps(doc)
    db.commit()


class Pick(BaseModel):
    model: str
    effort: str


class AgentPick(Pick):
    agent: str


class Options(BaseModel):
    """What the page's pickers send. `second` null = no second opinion."""
    judge: Pick
    second: Pick | None = None
    agents: list[AgentPick] = Field(min_length=2, max_length=2)


# The models offered per harness and for the judges; any other name the harness or provider knows can be typed.
MODELS = {
    "claude-code": ["anthropic/claude-fable-5-2", "anthropic/claude-opus-5-6", "anthropic/claude-sonnet-5-6",
                    "anthropic/claude-haiku-5-5"],
    "codex": ["openai/gpt-6.3-astra", "openai/gpt-6-astra", "openai/gpt-6-sol", "openai/gpt-6-luna"],
}
MODELS["terminus-2"] = [*MODELS["claude-code"], *MODELS["codex"], "openrouter/z-ai/glm-5.3"]
JUDGES = ["anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-6", "anthropic/claude-opus-5-6",
          "anthropic/claude-fable-5-2", "openai/gpt-6-luna", "openai/gpt-6-sol", "openai/gpt-6.3-astra"]


def default_options() -> dict:
    s = get_settings()
    return {
        "judge": {"model": s.mini_judge_model, "effort": s.mini_judge_effort},
        "second": {"model": s.mini_second_model, "effort": s.mini_second_effort},
        "agents": [
            {"agent": "claude-code", "model": s.mini_claude_model, "effort": s.mini_claude_effort},
            {"agent": "codex", "model": s.mini_codex_model, "effort": s.mini_codex_effort},
        ],
    }


def options_error(options: dict) -> str | None:
    """Why a run with these picks cannot start, or None. Checked before anything is spent."""
    return _picks_error([p for p in (options["judge"], options["second"]) if p], options["agents"])


def _picks_error(judges: list[dict], agents: list[dict]) -> str | None:
    for pick in [*judges, *agents]:
        if pick["effort"] not in task_runner.REASONING_EFFORTS:
            return f"reasoning must be one of {', '.join(task_runner.REASONING_EFFORTS)}"
        if error := task_runner.valid_model_override("", pick["model"]):
            return error
        allowed = llm_factory.allowed_efforts(pick["model"])
        if allowed and pick["effort"] not in allowed:
            return f"{pick['model']} takes only {', '.join(allowed)} reasoning"
    for pick in judges:
        if error := llm_factory.judge_model_error(pick["model"]):
            return f"Instruction Sufficiency: {error}"
        if llm_factory.needs_responses_api(pick["model"], pick["effort"]):
            return f"Instruction Sufficiency: {pick['model']} cannot run at max as a judge, pick xhigh or lower"
        provider = pick["model"].split("/", 1)[0]
        if not getattr(get_settings(), f"{provider}_api_key", None):
            return f"The model '{pick['model']}' needs {provider.upper()}_API_KEY in backend/.env."
    for pick in agents:
        if pick["agent"] not in mini.HARNESSES:
            return f"the harness must be one of {', '.join(mini.HARNESSES)}"
        if error := task_runner._agent_config_error(pick["agent"], pick["model"]):
            return error
    return None


def _trials(db: Session, sid: str, doc: dict) -> list[dict]:
    """The state's trials with what their Run rows say now."""
    rows = {r.run_index: r for r in db.query(Run).filter_by(submission_id=sid, kind="agent")}
    costs: dict[int, float] = {}
    for spend in db.query(LlmSpend).filter_by(submission_id=sid, stage="agent_trials"):
        if spend.trial_index is not None:
            costs[spend.trial_index - 1] = costs.get(spend.trial_index - 1, 0.0) + spend.cost_usd
    out = []
    for t in doc["trials"]:
        run = rows.get(t["run_index"])
        report = (submission_service._verifier(run) if run else None) or {}
        notes = []
        if report.get("refusal"):
            notes.append("the model refused the task, so this fail may not mean the task is hard")
        if run is not None and run.reward is not None and run.reward != 1:
            # the agent itself runs in the container, so a small task memory limit can kill it and look like a fail
            notes += [f for f in report.get("flags") or [] if "memory" in f.lower()]
        if run is not None and run.reward == 1 and (report.get("cheat_patterns") or {}).get("suspicious"):
            notes.append("commands that can fake a pass were seen: read the log before trusting it")
        out.append({
            **t, "slot": mini.slot_of(t), "extra": mini.is_extra(t), "label": mini.HARNESSES.get(t["agent"], t["agent"]), "result": submission_service.mini_result(run), "notes": notes, "cost_usd": costs.get(t["run_index"]),
            "started_at": run.started_at.isoformat() if run and run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run and run.finished_at else None,
        })
    return out


def _stop(doc: dict, gate: str, reason: str) -> None:
    doc["state"], doc["stop"] = "stopped", {"gate": gate, "reason": reason}


async def _wait(db: Session, sid: str, gate: str) -> tuple[str, str | None]:
    while True:
        busy = task_queue.is_running(f"{sid}:{_QUEUE.get(gate, gate)}")
        state, reason = pipeline_api.card_verdict(db, sid, gate)
        if not busy and state != pipeline.RUNNING:
            return state, reason
        await asyncio.sleep(_POLL_SEC)


def _sufficiency_rows(db: Session, sid: str) -> tuple[Run | None, Run | None]:
    db.expire_all()
    rows = {r.kind: r for r in db.query(Run).filter(
        Run.submission_id == sid, Run.kind.in_(("sufficiency", second_opinion.SUFFICIENCY)))}
    return rows.get("sufficiency"), rows.get(second_opinion.SUFFICIENCY)


async def _sufficiency(db: Session, sid: str, doc: dict) -> tuple[bool, str | None]:
    """The judge picked on the page, then, when it fails the check, the second model, which decides. A result made
    with the same picks is reused; after a second opinion that never answered only that one is asked again."""
    judge, second = doc["options"]["judge"], doc["options"]["second"]
    judged = doc.get("judged")
    state, reason = await _wait(db, sid, "sufficiency")
    ok = state in (pipeline.PASSED, pipeline.AMBER)
    first_row, second_row = _sufficiency_rows(db, sid)
    decided_by_second = first_row is not None and first_row.status == "failed"
    if ok and (judged is None or (judged["first"] == judge and (not decided_by_second or second in (None, judged["second"])))):
        return True, None
    only_second = (
        second is not None and decided_by_second and first_row.reward == 0 and judged is not None
        and judged["first"] == judge and (second_row is None or second_row.reward is None or judged["second"] != second)
    )
    if not only_second:
        doc["judged"] = {"first": judge, "second": None}
        _save(db, sid, doc)
        try:
            await pipeline_api.start_stage(
                db, sid, "sufficiency",
                {"models": {"sufficiency": judge["model"]}, "efforts": {"sufficiency": judge["effort"]}},
            )
        except HTTPException as error:
            return False, f"could not start: {error.detail}"
        state, reason = await _wait(db, sid, "sufficiency")
        if state in (pipeline.PASSED, pipeline.AMBER):
            return True, None
    if second is None:
        return False, _why(db, sid, "sufficiency", reason)
    doc["judged"]["second"] = second
    _save(db, sid, doc)
    await task_runner.run_sufficiency_second_opinion(sid, second["model"], second["effort"])
    state, reason = await _wait(db, sid, "sufficiency")
    return state in (pipeline.PASSED, pipeline.AMBER), _why(db, sid, "sufficiency", reason)


async def _gate(db: Session, sid: str, gate: str, doc: dict) -> tuple[bool, str | None]:
    """Reuse a passed gate, otherwise run it. (passed, why not)"""
    if gate == "sufficiency":
        return await _sufficiency(db, sid, doc)
    state, reason = await _wait(db, sid, gate)
    if state in (pipeline.PASSED, pipeline.AMBER):
        return True, None
    if gate == "oracle":
        rows = db.query(Run).filter_by(submission_id=sid, kind="oracle").all()
        if any(r.reward is not None and r.reward != 1 for r in rows):
            return False, "the reference solution did not score 1 in every run: fix the task and upload it again"
        for r in rows:  # runs that never gave a score (Docker, a crash) are repeated
            if r.reward is None:
                db.delete(r)
        db.commit()
    try:
        await pipeline_api.start_stage(db, sid, gate, {})
    except HTTPException as error:
        return False, f"could not start: {error.detail}"
    state, reason = await _wait(db, sid, gate)
    return state in (pipeline.PASSED, pipeline.AMBER), _why(db, sid, gate, reason)


def _why(db: Session, sid: str, gate: str, reason: str | None) -> str:
    """The reason a person can act on, in place of the pipeline's "the card shows failed"."""
    if gate == "sufficiency":
        first, second = _sufficiency_rows(db, sid)
        answer = second_opinion.read_doc(second.logs) if second else None
        if answer and answer.get("error"):
            return f"the second opinion ({answer.get('model')}) could not answer, see the log. Run again asks only that model again."
        gaps = (answer or {}).get("gaps") or second_opinion.parse_sufficiency_gaps(first.logs if first else None)
        if gaps:
            who = f"{answer['model']} failed it too. " if answer else ""
            more = f" ({len(gaps) - 1} more in the log)" if len(gaps) > 1 else ""
            return f"{who}{gaps[0]}{more}"
    return reason if reason and not reason.startswith("the card shows") else "open its log for the reason"


async def _run_agents(db: Session, sid: str, doc: dict, picks: list[dict]) -> None:
    """One trial per pick ({slot, extra, agent, model, effort}), side by side as far as the container limit allows."""
    new = []
    for pick in picks:
        task_runner.add_pending_agent_rows(db, sid, 1)
        index = max(r.run_index for r in db.query(Run).filter_by(submission_id=sid, kind="agent"))
        new.append({**pick, "run_index": index})
    doc["trials"] += new
    _save(db, sid, doc)
    await asyncio.gather(*(
        task_runner.run_agent_trials(
            sid, 1, append=True, reasoning_effort=t["effort"], agent=t["agent"], model=t["model"],
            max_cost_usd=doc["cost_cap"] or 0, run_index=t["run_index"],
        ) for t in new
    ))
    db.expire_all()


async def run_mini(sid: str) -> None:
    db = SessionLocal()
    doc = None
    try:
        doc = mini.read_state(_row(db, sid).logs)
        doc["options"] = doc.get("options") or default_options()
        for gate, label in mini.GATES:
            ok, reason = await _gate(db, sid, gate, doc)
            if not ok:
                _stop(doc, gate, f"{label} did not pass: {reason}")
                _save(db, sid, doc)
                return
        if blocked := _agents_blocked(db, sid):
            _stop(doc, "agents", blocked)
            _save(db, sid, doc)
            return

        trials = mini.reusable(_trials(db, sid, doc), doc["options"]["agents"])
        kept = {t["run_index"] for t in trials}
        doc["trials"] = [t for t in doc["trials"] if t["run_index"] in kept]
        if missing := mini.missing_slots(trials):
            await _run_agents(db, sid, doc, [{"slot": s, "extra": False, **doc["options"]["agents"][s]} for s in missing])
        if mini.decide(_trials(db, sid, doc)):
            doc["state"], doc["stop"] = "done", None
        else:
            bad = [t["label"] for t in _trials(db, sid, doc) if t["result"] == mini.INVALID and not t["extra"]]
            _stop(doc, "agents", f"{' and '.join(bad)} gave no valid result (see the log). Run again repeats only that.")
        _save(db, sid, doc)
    except asyncio.CancelledError:
        raise  # the cancel endpoint writes the state
    except Exception as error:  # noqa: BLE001
        db.rollback()
        if doc is not None:
            _stop(doc, "run", f"{type(error).__name__}: {error}")
            _save(db, sid, doc)
    finally:
        db.close()


def _agents_blocked(db: Session, sid: str) -> str | None:
    try:
        stages_api._require_grader_isolation(sid, db)
        stages_api._raise_if_over_budget(db, budget.exceeded_message(db))
    except HTTPException as error:
        return str(error.detail)
    return None


async def run_added(sid: str, picks: list[dict]) -> None:
    """The trials a person added after the first two. One with no valid result just does not count."""
    db = SessionLocal()
    doc = None
    try:
        doc = mini.read_state(_row(db, sid).logs)
        await _run_agents(db, sid, doc, [{"slot": None, "extra": True, **p} for p in picks])
        doc["state"], doc["stop"] = "done", None
        _save(db, sid, doc)
    except Exception as error:  # noqa: BLE001 - a cancel is not an Exception; its endpoint writes the state
        db.rollback()
        if doc is not None:
            _stop(doc, "run", f"{type(error).__name__}: {error}")
            _save(db, sid, doc)
    finally:
        db.close()


def _submission(db: Session, sid: str) -> Submission:
    submission = db.get(Submission, sid)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    return submission


@router.get("/submissions/{submission_id}/mini")
def get_mini(submission_id: str, db: Session = Depends(get_db)) -> dict:
    submission = _submission(db, submission_id)
    row = _row(db, submission_id)
    doc = (mini.read_state(row.logs) if row else None) or {**mini.new_state(), "state": "not-run"}
    alive = task_queue.is_running(f"{submission_id}:mini")
    if doc["state"] == "running" and not alive:
        _stop(doc, "run", "interrupted by a backend restart. Run again carries on from here.")
    schema = submission_service.to_schema(submission)
    gates = []
    for gate, label in mini.GATES:
        state, reason = pipeline_api.card_verdict(db, submission_id, gate, schema)
        if state == pipeline.FAILED:
            reason = _why(db, submission_id, gate, reason)
        note = None
        if gate == "sufficiency":
            second = schema.sufficiency.second_opinion
            if second and second.get("status") in ("pending", "running"):
                state, reason, note = "running", None, "asking the second model"
            elif schema.sufficiency.decided_by and state in (pipeline.PASSED, pipeline.AMBER):
                note = f"the first judge failed it, {schema.sufficiency.decided_by} cleared it"
        gates.append({"key": gate, "label": label, "state": state, "reason": reason, "note": note})
    trials = _trials(db, submission_id, doc)
    red = any(g["state"] not in (pipeline.PASSED, pipeline.AMBER) for g in gates)
    return {
        "task_name": submission.task_name, "state": doc["state"], "stop": doc["stop"], "cost_cap": doc["cost_cap"],
        "gates": gates, "trials": trials,
        "decision": None if red or doc["state"] == "running" else mini.decide(trials),
        # `options` are the last run's picks (the defaults before the first run), so Run again repeats the same run.
        "options": doc.get("options") or default_options(), "defaults": default_options(),
        "choices": {
            "harnesses": [{"key": k, "label": label, "models": MODELS[k]} for k, label in mini.HARNESSES.items()],
            "judges": JUDGES, "efforts": list(task_runner.REASONING_EFFORTS),
        },
    }


def _check_cap(cap: float | None) -> None:
    if cap is not None and not 0 <= cap <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_per_trial_usd must be between 0 and 10000")


@router.post("/submissions/{submission_id}/mini/trials", status_code=202)
async def add_mini_trials(
    submission_id: str, picks: list[AgentPick], max_cost_per_trial_usd: float | None = None,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Adds one trial per pick to a run whose gates passed and whose first two trials have a result."""
    if not 1 <= len(picks) <= mini.MAX_ADDED:
        raise HTTPException(status_code=400, detail=f"add between 1 and {mini.MAX_ADDED} trials at a time")
    _check_cap(max_cost_per_trial_usd)
    if task_queue.is_running(f"{submission_id}:mini"):
        raise HTTPException(status_code=409, detail="already running")
    if not get_mini(submission_id, db)["decision"]:
        raise HTTPException(status_code=409, detail="the gates and the first two agent trials must finish first")
    chosen = [p.model_dump() for p in picks]
    if problem := _picks_error([], chosen):
        raise HTTPException(status_code=400, detail=problem)
    if blocked := _agents_blocked(db, submission_id):
        raise HTTPException(status_code=409, detail=blocked)
    doc = mini.read_state(_row(db, submission_id).logs)
    doc["state"], doc["stop"], doc["cost_cap"] = "running", None, max_cost_per_trial_usd or None
    _save(db, submission_id, doc)
    await task_queue.submit(f"{submission_id}:mini", run_added(submission_id, chosen))
    return {"status": "started"}


@router.post("/submissions/{submission_id}/mini/start", status_code=202)
async def start_mini(
    submission_id: str, options: Options | None = None, max_cost_per_trial_usd: float | None = None,
    fresh_trials: bool = False, db: Session = Depends(get_db),
) -> dict[str, str]:
    """Runs every gate that has not passed, then the agent runs. The JSON body holds the page's picks
    (none = the defaults). A finished valid agent run with the same picks is reused unless fresh_trials=true. max_cost_per_trial_usd stops one agent run at that cost (none = no cap)."""
    _submission(db, submission_id)
    if task_queue.is_running(f"{submission_id}:mini"):
        raise HTTPException(status_code=409, detail="already running")
    _check_cap(max_cost_per_trial_usd)
    picked = options.model_dump() if options else default_options()
    if problem := options_error(picked):
        raise HTTPException(status_code=400, detail=problem)
    row = _row(db, submission_id)
    old = mini.read_state(row.logs) if row else None
    doc = mini.new_state(max_cost_per_trial_usd, picked)
    if old:
        doc["judged"] = old.get("judged")
        if not fresh_trials:
            doc["trials"] = old["trials"]
    _save(db, submission_id, doc)
    await task_queue.submit(f"{submission_id}:mini", run_mini(submission_id))
    return {"status": "started"}


@router.post("/submissions/{submission_id}/mini/cancel")
async def cancel_mini(submission_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    """Stops the run and whatever gate or agent run it is in (Harbor removes its containers)."""
    _submission(db, submission_id)
    if not await task_queue.cancel(f"{submission_id}:mini"):
        raise HTTPException(status_code=409, detail="nothing is running")
    for gate, _ in mini.GATES:
        await task_queue.cancel(f"{submission_id}:{_QUEUE.get(gate, gate)}")
    db.expire_all()
    submission = _submission(db, submission_id)
    if submission.build_status in ("pending", "running"):
        submission.build_status, submission.build_logs = "failed", "stopped by hand"
    kinds = ("oracle", "nop", "sufficiency", second_opinion.SUFFICIENCY, "agent")
    for run in db.query(Run).filter(Run.submission_id == submission_id, Run.kind.in_(kinds),
                                    Run.status.in_(("pending", "running"))):
        run.status, run.reward, run.logs, run.finished_at = "failed", None, "stopped by hand", datetime.now(UTC)
    doc = mini.read_state(_row(db, submission_id).logs) or mini.new_state()
    _stop(doc, "run", "stopped by hand. Run again carries on from here.")
    _save(db, submission_id, doc)
    return {"status": "stopped"}

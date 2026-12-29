"""Runs the mini version (services/mini.py) on one submission through the same stage functions as the full page. The
state is one Run row (kind "mini"); every gate and trial result is read from its own rows, so a stage run from the
full console counts too."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.models import LlmSpend, Run, Submission
from app.routers import pipeline as pipeline_api
from app.routers import submissions as stages_api
from app.services import budget, mini, pipeline, second_opinion, submission_service, task_runner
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


def agent_setup(agent: str) -> tuple[str, str]:
    s = get_settings()
    return (s.mini_claude_model, s.mini_claude_effort) if agent == "claude-code" else (s.mini_codex_model, s.mini_codex_effort)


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
            **t, "result": submission_service.mini_result(run), "notes": notes, "cost_usd": costs.get(t["run_index"]),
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


async def _gate(db: Session, sid: str, gate: str) -> tuple[bool, str | None]:
    """Reuse a passed gate, otherwise run it. (passed, why not)"""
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
        run = db.query(Run).filter_by(submission_id=sid, kind="sufficiency").first()
        if gaps := second_opinion.parse_sufficiency_gaps(run.logs if run else None):
            more = f" ({len(gaps) - 1} more in the log)" if len(gaps) > 1 else ""
            return f"{gaps[0]}{more}\nIf you disagree, ask a second model under All checks, then run again."
    return reason if reason and not reason.startswith("the card shows") else "open its log for the reason"


async def _run_agents(db: Session, sid: str, doc: dict, agents: list[str], tiebreak: bool) -> None:
    """One trial of each agent, side by side as far as the container limit allows."""
    new = []
    for agent in agents:
        model, effort = agent_setup(agent)
        task_runner.add_pending_agent_rows(db, sid, 1)
        index = max(r.run_index for r in db.query(Run).filter_by(submission_id=sid, kind="agent"))
        new.append({"agent": agent, "model": model, "effort": effort, "run_index": index, "tiebreak": tiebreak})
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
        for gate, label in mini.GATES:
            ok, reason = await _gate(db, sid, gate)
            if not ok:
                _stop(doc, gate, f"{label} did not pass: {reason}")
                _save(db, sid, doc)
                return
        try:
            stages_api._require_grader_isolation(sid, db)
            stages_api._raise_if_over_budget(db, budget.exceeded_message(db))
        except HTTPException as error:
            _stop(doc, "agents", str(error.detail))
            _save(db, sid, doc)
            return

        def keep_valid() -> list[dict]:
            trials = _trials(db, sid, doc)
            good = {t["run_index"] for t in trials if t["result"] in (mini.PASS, mini.FAIL)}
            doc["trials"] = [t for t in doc["trials"] if t["run_index"] in good]
            return [t for t in trials if t["run_index"] in good]

        trials = keep_valid()  # a restarted run repeats only what gave no result
        if missing := mini.missing_agents(trials):
            await _run_agents(db, sid, doc, missing, tiebreak=False)
        decision, again = mini.decide(_trials(db, sid, doc))
        if again:
            await _run_agents(db, sid, doc, [again], tiebreak=True)
            decision, _ = mini.decide(_trials(db, sid, doc))
        if decision:
            doc["state"], doc["stop"] = "done", None
        else:
            bad = [mini.AGENT_LABELS[t["agent"]] for t in _trials(db, sid, doc) if t["result"] == mini.INVALID]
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
        gates.append({"key": gate, "label": label, "state": state, "reason": reason})
    trials = _trials(db, submission_id, doc)
    red = any(g["state"] not in (pipeline.PASSED, pipeline.AMBER) for g in gates)
    return {
        "task_name": submission.task_name, "state": doc["state"], "stop": doc["stop"], "cost_cap": doc["cost_cap"],
        "gates": gates, "trials": trials,
        "decision": None if red or doc["state"] == "running" else mini.decide(trials)[0],
        "agents": [{"agent": a, "label": label, "model": agent_setup(a)[0], "effort": agent_setup(a)[1],
                    "problem": task_runner._agent_config_error(a, agent_setup(a)[0])}
                   for a, label in mini.AGENT_LABELS.items()],
    }


@router.post("/submissions/{submission_id}/mini/start", status_code=202)
async def start_mini(
    submission_id: str, max_cost_per_trial_usd: float | None = None, fresh_trials: bool = False,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Runs every gate that has not passed, then the agent runs. A finished valid agent run is reused unless
    fresh_trials=true. max_cost_per_trial_usd stops one agent run at that cost (none = no cap)."""
    _submission(db, submission_id)
    if task_queue.is_running(f"{submission_id}:mini"):
        raise HTTPException(status_code=409, detail="already running")
    if max_cost_per_trial_usd is not None and not 0 <= max_cost_per_trial_usd <= 10_000:
        raise HTTPException(status_code=400, detail="max_cost_per_trial_usd must be between 0 and 10000")
    for agent in mini.AGENT_LABELS:  # before anything is spent
        if problem := task_runner._agent_config_error(agent, agent_setup(agent)[0]):
            raise HTTPException(status_code=400, detail=problem)
    row = _row(db, submission_id)
    old = mini.read_state(row.logs) if row else None
    doc = mini.new_state(max_cost_per_trial_usd)
    if old and not fresh_trials:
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
    kinds = ("oracle", "nop", "sufficiency", "agent")
    for run in db.query(Run).filter(Run.submission_id == submission_id, Run.kind.in_(kinds),
                                    Run.status.in_(("pending", "running"))):
        run.status, run.reward, run.logs, run.finished_at = "failed", None, "stopped by hand", datetime.now(UTC)
    doc = mini.read_state(_row(db, submission_id).logs) or mini.new_state()
    _stop(doc, "run", "stopped by hand. Run again carries on from here.")
    _save(db, submission_id, doc)
    return {"status": "stopped"}

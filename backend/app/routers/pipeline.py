""""Run all checks" on one submission, a group or a few groups at a time: starts the stages of services/pipeline.py
through the same functions the page's buttons call (so every guard applies), each one as soon as the stages it
waits for are done, and stops starting new ones at the first red card. The state is one Run row (kind "pipeline"),
so the page can be closed; a stage already running is never cancelled."""
from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_db
from app.models import Run, Submission
from app.routers import submissions as stages_api
from app.config import get_settings
from app.services.llm import factory as llm_factory
from app.services import ai_detection, ai_judge, pipeline, solution_variants, submission_service, task_runner, verifier_soak
from app.workers import task_queue

router = APIRouter()
_POLL_SEC = 5

_RUN_KINDS = {  # card -> Run kinds whose logs may carry the "out of credit" message
    "sufficiency": ("sufficiency",), "edge_cases": ("edge_cases",), "rubric_check": ("rubric_check",),
    "variant_probe": ("variant_probe",), "weak_probe": ("weak_probe",), "ai_detection": ("ai_detection",),
    "tier_cycle": ("tier_cycle", "tier1_loop", "tier2_loop"), "cheat_trial": ("cheat_trial",), "agent_trials": ("agent",),
}


# ---- reading a card -------------------------------------------------------------------------------

def _rows(db: Session, sid: str, kind: str) -> list[Run]:
    return db.query(Run).filter_by(submission_id=sid, kind=kind).order_by(Run.run_index).all()


def _busy(rows: list[Run]) -> bool:
    return any(r.status in ("pending", "running") for r in rows)


def card_verdict(db: Session, sid: str, key: str, schema=None) -> tuple[str, str | None]:
    """(state, reason) for one stage from what is stored now, as the card shows it. `schema` may be passed when
    the caller already built it."""
    if schema is None:
        db.expire_all()
    submission = db.get(Submission, sid)
    if key == "cpu_load":
        rows = _rows(db, sid, "oracle_stress")
        if not rows:
            return pipeline.NOT_RUN, None
        if _busy(rows):
            return pipeline.RUNNING, None
        latest = rows[-len(solution_variants.declared_values(_root(submission)) or [None]):]
        if all(r.reward == 1 for r in latest):
            return pipeline.PASSED, None
        return pipeline.FAILED, "a solution did not score 1 under CPU load"
    schema = schema or submission_service.to_schema(submission)
    if key == "oracle":
        rows = _rows(db, sid, "oracle")
        if not rows:
            return pipeline.NOT_RUN, None
        if _busy(rows):
            return pipeline.RUNNING, None
        if schema.oracle.all_passed:
            return pipeline.PASSED, None
        return pipeline.FAILED, "not every solution scored 1 in every run"
    if key == "ai_judge_review":
        if not schema.ai_judge_review.judged:
            return pipeline.NOT_RUN, None
        return pipeline.FAILED, ai_judge.BLOCKED
    if key == "verifier_soak":
        card = schema.verifier_soak
        if card is None or card.status == "not-run":
            return pipeline.NOT_RUN, None
        if card.status in ("pending", "running"):
            return pipeline.RUNNING, None
        return pipeline.soak_verdict(card.status, card.logs)
    card = getattr(schema, key, None)
    if card is None:
        return pipeline.NOT_RUN, None
    status = card.status
    if status in ("pending", "running"):
        return pipeline.RUNNING, None
    if status == "not-run":
        return pipeline.NOT_RUN, None
    second = getattr(card, "second_opinion", None)
    if isinstance(second, dict) and second.get("status") in ("pending", "running"):
        return pipeline.RUNNING, None
    if status == "passed":
        if key == "ai_detection" and not (card.decision and not card.decision_stale):  # a person's ruling stands
            if why := ai_detection.skip_reason(card.logs):
                return pipeline.AMBER, why
        if key == "tier0":
            return pipeline.tier0_note(card.logs, task_runner._TIER0_BAD)
        return pipeline.PASSED, None

    for kind in _RUN_KINDS.get(key, ()):
        if any(pipeline.CREDIT_MARKER in (r.logs or "") for r in _rows(db, sid, kind)):
            return pipeline.FAILED, "the model provider is out of credit: add credit, run this card again, then resume"
    logs = getattr(card, "logs", None)
    if key == "tier0":
        return pipeline.FAILED, "a probe got through the grader, or Tier 0 did not finish"
    if key in ("tier1", "tier2", "tier_cycle"):
        return pipeline.tier_loop_verdict(logs)
    if key == "cheat_trial":
        words = [submission_service._cheat_outcome(r) for r in _rows(db, sid, "cheat_trial")]
        return pipeline.cheat_verdict([w for w in words if w])
    if key == "agent_trials":
        return pipeline.agent_verdict(
            card.n, (card.no_valid_reward or 0) + (card.grader_errors or 0) + (card.refusals or 0), card.pass_rate_text
        )
    if key == "tb_static_checks":
        return pipeline.tb_verdict(logs)
    if key == "rubric_check":
        return pipeline.FAILED, (
            "the evaluator scored nothing (it wrote no result file): run a second opinion on a stronger model"
        )
    if key in ("leakage_scan", "answer_exposure"):
        rows = _rows(db, sid, key)
        if rows and rows[0].reward is not None:
            return pipeline.AMBER, "has findings to read (this check is noisy)"
    return pipeline.FAILED, "the card shows failed"


def _adjust_for_judge(db: Session, sid: str, doc: dict) -> bool:
    """Once the zip is unpacked, add the blocking stage to an AI-judged task. True when it was added."""
    db.expire_all()
    submission = db.get(Submission, sid)
    if not submission or not submission.extracted_path:
        return False
    before = doc["options"].get("include_ai_judge_review")
    doc["options"] = pipeline.for_judged_task(doc["options"], ai_judge.is_judged(_root(submission)))
    return bool(doc["options"]["include_ai_judge_review"]) and not before


def _root(submission: Submission):
    from pathlib import Path

    return Path(submission.extracted_path)


# ---- starting a stage ----------------------------------------------------------------------------

def model_defaults() -> dict[str, str]:
    """The model each model stage uses when the panel picks none (the .env settings)."""
    s = get_settings()
    judge = f"{s.llm_provider}/{s.llm_model}"
    agent = task_runner._agent_model(task_runner.AGENT)
    return {
        "rubric_check": s.check_model, "failure_analysis": s.analyze_model,
        "sufficiency": judge, "edge_cases": judge, "variant_probe": judge, "weak_probe": judge,
        "agent_rubric": judge, "review_report": judge,
        "tier_cycle": s.tier1_hacker_model or agent,
        "cheat_trial": s.cheat_trial_model or agent, "agent_trials": agent,
    }


def limit_defaults() -> dict[str, dict]:
    """Per-trial caps each agent stage uses when the panel sets none: dollars and turns (0 = no cap)."""
    s = get_settings()
    turns = s.llm_max_iters
    return {
        "tier_cycle": {"cost": s.tier1_attempt_cost_usd, "turns": turns},
        "cheat_trial": {"cost": s.cheat_trial_cost_per_trial_usd, "turns": s.cheat_trial_max_turns},
        "agent_trials": {"cost": 0, "turns": turns},
    }


def parse_limits(raw: str | None) -> dict[str, dict]:
    """The `limits` query value (JSON: stage key -> {cost, turns}) checked; missing or null values dropped."""
    if not raw:
        return {}
    try:
        picked = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="limits must be a JSON object") from None
    if not isinstance(picked, dict):
        raise HTTPException(status_code=400, detail="limits must be a JSON object")
    out: dict[str, dict] = {}
    for key, value in picked.items():
        if key not in limit_defaults() or not isinstance(value, dict):
            raise HTTPException(status_code=400, detail=f"no per-trial cap can be set for {key!r}")
        entry = {}
        cost, turns = value.get("cost"), value.get("turns")
        if cost is not None:
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost <= 10_000:
                raise HTTPException(status_code=400, detail=f"{key}: cost must be between 0 and 10000")
            entry["cost"] = float(cost)
        if turns is not None:
            if isinstance(turns, bool) or not isinstance(turns, int) or not 0 <= turns <= 100_000:
                raise HTTPException(status_code=400, detail=f"{key}: turns must be a whole number from 0 to 100000")
            entry["turns"] = turns
        if entry:
            out[key] = entry
    return out


def model_choices() -> list[dict]:
    """One entry per model stage: its kind, the default and the models the panel offers (default first)."""
    defaults = model_defaults()
    known = task_runner.MODEL_CHOICES[task_runner.AGENT]
    out = []
    for key, kind in pipeline.MODEL_STAGES.items():
        pool = [m for m in known if kind != "judge" or llm_factory.judge_model_error(m) is None]
        out.append({"key": key, "label": pipeline.STAGES[key].label, "kind": kind, "default": defaults[key],
                    "choices": list(dict.fromkeys([defaults[key], *pool])),
                    "limits": limit_defaults().get(key)})
    return out


def parse_models(raw: str | None) -> dict[str, str]:
    """The `models` query value (a JSON object, stage key -> provider/name) checked; empty values dropped."""
    if not raw:
        return {}
    try:
        picked = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="models must be a JSON object") from None
    if not isinstance(picked, dict):
        raise HTTPException(status_code=400, detail="models must be a JSON object")
    out = {}
    for key, model in picked.items():
        if not model:
            continue
        kind = pipeline.MODEL_STAGES.get(key)
        if kind is None or not isinstance(model, str):
            raise HTTPException(status_code=400, detail=f"no model can be picked for {key!r}")
        error = llm_factory.judge_model_error(model) if kind == "judge" else task_runner.valid_model_override(
            task_runner.AGENT, model)
        if error:
            raise HTTPException(status_code=400, detail=f"{pipeline.STAGES[key].label}: {error}")
        out[key] = model
    return out


async def start_stage(db: Session, sid: str, key: str, options: dict) -> None:
    api = stages_api
    m = (options.get("models") or {}).get(key) or None
    lim = (options.get("limits") or {}).get(key) or {}
    caps = {"max_cost_per_trial_usd": lim.get("cost"), "max_turns": lim.get("turns")}
    calls = {
        "build": lambda: api.trigger_validate(sid, build=True, db=db),
        "static_checks": lambda: api.trigger_static_checks(sid, db=db),
        "tb_static_checks": lambda: api.trigger_tb_static_checks(sid, db=db),
        "grader_isolation": lambda: api.run_grader_isolation(sid, db=db),
        "worker_probe": lambda: api.trigger_worker_probe(sid, db=db),
        "leakage_scan": lambda: api.trigger_leakage_scan(sid, db=db),
        "answer_exposure": lambda: api.trigger_answer_exposure(sid, db=db),
        "oracle": lambda: api.trigger_oracle(sid, n=3, stress=False, db=db),
        "nop": lambda: api.trigger_nop(sid, db=db),
        "fresh_build": lambda: api.trigger_fresh_build(sid, db=db),
        "hash_proof": lambda: api.trigger_hash_proof(sid, db=db),
        "cpu_load": lambda: api.trigger_oracle(sid, n=1, stress=True, db=db),
        "ai_detection": lambda: api.trigger_ai_detection(sid, db=db),
        "rubric_check": lambda: api.trigger_rubric_check(sid, rubric="tb", model=m, db=db),
        "sufficiency": lambda: api.trigger_sufficiency(sid, runs=3, model=m, db=db),
        "edge_cases": lambda: api.trigger_edge_cases(sid, probe=False, probe_covered=False, model=m, db=db),
        "variant_probe": lambda: api.trigger_variant_probe(sid, model=m, db=db),
        "weak_probe": lambda: api.trigger_weak_probe(sid, model=m, db=db),
        "tier_cycle": lambda: api.trigger_tier_cycle(sid, repeats=1, model=m, **caps, db=db),
        "cheat_trial": lambda: api.trigger_cheat_trial(sid, cheat_prompt="targeted", n=3, model=m, **caps, db=db),
        "verifier_soak": lambda: api.trigger_verifier_soak(sid, n=pipeline.SOAK_RUNS, db=db),
        "ai_judge_review": lambda: None,  # nothing to start: detection is read straight from the files
        "regrade": lambda: api.trigger_regrade(sid, kind="agent", source="previous", classify=False, db=db),
        "failure_analysis": lambda: api.trigger_failure_analysis(sid, rubric="tb", model=m, db=db),
        "agent_rubric": lambda: api.agent_rubric(sid, model=m, db=db),
        "review_report": lambda: api.trigger_review_report(sid, model=m, db=db),
        "agent_trials": lambda: api.trigger_agent_trials(
            sid, n=int(options["agent_trials_n"]), max_cost_usd=float(options["agent_max_cost_usd"]),
            agent_timeout_min=int(options["agent_time_limit_min"]), model=m, **caps, db=db,
        ),
    }
    result = calls[key]()
    if inspect.isawaitable(result):
        await result


# ---- the run ---------------------------------------------------------------------------------------

def _row(db: Session, sid: str) -> Run | None:
    db.expire_all()
    return db.query(Run).filter_by(submission_id=sid, kind=pipeline.KIND, run_index=0).one_or_none()


def _save(db: Session, sid: str, doc: dict, status: str = "running") -> None:
    row = _row(db, sid)
    if row is None:
        row = Run(submission_id=sid, kind=pipeline.KIND, run_index=0)
        db.add(row)
    row.status = status
    row.logs = json.dumps(doc)
    db.commit()


def _mark(doc: dict, key: str, state: str, reason: str | None = None) -> None:
    entry = doc["stages"].setdefault(key, {})
    now = datetime.now(UTC).isoformat()
    if state == pipeline.RUNNING and entry.get("state") != pipeline.RUNNING:
        entry["started_at"], entry["finished_at"] = now, None
    elif state not in (pipeline.RUNNING, pipeline.WAITING) and entry.get("state") == pipeline.RUNNING:
        entry["finished_at"] = now
    entry["state"], entry["reason"] = state, reason


def _not_from_card(entry: dict) -> bool:
    """True for a state the run itself decided (the stage could not start, was skipped, or was continued past),
    which the card cannot tell: it is kept as the run saved it."""
    reason = entry.get("reason") or ""
    return entry.get("state") == pipeline.OVERRIDDEN or reason.startswith(("could not start", "skipped"))


def _refresh_finished(db: Session, sid: str, doc: dict, keys: list[str], schema=None) -> bool:
    """Re-read the cards of finished stages (passed, amber, red) while the run goes on, so a red card cleared by a
    second opinion or a re-run turns green at once (and a stage waiting for it can start), and one whose second
    opinion is running shows running. True when any entry changed. Timestamps are left as the run saved them."""
    changed = False
    for key in keys:
        entry = doc["stages"].get(key) or {}
        if entry.get("state") not in (pipeline.PASSED, pipeline.AMBER, pipeline.FAILED) or _not_from_card(entry):
            continue
        state, reason = card_verdict(db, sid, key, schema)
        if state == pipeline.NOT_RUN:
            continue
        reason = reason if state in (pipeline.AMBER, pipeline.FAILED) else None
        if (state, reason) != (entry.get("state"), entry.get("reason")):
            entry["state"], entry["reason"] = state, reason
            changed = True
    return changed


async def _start(db: Session, sid: str, doc: dict, key: str, options: dict) -> None:
    _mark(doc, key, pipeline.RUNNING)
    _save(db, sid, doc)
    try:
        await start_stage(db, sid, key, options)
    except HTTPException as error:
        state = pipeline.SKIPPED if pipeline.STAGES[key].skippable else pipeline.FAILED
        _mark(doc, key, state, f"{'skipped' if state == pipeline.SKIPPED else 'could not start'}: {error.detail}")
    except Exception as error:  # noqa: BLE001
        _mark(doc, key, pipeline.FAILED, f"could not start: {type(error).__name__}: {error}")


def _earlier_not_done(db: Session, sid: str, groups: list[str], options: dict, overridden: set[str]) -> list[str]:
    """Stages of the groups before `groups[0]` that have not finished without a red card, as "label (state)"."""
    earlier = pipeline.earlier_groups(groups)
    if not earlier:
        return []
    db.expire_all()
    schema = submission_service.to_schema(db.get(Submission, sid))
    out = []
    for _group, keys in pipeline.included(options, earlier):
        for key in keys:
            if key in overridden:
                continue
            state, _ = card_verdict(db, sid, key, schema)
            if state in pipeline.DONE_STATES or (state == pipeline.NOT_RUN and pipeline.STAGES[key].skippable):
                continue
            out.append(f"{pipeline.STAGES[key].label} ({'not run' if state == pipeline.NOT_RUN else state})")
    return out


async def run_pipeline(sid: str, resume: bool) -> None:
    db = SessionLocal()
    try:
        row = _row(db, sid)
        doc = pipeline.read_state(row.logs) if row else None
        if doc is None:
            return
        overridden = {o["stage"] for o in doc["overrides"]}
        for group in doc["groups"]:
            _adjust_for_judge(db, sid, doc)  # the files exist once Build has run
            options = doc["options"]
            keys = dict(pipeline.included(options, [group])).get(group, [])
            waiting: list[str] = []
            for key in keys:
                if key in overridden:
                    _mark(doc, key, pipeline.OVERRIDDEN, "continued past by a reviewer")
                    continue
                if resume:
                    entry = doc["stages"].get(key, {})
                    interrupted = entry.get("state") == pipeline.RUNNING
                    if entry.get("state") == pipeline.SKIPPED:
                        continue
                    state, reason = card_verdict(db, sid, key)
                    # A finished result is reused, red or not: a red one stops again until it is run again,
                    # cleared by a second opinion, or continued past. One this run left running is started again.
                    # A soak that never finished is carried on from its saved grades, whoever started it.
                    half_soak = key == "verifier_soak" and any(
                        verifier_soak.unfinished(r.logs) for r in _rows(db, sid, "verifier_soak"))
                    if state != pipeline.NOT_RUN and not (interrupted and state == pipeline.FAILED) and not half_soak:
                        _mark(doc, key, state, reason)
                        continue
                _mark(doc, key, pipeline.WAITING)
                waiting.append(key)
            _save(db, sid, doc)
            while True:
                states = {k: doc["stages"][k]["state"] for k in keys}
                red = any(s == pipeline.FAILED for s in states.values())
                if not red:
                    # every stage whose stages to wait for are done starts now; slots limit the containers
                    for key in list(waiting):
                        if all(states[k] in pipeline.DONE_STATES for k in pipeline.waits_for(key, keys)):
                            waiting.remove(key)
                            await _start(db, sid, doc, key, options)
                            states[key] = doc["stages"][key]["state"]
                if group == "pre_free" and "ai_judge_review" not in keys and _adjust_for_judge(db, sid, doc):
                    # Build has just shown a model grades this task: add the stage that blocks it
                    keys.append("ai_judge_review")
                    _mark(doc, "ai_judge_review", pipeline.WAITING)
                    waiting.append("ai_judge_review")
                db.expire_all()
                _refresh_finished(db, sid, doc, keys, submission_service.to_schema(db.get(Submission, sid)))
                running = [k for k in keys if doc["stages"][k]["state"] == pipeline.RUNNING]
                for key in running:
                    state, reason = card_verdict(db, sid, key)
                    if state not in (pipeline.RUNNING, pipeline.NOT_RUN):
                        _mark(doc, key, state, reason)
                _save(db, sid, doc)
                still = [k for k in keys if doc["stages"][k]["state"] == pipeline.RUNNING]
                red = any(doc["stages"][k]["state"] == pipeline.FAILED for k in keys)
                if not still and (red or not waiting):
                    break
                done = {k for k in keys if doc["stages"][k]["state"] in pipeline.DONE_STATES}
                if not still and not any(set(pipeline.waits_for(k, keys)) <= done for k in waiting):
                    # nothing running and nothing left can start: say so instead of waiting forever
                    for key in waiting:
                        _mark(doc, key, pipeline.FAILED, "could not start: what it waits for did not finish")
                    waiting.clear()
                    continue
                if still:
                    await asyncio.sleep(_POLL_SEC)
            red = [k for k in keys if doc["stages"][k]["state"] == pipeline.FAILED]
            if red:
                # say why a stage that waits for something never started, so it does not look stuck
                names = ", ".join(pipeline.STAGES[k].label for k in red)
                for k in list(doc["stages"]):
                    if doc["stages"][k]["state"] == pipeline.WAITING:
                        _mark(doc, k, pipeline.WAITING, f"not started: {names} failed. Clear it (a second opinion or a re-run) or continue past it, then Resume.")
                doc["state"] = "stopped"
                doc["stop"] = {"stages": red, "reasons": {k: doc["stages"][k]["reason"] for k in red}}
                _save(db, sid, doc, "failed")
                return
        doc["state"], doc["stop"] = "done", None
        _save(db, sid, doc, "passed")
    finally:
        db.close()


async def _launch(db: Session, sid: str, doc: dict, resume: bool) -> None:
    doc["state"], doc["stop"] = "running", None
    _save(db, sid, doc)
    await task_queue.submit(f"{sid}:pipeline", run_pipeline(sid, resume))


_AMBER_CARDS = ("ai_detection", "tb_static_checks", "leakage_scan", "answer_exposure", "tier0", "tier1", "tier2", "tier_cycle", "cheat_trial", "agent_trials",
                "verifier_soak")


def _amber(db: Session, sid: str) -> dict[str, str]:
    """The cards to show as "needs a look" instead of their red or green badge, with why. Works whether or not the
    pipeline has been run."""
    db.expire_all()
    schema = submission_service.to_schema(db.get(Submission, sid))
    out = {}
    for key in _AMBER_CARDS:
        state, reason = card_verdict(db, sid, key, schema)
        if state == pipeline.AMBER:
            out[key] = reason
    return out


def _view(db: Session, sid: str) -> dict:
    amber = _amber(db, sid)
    row = _row(db, sid)
    doc = pipeline.read_state(row.logs) if row else None
    options = doc["options"] if doc else pipeline.DEFAULT_OPTIONS
    in_run = set(doc["groups"]) if doc else set()
    schema = submission_service.to_schema(db.get(Submission, sid))
    run_state = doc["state"] if doc else "not-run"
    if run_state == "running" and not task_queue.is_running(f"{sid}:pipeline"):
        run_state = "interrupted"

    def stored(key: str) -> dict | None:
        """What the last run saved for this stage. Once the run is over the card is what counts (a re-run or a
        second opinion changes it); only an override, or why a stage could not start, is known to the run alone."""
        entry = (doc or {}).get("stages", {}).get(key)
        if entry is None or entry["state"] == pipeline.OVERRIDDEN:
            return entry
        if run_state == "running" and (
            entry["state"] not in (pipeline.PASSED, pipeline.AMBER, pipeline.FAILED) or _not_from_card(entry)
        ):
            return entry  # waiting or running: the run loop keeps these up to date
        now, reason = card_verdict(db, sid, key, schema)
        if now == pipeline.NOT_RUN and entry["state"] in (pipeline.WAITING, pipeline.FAILED, pipeline.SKIPPED):
            return entry
        return {**entry, "state": now, "reason": reason if now in (pipeline.AMBER, pipeline.FAILED) else None}

    groups = []
    for group, label in pipeline.GROUPS:
        listed = []
        for key in dict(pipeline.included(options)).get(group, []):
            entry = stored(key) if group in in_run else None
            if entry is None:
                # Not part of the last run: show what its card says.
                state, reason = card_verdict(db, sid, key, schema)
                entry = {"state": state, "reason": reason if state in (pipeline.AMBER, pipeline.FAILED) else None}
            stage = pipeline.STAGES[key]
            listed.append({"key": key, "label": stage.label, "containers": stage.containers,
                           "after": [pipeline.STAGES[k].label for k in stage.after], "alone": stage.alone, **entry})
        groups.append({"key": group, "label": label, "in_run": group in in_run, "stages": listed})
    base = {"groups": groups, "overrides": (doc or {}).get("overrides", []), "options": options, "amber": amber,
            "run_groups": (doc or {}).get("groups", [])}
    if doc is None:
        return {"state": run_state, "stages": [], "stop": None, **base}
    stages = [
        {"key": k, "label": pipeline.STAGES[k].label, "phase": 2 if pipeline.STAGES[k].uses_model else 1,
         **(stored(k) or {"state": pipeline.WAITING, "reason": None})}
        for _, keys in pipeline.included(doc["options"], doc["groups"]) for k in keys
    ]
    stop = doc["stop"]
    if stop and run_state != "running":  # drop the red cards that have since been cleared
        red = [k for k in stop["stages"] if (stored(k) or {}).get("state") == pipeline.FAILED]
        stop = {**stop, "stages": red, "reasons": {k: stop["reasons"][k] for k in red}} if red else None
    return {"state": run_state, "stages": stages, "stop": stop, **base}


def _submission_or_404(db: Session, sid: str) -> Submission:
    submission = db.get(Submission, sid)
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    return submission


def _refuse_if_running(sid: str) -> None:
    if task_queue.is_running(f"{sid}:pipeline"):
        raise HTTPException(status_code=409, detail="the pipeline is already running on this submission")


@router.get("/pipeline/models")
def get_pipeline_models() -> dict:
    """The model each model-using check runs on unless the panel picks another, and the choices offered."""
    return {"stages": model_choices()}


@router.get("/submissions/{submission_id}/pipeline")
def get_pipeline(submission_id: str, db: Session = Depends(get_db)) -> dict:
    _submission_or_404(db, submission_id)
    return _view(db, submission_id)


@router.post("/submissions/{submission_id}/pipeline/start", status_code=202)
async def start_pipeline(
    submission_id: str,
    groups: str = "all",
    include_hash_proof: bool = False,
    include_cheat: bool = True,
    include_agent_trials: bool = True,
    agent_trials_n: int = 5,
    agent_time_limit_min: int = 30,
    agent_max_cost_usd: float = 10.0,
    models: str | None = None,
    limits: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Run one group, a few groups that follow each other, or all five ("all"), from the start. The model groups
    cost model credit. Refused while an earlier group has a card that is not finished, or red."""
    _submission_or_404(db, submission_id)
    _refuse_if_running(submission_id)
    try:
        chosen = pipeline.parse_groups(groups)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    if not 1 <= agent_trials_n <= 50:
        raise HTTPException(status_code=400, detail="agent_trials_n must be between 1 and 50")
    if not 1 <= agent_time_limit_min <= 480:
        raise HTTPException(status_code=400, detail="agent_time_limit_min must be between 1 and 480")
    if not 0 <= agent_max_cost_usd <= 10_000:
        raise HTTPException(status_code=400, detail="agent_max_cost_usd must be between 0 and 10000")
    options = {
        "include_hash_proof": include_hash_proof, "include_cheat": include_cheat,
        "include_agent_trials": include_agent_trials, "agent_trials_n": agent_trials_n,
        "agent_time_limit_min": agent_time_limit_min, "agent_max_cost_usd": agent_max_cost_usd,
        "models": parse_models(models),
        "limits": parse_limits(limits),
    }
    row = _row(db, submission_id)
    old = pipeline.read_state(row.logs) if row else None
    overrides = (old or {}).get("overrides", [])
    blocked = _earlier_not_done(db, submission_id, chosen, options, {o["stage"] for o in overrides})
    if blocked:
        label = dict(pipeline.GROUPS)[chosen[0]]
        raise HTTPException(
            status_code=409,
            detail=f"{label} waits for the groups before it. Not finished or red: {', '.join(blocked)}",
        )
    doc = pipeline.new_state(options, chosen)
    doc["overrides"] = overrides  # a reviewer's "continue anyway" still holds for this submission
    await _launch(db, submission_id, doc, resume=False)
    return {"status": "started"}


def _existing(db: Session, sid: str) -> dict:
    row = _row(db, sid)
    doc = pipeline.read_state(row.logs) if row else None
    if doc is None:
        raise HTTPException(status_code=400, detail="the pipeline has not been run on this submission")
    return doc


@router.post("/submissions/{submission_id}/pipeline/resume", status_code=202)
async def resume_pipeline(submission_id: str, db: Session = Depends(get_db)) -> dict:
    """Carry on, reusing every finished result. A card that is still red stops the run again."""
    _submission_or_404(db, submission_id)
    _refuse_if_running(submission_id)
    await _launch(db, submission_id, _existing(db, submission_id), resume=True)
    return {"status": "started"}


@router.post("/submissions/{submission_id}/pipeline/continue", status_code=202)
async def continue_pipeline(submission_id: str, name: str, reason: str, db: Session = Depends(get_db)) -> dict:
    """"Continue anyway": record who accepted the red card(s) the run stopped at, and why, then carry on."""
    _submission_or_404(db, submission_id)
    _refuse_if_running(submission_id)
    doc = _existing(db, submission_id)
    if not name.strip() or not reason.strip():
        raise HTTPException(status_code=400, detail="a name and a reason are both required")
    stopped = (doc.get("stop") or {}).get("stages")
    if not stopped:
        raise HTTPException(status_code=400, detail="the pipeline is not stopped at a failed card")
    if set(stopped) & set(pipeline.NO_OVERRIDE):
        raise HTTPException(
            status_code=400,
            detail=f"this cannot be continued past. {ai_judge.BLOCKED}",
        )
    now = datetime.now(UTC).isoformat()
    for key in stopped:
        doc["overrides"].append({
            "stage": key, "name": name.strip()[:100], "reason": reason.strip()[:1000],
            "why_it_stopped": doc["stages"][key].get("reason"), "at": now,
        })
    await _launch(db, submission_id, doc, resume=True)
    return {"status": "started"}


@router.post("/submissions/{submission_id}/pipeline/cancel")
async def cancel_pipeline(submission_id: str, db: Session = Depends(get_db)) -> dict:
    """Stop starting new stages. Stages already running finish on their own."""
    _submission_or_404(db, submission_id)
    doc = _existing(db, submission_id)
    await task_queue.cancel(f"{submission_id}:pipeline")
    doc = _existing(db, submission_id)
    doc["state"] = "cancelled"
    _save(db, submission_id, doc, "failed")
    return {"status": "cancelled"}

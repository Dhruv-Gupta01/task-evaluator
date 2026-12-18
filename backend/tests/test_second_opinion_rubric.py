"""Second opinion on Rubric Check (services/second_opinion.py, decided with the user 2026-12-18).

`harbor check` is run again, whole, on a stronger Anthropic model (Sonnet 5.5 by default) with the first run's rubric.
It is offered when the first run scored nothing (a cheap evaluator often ends without writing its result file) or
failed a blocking criterion. Once it has scored criteria, the second model's scores decide what the card shows; the
first run stays on record, and blocking criteria are marked as failed by both models or by one only.
"""
import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Run, Submission
from app.routers import submissions as router
from app.services import harbor_runner, second_opinion, submission_service, task_runner


def scored(blocking=(), passed=("verifiable",), rubric="tb", model="anthropic/claude-haiku-5-5"):
    checks = {n: {"outcome": "pass", "explanation": "ok"} for n in passed}
    checks.update({n: {"outcome": "fail", "explanation": "no"} for n in blocking})
    return {
        "agent": "terminus-2", "model": model, "cost_usd": 0.01, "error": None, "rubric": rubric,
        "results": [{"checks": checks}],
        "summary": {"blocking_fails": list(blocking), "warnings": [], "passed": len(passed), "not_applicable": 0},
    }


NOTHING = {"agent": "terminus-2", "model": "anthropic/claude-haiku-5-5", "cost_usd": None, "rubric": "tb",
           "error": "harbor check exited with code 1 and wrote no check_report.json", "results": [],
           "summary": {"blocking_fails": [], "warnings": [], "passed": 0, "not_applicable": 0}}


# ---- the pure rules -------------------------------------------------------------------------

def test_a_second_opinion_is_offered_when_nothing_was_scored_or_a_blocking_criterion_failed():
    assert second_opinion.rubric_needs_opinion("failed", NOTHING)
    assert second_opinion.rubric_needs_opinion("passed", scored(blocking=["ctrf_reporting"]))
    assert not second_opinion.rubric_needs_opinion("passed", scored())
    assert not second_opinion.rubric_needs_opinion("running", NOTHING)
    assert not second_opinion.rubric_needs_opinion("pending", None)


def test_blocking_criteria_are_matched_by_name():
    out = second_opinion.rubric_agreement(scored(blocking=["a", "b"]), scored(blocking=["b", "c"]))
    assert out == {"both": ["b"], "first_only": ["a"], "second_only": ["c"], "first_scored": True}
    out = second_opinion.rubric_agreement(NOTHING, scored(blocking=["c"]))
    assert out == {"both": [], "first_only": [], "second_only": ["c"], "first_scored": False}


# ---- the card and the runner ----------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(task_runner, "SessionLocal", factory)
    monkeypatch.setattr(task_runner.settings, "storage_dir", tmp_path / "storage")
    root = tmp_path / "task"
    root.mkdir()
    (root / "instruction.md").write_text("Fix it.")
    with factory() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x",
                          extracted_path=str(root), image_tag="taskeval/s1"))
        db.commit()
    return SimpleNamespace(factory=factory, root=root)


def put(world, kind, status, doc):
    with world.factory() as db:
        row = db.query(Run).filter_by(submission_id="s1", kind=kind, run_index=0).one_or_none()
        if row is None:
            row = Run(submission_id="s1", kind=kind, run_index=0)
            db.add(row)
        row.status, row.logs = status, json.dumps(doc) if doc is not None else None
        db.commit()


def card(world):
    with world.factory() as db:
        return submission_service.to_schema(db.get(Submission, "s1")).rubric_check


def fake_check(monkeypatch, report, seen=None):
    async def run_check(task, out, job, agent, model, timeout, **kw):
        if seen is not None:
            seen.append({"model": model, **kw})
        return harbor_runner.CheckJobResult(report=report, cost_usd=0.2 if report else None,
                                            error=None if report else "wrote no check_report.json")

    monkeypatch.setattr(task_runner.harbor_runner, "run_check", run_check)
    monkeypatch.setattr(task_runner.budget, "record", lambda *a, **k: None)


def test_a_rubric_check_that_scored_nothing_offers_a_second_opinion(world):
    put(world, "rubric_check", "failed", NOTHING)
    c = card(world)
    assert (c.status, c.needs_second_opinion, c.decided_by) == ("failed", True, None)
    put(world, "rubric_check", "passed", scored())
    assert card(world).needs_second_opinion is False


def test_the_second_model_scoring_clears_a_check_that_scored_nothing(world, monkeypatch):
    put(world, "rubric_check", "failed", NOTHING)
    seen = []
    fake_check(monkeypatch, {"results": scored(blocking=["ctrf_reporting"])["results"]}, seen)
    asyncio.run(task_runner.run_rubric_check_second_opinion("s1", "claude-sonnet-5-5", "medium"))
    c = card(world)
    assert (c.status, c.first_status, c.decided_by) == ("passed", "failed", "claude-sonnet-5-5")
    assert json.loads(c.logs)["error"]  # the first run is never edited
    assert c.second_opinion["agreement"]["first_scored"] is False
    assert seen[0]["model"] == "anthropic/claude-sonnet-5-5"
    assert seen[0]["rubric_path"] == task_runner._TB_CHECK_RUBRIC  # the first run's rubric


def test_a_second_opinion_on_blocking_failures_marks_which_model_failed_each(world, monkeypatch):
    put(world, "rubric_check", "passed", scored(blocking=["ctrf_reporting", "test_instruction_alignment"]))
    fake_check(monkeypatch, {"results": scored(blocking=["ctrf_reporting"])["results"]})
    asyncio.run(task_runner.run_rubric_check_second_opinion("s1", "claude-sonnet-5-5"))
    c = card(world)
    assert c.decided_by == "claude-sonnet-5-5" and c.first_status == "passed"
    assert c.second_opinion["agreement"]["both"] == ["ctrf_reporting"]
    assert c.second_opinion["agreement"]["first_only"] == ["test_instruction_alignment"]


def test_a_second_opinion_that_also_scores_nothing_leaves_the_first_result(world, monkeypatch):
    put(world, "rubric_check", "failed", NOTHING)
    fake_check(monkeypatch, None)
    asyncio.run(task_runner.run_rubric_check_second_opinion("s1", "claude-sonnet-5-5"))
    c = card(world)
    assert (c.status, c.decided_by) == ("failed", None)
    assert c.second_opinion["status"] == "failed"


def test_running_rubric_check_again_removes_the_old_second_opinion(world, monkeypatch):
    put(world, "rubric_check", "failed", NOTHING)
    put(world, second_opinion.RUBRIC_CHECK, "passed", scored())
    fake_check(monkeypatch, {"results": scored()["results"]})
    asyncio.run(task_runner.run_rubric_check("s1", "tb"))
    c = card(world)
    assert c.status == "passed" and c.second_opinion is None


# ---- the endpoint ---------------------------------------------------------------------------

def call(coro):
    return asyncio.run(coro)


def test_the_endpoint_needs_a_check_worth_a_second_opinion(world, monkeypatch):
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    put(world, "rubric_check", "passed", scored())
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_rubric_check_second_opinion("s1", None, db))
    assert "scored nothing or failed a blocking criterion" in e.value.detail


def test_a_valid_request_queues_the_run_on_the_default_model(world, monkeypatch):
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    monkeypatch.setattr(router.settings, "second_opinion_model", "claude-sonnet-5-5")
    put(world, "rubric_check", "failed", NOTHING)
    submitted = []

    async def fake_submit(key, coro):
        submitted.append(key)
        coro.close()

    monkeypatch.setattr(router.task_queue, "submit", fake_submit)
    with world.factory() as db:
        out = call(router.trigger_rubric_check_second_opinion("s1", None, db))
    assert out == {"status": "started", "model": "claude-sonnet-5-5"}
    assert submitted == ["s1:rubric_check_second_opinion"]
    c = card(world)
    assert c.second_opinion["status"] == "pending" and c.status == "failed"

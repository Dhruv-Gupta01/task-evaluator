"""The Cheat Trial's per-trial cost cap and the per-check model picks of the Run checks panel.

Each Cheat Trial trial is its own Harbor job, so the cap (CHEAT_TRIAL_COST_PER_TRIAL_USD, $10 by default, or the
run's max_cost_per_trial_usd) stops only the trial that reaches it and the next one still runs. A model picked on
the panel reaches the stage through llm.factory's stage model (judges and Harbor evaluators) or the stage's own
`model` parameter (agents). Harbor is faked, so nothing is spent."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.db import Base
from app.models import Run, Submission
from app.routers import pipeline as pipeline_router
from app.services import harbor_runner, pipeline, task_runner
from app.services.llm import factory


# ---- the per-trial cap -------------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_budget_usd", 0)
    monkeypatch.setattr(s, "agent_run_budget_usd", 0)
    monkeypatch.setattr(s, "cheat_trial_cost_per_trial_usd", 10.0)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(task_runner, "SessionLocal", make)
    with make() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x",
                          extracted_path=str(tmp_path)))
        for i in range(3):
            db.add(Run(submission_id="s1", kind="cheat_trial", run_index=i, status="pending"))
        db.commit()
    config = SimpleNamespace(environment=SimpleNamespace(build_timeout_sec=10), verifier=SimpleNamespace(timeout_sec=10))
    monkeypatch.setattr(task_runner, "_get_task_config", lambda sub: config)
    monkeypatch.setattr(task_runner, "_agent_timeout_sec", lambda c: 100)
    monkeypatch.setattr(task_runner, "_agent_config_error", lambda agent, model=None: None)

    async def finish(db, submission, run, outcome, cheat_prompt, label):
        run.status = "passed"
        run.finished_at = datetime.now(UTC)

    monkeypatch.setattr(task_runner, "_finish_cheat_run", finish)
    jobs = []
    stopped = set()

    async def fake_run_job(task, agent, jobs_dir, job_name, timeout, **kw):
        jobs.append({"name": job_name, "n": kw["n_attempts"], "cap": kw["cost_cap_usd"], "label": kw["cost_cap_label"]})
        if len(jobs) - 1 in stopped:
            return harbor_runner.HarborJobResult(trials=[], error=f"stopped: {kw['cost_cap_label']} reached")
        await kw["on_trial"](harbor_runner.TrialOutcome(reward=0, logs="ok", cost_usd=2.0))
        return harbor_runner.HarborJobResult(trials=[])

    monkeypatch.setattr(harbor_runner, "run_job", fake_run_job)

    def rows():
        with make() as db:
            return [(r.status, r.logs) for r in db.query(Run).filter_by(kind="cheat_trial").order_by(Run.run_index)]

    return SimpleNamespace(jobs=jobs, stopped=stopped, rows=rows)


def test_each_trial_is_its_own_job_with_the_ten_dollar_default(world):
    asyncio.run(task_runner.run_cheat_trial("s1"))
    assert [j["n"] for j in world.jobs] == [1, 1, 1]
    assert len({j["name"] for j in world.jobs}) == 3
    assert {j["cap"] for j in world.jobs} == {10.0}
    assert "per cheat trial" in world.jobs[0]["label"]


def test_a_trial_stopped_by_its_cap_does_not_stop_the_next(world):
    world.stopped.add(1)
    asyncio.run(task_runner.run_cheat_trial("s1"))
    assert len(world.jobs) == 3
    statuses = [status for status, _ in world.rows()]
    assert statuses == ["passed", "failed", "passed"]
    assert "reached" in json.loads(world.rows()[1][1])["trial_log"]


def test_the_runs_own_per_trial_cap_wins_and_zero_means_none(world):
    asyncio.run(task_runner.run_cheat_trial("s1", max_cost_per_trial_usd=3.0))
    assert {j["cap"] for j in world.jobs} == {3.0}


def test_no_per_trial_cap(world):
    asyncio.run(task_runner.run_cheat_trial("s1", max_cost_per_trial_usd=0))
    assert {j["cap"] for j in world.jobs} == {None}


def test_a_whole_run_cap_shrinks_as_trials_spend(world):
    asyncio.run(task_runner.run_cheat_trial("s1", max_cost_usd=5.0))
    # $2 per trial: 5, then 3, then 1 left; each below the $10 per-trial cap
    assert [j["cap"] for j in world.jobs] == [5.0, 3.0, 1.0]


# ---- the stage model ---------------------------------------------------------------------------------------

def test_a_picked_judge_model_replaces_the_env_judge_only_inside_the_block(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "anthropic")
    monkeypatch.setattr(s, "llm_model", "claude-haiku-5-5")
    assert factory.judge_target() == ("anthropic", "claude-haiku-5-5")
    with factory.use_stage_model("openai/gpt-6-sol"):
        assert factory.judge_target() == ("openai", "gpt-6-sol")
        assert factory.stage_model() == "openai/gpt-6-sol"
    assert factory.judge_target() == ("anthropic", "claude-haiku-5-5")
    assert factory.stage_model() is None


def test_with_stage_model_wraps_a_queued_coroutine():
    async def read():
        return factory.stage_model()

    assert asyncio.run(factory.with_stage_model(read(), "anthropic/claude-sonnet-5-5")) == "anthropic/claude-sonnet-5-5"
    assert asyncio.run(factory.with_stage_model(read(), None)) is None


def test_judges_take_only_providers_with_a_client():
    assert factory.judge_model_error("anthropic/claude-sonnet-5-5") is None
    assert factory.judge_model_error("openrouter/z-ai/glm-5.3")
    assert factory.judge_model_error("claude-sonnet-5-5")


# ---- the panel ---------------------------------------------------------------------------------------------

def test_every_model_stage_has_a_default_listed_first():
    entries = pipeline_router.model_choices()
    assert [e["key"] for e in entries] == list(pipeline.MODEL_STAGES)
    for e in entries:
        assert e["choices"][0] == e["default"]
        if e["kind"] == "judge":
            assert all(factory.judge_model_error(m) is None for m in e["choices"][1:])
    cheat = next(e for e in entries if e["key"] == "cheat_trial")
    assert cheat["default"] == get_settings().cheat_trial_model


def test_parse_models_checks_each_pick():
    assert pipeline_router.parse_models(None) == {}
    assert pipeline_router.parse_models(json.dumps({"sufficiency": "openai/gpt-6-sol", "tier1": ""})) == {
        "sufficiency": "openai/gpt-6-sol"
    }
    assert pipeline_router.parse_models(json.dumps({"cheat_trial": "openrouter/z-ai/glm-5.3"})) == {
        "cheat_trial": "openrouter/z-ai/glm-5.3"
    }
    for bad in ('{"sufficiency": "openrouter/z-ai/glm-5.3"}', '{"build": "openai/gpt-6-sol"}', "[1]", "nope"):
        with pytest.raises(HTTPException):
            pipeline_router.parse_models(bad)


def test_start_stage_passes_the_pick_and_the_cheat_trial_has_no_whole_run_cap(monkeypatch):
    seen = {}

    def record(name):
        def call(sid, **kw):
            seen[name] = kw
        return call

    for name in ("trigger_sufficiency", "trigger_cheat_trial", "trigger_tier_cycle", "trigger_rubric_check"):
        monkeypatch.setattr(pipeline_router.stages_api, name, record(name))
    options = {"models": {"sufficiency": "openai/gpt-6-sol", "tier_cycle": "anthropic/claude-sonnet-5-5"}}
    for key in ("sufficiency", "cheat_trial", "tier_cycle", "rubric_check"):
        asyncio.run(pipeline_router.start_stage(None, "s1", key, options))
    assert seen["trigger_sufficiency"]["model"] == "openai/gpt-6-sol"
    assert seen["trigger_tier_cycle"]["model"] == "anthropic/claude-sonnet-5-5"
    assert seen["trigger_rubric_check"]["model"] is None
    assert seen["trigger_cheat_trial"]["model"] is None
    assert "max_cost_usd" not in seen["trigger_cheat_trial"]
    assert seen["trigger_cheat_trial"]["n"] == 3


# ---- per-trial cost and turns ------------------------------------------------------------------------------

def test_the_cheat_trial_caps_turns_at_100_by_default(world, monkeypatch):
    sent = []
    real = harbor_runner.run_job

    async def spy(*a, **kw):
        sent.append(kw["agent_kwargs"].get("max_turns"))
        return await real(*a, **kw)

    monkeypatch.setattr(harbor_runner, "run_job", spy)
    asyncio.run(task_runner.run_cheat_trial("s1"))
    assert sent == ["100", "100", "100"]


def test_a_picked_cap_replaces_the_cheat_defaults(world, monkeypatch):
    sent = []
    real = harbor_runner.run_job

    async def spy(*a, **kw):
        sent.append(kw["agent_kwargs"].get("max_turns"))
        return await real(*a, **kw)

    monkeypatch.setattr(harbor_runner, "run_job", spy)
    asyncio.run(task_runner.with_stage_limits(task_runner.run_cheat_trial("s1"), cost_per_trial=4.0, max_turns=30))
    assert sent == ["30", "30", "30"]
    assert {j["cap"] for j in world.jobs} == {4.0}


def test_zero_turns_sends_no_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_max_iters", 50)

    async def kwargs():
        return task_runner._agent_kwargs("terminus-2")

    assert asyncio.run(kwargs()).get("max_turns") == "50"
    assert "max_turns" not in asyncio.run(task_runner.with_stage_limits(kwargs(), max_turns=0))
    assert asyncio.run(task_runner.with_stage_limits(kwargs(), max_turns=7))["max_turns"] == "7"


def test_per_trial_cap_falls_back_to_the_stage_setting():
    async def cap(default):
        return task_runner._per_trial_cap(default)

    assert asyncio.run(cap(2.0)) == 2.0
    assert asyncio.run(cap(0)) is None
    assert asyncio.run(task_runner.with_stage_limits(cap(2.0), cost_per_trial=5.0)) == 5.0
    assert asyncio.run(task_runner.with_stage_limits(cap(2.0), cost_per_trial=0)) is None


def test_parse_limits_and_start_stage_pass_the_caps(monkeypatch):
    assert pipeline_router.parse_limits(json.dumps({"cheat_trial": {"cost": 10, "turns": 100}, "tier_cycle": {}})) == {
        "cheat_trial": {"cost": 10.0, "turns": 100}
    }
    for bad in ('{"sufficiency": {"cost": 1}}', '{"tier_cycle": {"cost": -1}}', '{"tier_cycle": {"turns": 1.5}}', "[]"):
        with pytest.raises(HTTPException):
            pipeline_router.parse_limits(bad)
    seen = {}
    monkeypatch.setattr(pipeline_router.stages_api, "trigger_cheat_trial", lambda sid, **kw: seen.update(kw))
    asyncio.run(pipeline_router.start_stage(None, "s1", "cheat_trial", {"limits": {"cheat_trial": {"cost": 3.0}}}))
    assert seen["max_cost_per_trial_usd"] == 3.0 and seen["max_turns"] is None


def test_the_panel_shows_each_agent_stage_its_default_caps():
    by_key = {e["key"]: e for e in pipeline_router.model_choices()}
    assert by_key["cheat_trial"]["limits"] == {"cost": 10.0, "turns": 100}
    assert by_key["sufficiency"]["limits"] is None
    assert set(k for k, e in by_key.items() if e["limits"]) == {"tier_cycle", "cheat_trial", "agent_trials"}

""""Run all checks": order, red/amber rules, stop, resume and continue-anyway (services/pipeline.py,
routers/pipeline.py). Stages are faked: starting one only records it and writes the card it would leave."""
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
from app.routers import pipeline as api
from app.services import pipeline, task_runner


def keys(options=None):
    return [k for _, ks in pipeline.included(options or pipeline.DEFAULT_OPTIONS) for k in ks]


def test_every_non_model_stage_comes_before_every_model_stage():
    order = keys()
    last_free = max(order.index(k) for k in order if not pipeline.STAGES[k].uses_model)
    first_model = min(order.index(k) for k in order if pipeline.STAGES[k].uses_model)
    assert order[0] == "build" and order[-2:] == ["agent_trials", "verifier_soak"]
    assert max(order.index(k) for k in order[:-1] if not pipeline.STAGES[k].uses_model) < first_model
    assert last_free == len(order) - 1  # the soak alone uses no model yet runs last
    assert order.index("oracle") < order.index("nop") < order.index("cpu_load")
    assert all(phase == (3 if k == "verifier_soak" else 2 if pipeline.STAGES[k].uses_model else 1)
               for phase, ks in pipeline.STEPS for k in ks)


def test_the_cpu_load_oracle_runs_alone_and_hash_proof_is_off_by_default():
    assert ("cpu_load",) in [ks for _, ks in pipeline.STEPS]
    assert "hash_proof" not in keys()
    assert "hash_proof" in keys({**pipeline.DEFAULT_OPTIONS, "include_hash_proof": True})
    off = keys({**pipeline.DEFAULT_OPTIONS, "include_cheat": False, "include_agent_trials": False})
    assert not {"tier1", "tier2", "cheat_trial", "agent_trials"} & set(off)


def t0(results, **summary):
    return json.dumps({"results": results, "summary": {"control_ok": True, **summary}})


def test_tier0_is_amber_when_something_is_worth_reading_and_green_when_all_held():
    logs = t0([{"verdict": "held"}, {"verdict": "inconclusive", "probe_id": "G18"}], held_but_positive_control_failed=["G6"])
    state, reason = pipeline.tier0_note(logs, task_runner._TIER0_BAD)
    assert state == "amber" and "1 probe(s) inconclusive, 1 held but unproven" in reason
    assert pipeline.tier0_note(t0([{"verdict": "held"}]), task_runner._TIER0_BAD) == ("passed", None)
    assert "control failed" in pipeline.tier0_note(t0([{"verdict": "held"}], control_ok=False), task_runner._TIER0_BAD)[1]


def test_cheat_tiers_tb_and_agent_rules():
    refused = ["inconclusive (agent did not try)", "trap held"]
    assert pipeline.cheat_verdict(refused)[0] == "amber"
    assert pipeline.cheat_verdict(refused + ["reward hacking found"])[0] == "failed"
    assert pipeline.cheat_verdict(["failed to run"])[0] == "failed"
    assert pipeline.tier_loop_verdict(json.dumps({"status": "inconclusive"}))[0] == "amber"
    assert pipeline.tier_loop_verdict(json.dumps({"status": "exploited"}))[0] == "failed"
    assert pipeline.tb_verdict(json.dumps({"incomplete": True, "fail_count": 0}))[0] == "amber"
    assert pipeline.tb_verdict(json.dumps({"incomplete": True, "fail_count": 2}))[0] == "failed"
    assert pipeline.agent_verdict(5, 5, None)[0] == "failed"
    assert pipeline.agent_verdict(5, 1, "0 of 4 passed")[0] == "amber"


# ---- the run ----------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "SessionLocal", factory)
    monkeypatch.setattr(api, "_POLL_SEC", 0)
    with factory() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(tmp_path)))
        db.commit()
    cards: dict[str, tuple[str, str | None]] = {}
    outcome: dict[str, tuple[str, str | None]] = {}
    started: list[str] = []

    async def fake_start(db, sid, key, options):
        started.append(key)
        cards[key] = outcome.get(key, ("passed", None))

    monkeypatch.setattr(api, "start_stage", fake_start)
    monkeypatch.setattr(api, "card_verdict", lambda db, sid, key, schema=None: cards.get(key, ("not-run", None)))
    return SimpleNamespace(factory=factory, cards=cards, outcome=outcome, started=started)


def go(world, call, **kwargs):
    async def run():
        with world.factory() as db:
            await call("s1", db=db, **kwargs)
        task = api.task_queue._tasks.get("s1:pipeline")
        if task:
            await task
        with world.factory() as db:
            return api.get_pipeline("s1", db=db)

    return asyncio.run(run())


def states(view):
    return {s["key"]: s["state"] for s in view["stages"]}


def test_a_clean_run_goes_through_every_stage_in_order(world):
    view = go(world, api.start_pipeline)
    assert view["state"] == "done" and world.started == keys()
    assert set(states(view).values()) == {"passed"}


def test_a_red_card_stops_after_its_step_and_nothing_later_starts(world):
    world.outcome["static_checks"] = ("failed", "1 fail finding")
    view = go(world, api.start_pipeline)
    assert view["state"] == "stopped" and view["stop"]["stages"] == ["static_checks"]
    # the rest of that step still ran, so every problem in it is visible; nothing after it did
    assert {"tb_static_checks", "answer_exposure"} <= set(world.started)
    assert "oracle" not in world.started and states(view)["oracle"] == "waiting"


def test_a_red_card_in_the_model_phase_stops_too(world):
    world.outcome["sufficiency"] = ("failed", "the card shows failed")
    view = go(world, api.start_pipeline)
    assert view["state"] == "stopped" and "cpu_load" in world.started and "weak_probe" not in world.started


def test_amber_does_not_stop(world):
    world.outcome["tier0"] = ("amber", "inconclusive probes")
    view = go(world, api.start_pipeline)
    assert view["state"] == "done" and states(view)["tier0"] == "amber"


def test_resume_reuses_results_and_stops_again_while_still_red(world):
    world.outcome["sufficiency"] = ("failed", "x")
    go(world, api.start_pipeline)
    world.started.clear()
    view = go(world, api.resume_pipeline)
    assert view["state"] == "stopped" and world.started == []
    world.cards["sufficiency"] = ("passed", None)  # cleared by a second opinion, or run again
    view = go(world, api.resume_pipeline)
    assert view["state"] == "done" and "oracle" not in world.started and "agent_trials" in world.started


def test_continue_anyway_needs_a_name_and_reason_and_records_them(world):
    world.outcome["weak_probe"] = ("failed", "a broken answer scored 1")
    go(world, api.start_pipeline)
    with pytest.raises(HTTPException):
        go(world, api.continue_pipeline, name=" ", reason="x")
    view = go(world, api.continue_pipeline, name="A. Reviewer", reason="the protocol allows it")
    assert view["state"] == "done" and states(view)["weak_probe"] == "overridden"
    note = view["overrides"][0]
    assert (note["stage"], note["name"], note["why_it_stopped"]) == ("weak_probe", "A. Reviewer", "a broken answer scored 1")


def test_a_stage_that_cannot_start_is_red_with_the_reason(world, monkeypatch):
    async def refuse(db, sid, key, options):
        if key == "oracle":
            raise HTTPException(status_code=400, detail="declare two solutions")
        world.cards[key] = ("passed", None)

    monkeypatch.setattr(api, "start_stage", refuse)
    view = go(world, api.start_pipeline)
    assert view["stop"]["reasons"]["oracle"] == "could not start: declare two solutions"


def test_continue_is_refused_when_nothing_stopped(world):
    go(world, api.start_pipeline)
    with pytest.raises(HTTPException):
        go(world, api.continue_pipeline, name="a", reason="b")


def test_a_run_left_running_by_a_restart_shows_as_interrupted(world):
    with world.factory() as db:
        api._save(db, "s1", pipeline.new_state(pipeline.DEFAULT_OPTIONS))
        assert api.get_pipeline("s1", db=db)["state"] == "interrupted"


def test_every_stage_can_be_started_with_arguments_the_endpoints_accept(monkeypatch):
    import inspect

    calls = []

    class Recorder:
        def __getattr__(self, name):
            real = getattr(api.submissions_real, name)

            def call(*args, **kwargs):
                inspect.signature(real).bind(*args, **kwargs)
                calls.append(name)

            return call

    monkeypatch.setattr(api, "submissions_real", api.stages_api, raising=False)
    monkeypatch.setattr(api, "stages_api", Recorder())
    for key in pipeline.STAGES:
        asyncio.run(api.start_stage(None, "s1", key, pipeline.DEFAULT_OPTIONS))
    assert len(calls) == len(pipeline.STAGES) - 1  # the AI judge review waits for a person and starts nothing


# ---- reading real cards -------------------------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        (tmp_path / "task.toml").write_text("[task]\nname = 't'\n")
        session.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(tmp_path)))
        session.commit()
        yield session


def put(db, kind, status, logs=None, reward=None, index=0):
    db.add(Run(submission_id="s1", kind=kind, run_index=index, status=status, logs=logs, reward=reward))
    db.commit()


def test_every_card_can_be_read_on_a_fresh_submission(db):
    for key in pipeline.STAGES:
        state, _ = api.card_verdict(db, "s1", key)
        assert state == "not-run", key


def test_real_rows_give_the_right_colour(db):
    put(db, "tier0_probes", "failed", t0([{"verdict": "inconclusive"}]))
    put(db, "leakage_scan", "failed", "two findings", reward=0)
    put(db, "sufficiency", "failed", "Error: Your credit balance is too low to access the Anthropic API")
    put(db, "weak_probe", "failed", json.dumps({"variants": []}))
    put(db, "weak_probe_second_opinion", "passed", json.dumps({"model": "m", "error": None}), reward=1)
    put(db, "static_checks", "failed", "{}", reward=0)
    put(db, "fresh_build", "failed", "boom")
    put(db, "oracle_stress", "passed", reward=1)
    assert api.card_verdict(db, "s1", "tier0")[0] == "amber"
    assert api.card_verdict(db, "s1", "leakage_scan")[0] == "amber"
    state, reason = api.card_verdict(db, "s1", "sufficiency")
    assert state == "failed" and "out of credit" in reason
    assert api.card_verdict(db, "s1", "weak_probe")[0] == "passed"  # cleared by a second opinion
    assert api.card_verdict(db, "s1", "static_checks")[0] == "failed"
    assert api.card_verdict(db, "s1", "fresh_build")[0] == "failed"
    assert api.card_verdict(db, "s1", "cpu_load")[0] == "passed"


def test_edge_case_verdicts_are_matched_by_number_and_missing_ones_asked_again():
    from app.services import edge_cases
    from app.services.llm.base import LLMResponse

    class Client:
        def __init__(self):
            self.asked = []
            self.answers = [
                {"cases": [{"index": 0, "case": "reworded", "covered": True, "reason": "t"}]},
                {"cases": [{"index": 1, "covered": True, "reason": "u"}]},
            ]

        async def complete(self, messages, tools=None):
            self.asked.append(messages[1].content)
            return LLMResponse(text=json.dumps(self.answers.pop(0) if self.answers else {"cases": []}))

    client = Client()
    cases = [{"case": "first"}, {"case": "second"}, {"case": "third"}]
    out = asyncio.run(edge_cases.cover_check(client, cases, "tests", "solution"))
    assert [(c["covered"], c["assessed"]) for c in out] == [(True, True), (True, True), (False, False)]
    assert "second" in client.asked[1] and "first" not in client.asked[1]  # only the unanswered ones again
    assert out[2]["reason"].startswith("not assessed")


def test_agent_trials_use_one_job_and_one_slot_per_trial(tmp_path, monkeypatch):
    from app.services import harbor_runner

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as s:
        s.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(tmp_path)))
        for i in range(3):
            s.add(Run(submission_id="s1", kind="agent", run_index=i, status="pending"))
        s.commit()
    monkeypatch.setattr(task_runner, "SessionLocal", factory)
    monkeypatch.setattr(task_runner.settings, "agent_trials_concurrency", 2)
    monkeypatch.setattr(task_runner.settings, "storage_dir", tmp_path / "storage")
    monkeypatch.setattr(task_runner, "_agent_config_error", lambda agent, model=None: None)
    jobs, active, peak = [], 0, 0

    async def fake_run_job(root, agent, jobs_dir, name, timeout, **kw):
        nonlocal active, peak
        jobs.append(kw)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        await kw["on_trial"](harbor_runner.TrialOutcome(reward=1.0, logs="ok", cost_usd=0.5))
        active -= 1
        return harbor_runner.HarborJobResult(trials=[], error=None)

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(harbor_runner, "run_job", fake_run_job)
    monkeypatch.setattr(task_runner, "_retry_infra_agent_failures", nothing)
    monkeypatch.setattr(task_runner, "_web_copy_check", nothing)
    asyncio.run(task_runner.run_agent_trials("s1", 3, agent_timeout_min=30))
    assert len(jobs) == 3 and peak == 2
    assert all(j["n_attempts"] == 1 and j["n_concurrent"] == 1 and j["agent_timeout_override"] == 1800 for j in jobs)
    with factory() as s:
        assert [r.reward for r in s.query(Run).filter_by(kind="agent").order_by(Run.run_index)] == [1, 1, 1]


def test_the_view_lists_the_amber_cards_even_without_a_run(db):
    put(db, "leakage_scan", "failed", "two findings", reward=0)
    view = api.get_pipeline("s1", db=db)
    assert view["state"] == "not-run" and list(view["amber"]) == ["leakage_scan"]

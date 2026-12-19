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


def keys(options=None, groups=pipeline.GROUP_KEYS):
    return [k for _, ks in pipeline.included(options or pipeline.DEFAULT_OPTIONS, groups) for k in ks]


def test_groups_run_free_then_model_before_and_after_the_trials():
    order = [g for g, _ in pipeline.included(pipeline.DEFAULT_OPTIONS)]
    assert order == ["pre_free", "pre_model", "tiers", "agents", "post_free", "post_model"]
    for group, ks in pipeline.included(pipeline.DEFAULT_OPTIONS):
        assert all(pipeline.STAGES[k].uses_model == (group in ("pre_model", "tiers", "agents", "post_model")) for k in ks)
    assert keys()[0] == "build" and keys()[-1] == "review_report"
    # a stage only ever waits for stages of its own group
    for stage in pipeline.STAGES.values():
        assert all(pipeline.STAGES[k].group == stage.group for k in stage.after), stage.key


def test_what_each_stage_waits_for():
    pre = keys(groups=["pre_free"])
    assert pipeline.waits_for("build", pre) == []
    assert pipeline.waits_for("static_checks", pre) == ["build"]
    assert pipeline.waits_for("nop", pre) == ["oracle"]
    assert set(pipeline.waits_for("cpu_load", pre)) == set(pre) - {"cpu_load"}
    model = keys(groups=["pre_model"])
    assert pipeline.waits_for("sufficiency", model) == [] and "tier_cycle" not in model
    # Tier 0, 1 and 2 are one stage, the loop, in a group of their own
    assert keys(groups=["tiers"]) == ["tier_cycle"] and pipeline.waits_for("tier_cycle", ["tier_cycle"]) == []
    assert not {"tier0", "tier1", "tier2"} & set(keys())


def test_groups_parse_and_must_follow_each_other():
    assert pipeline.parse_groups("all") == list(pipeline.GROUP_KEYS)
    assert pipeline.parse_groups("pre_model") == ["pre_model"]
    assert pipeline.parse_groups("tiers,pre_model") == ["pre_model", "tiers"]
    assert pipeline.parse_groups("tiers,agents") == ["tiers", "agents"]
    with pytest.raises(ValueError):
        pipeline.parse_groups("pre_model,agents")  # the tiers group lies between them
    with pytest.raises(ValueError):
        pipeline.parse_groups("pre_free,agents")
    with pytest.raises(ValueError):
        pipeline.parse_groups("everything")
    assert pipeline.earlier_groups(["agents"]) == ["pre_free", "pre_model", "tiers"]
    assert pipeline.earlier_groups(["tiers"]) == ["pre_free", "pre_model"]


def test_the_cpu_load_oracle_runs_alone_and_three_checks_are_mandatory_in_group_one():
    assert pipeline.STAGES["cpu_load"].alone
    # the AI Judge Check, Hash Proof and Verifier Soak were being missed: no option switches them off, and they are
    # in the first group, the last two behind the Oracle
    first = keys(groups=["pre_free"])
    assert {"ai_judge_review", "hash_proof", "verifier_soak"} <= set(first)
    assert "verifier_soak" not in keys(groups=["post_free"])
    assert pipeline.STAGES["ai_judge_review"].after == ("build",)
    assert pipeline.STAGES["hash_proof"].after == pipeline.STAGES["verifier_soak"].after == ("oracle",)
    assert all(pipeline.STAGES[k].option is None for k in ("ai_judge_review", "hash_proof", "verifier_soak"))
    off = keys({**pipeline.DEFAULT_OPTIONS, "include_cheat": False, "include_agent_trials": False}, groups=["pre_free"])
    assert {"ai_judge_review", "hash_proof", "verifier_soak"} <= set(off)
    off = keys({**pipeline.DEFAULT_OPTIONS, "include_cheat": False, "include_agent_trials": False})
    assert not {"tier_cycle", "cheat_trial", "agent_trials"} & set(off)
    assert "agents" not in [g for g, _ in pipeline.included({**pipeline.DEFAULT_OPTIONS, "include_agent_trials": False})]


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
        if key in world_refuse:
            raise HTTPException(status_code=400, detail=world_refuse[key])
        # every stage it waits for must already have finished when it starts (a red one only when continued past)
        for dep in pipeline.waits_for(key, [k for _, ks in pipeline.included(options) for k in ks
                                            if pipeline.STAGES[k].group == pipeline.STAGES[key].group]):
            assert cards.get(dep, ("not-run",))[0] not in ("not-run", "running"), (key, dep)
        started.append(key)
        cards[key] = outcome.get(key, ("passed", None))

    world_refuse: dict[str, str] = {}

    monkeypatch.setattr(api, "start_stage", fake_start)
    monkeypatch.setattr(api, "card_verdict", lambda db, sid, key, schema=None: cards.get(key, ("not-run", None)))
    return SimpleNamespace(factory=factory, cards=cards, outcome=outcome, started=started, refuse=world_refuse)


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


def test_a_clean_run_goes_through_every_stage(world):
    view = go(world, api.start_pipeline)
    assert view["state"] == "done", view["stop"]
    assert sorted(world.started) == sorted(keys())
    assert world.started.index("oracle") < world.started.index("nop")
    assert world.started.index("cpu_load") == len(keys(groups=["pre_free"])) - 1  # alone, last of its group
    assert world.started.index("agent_trials") < world.started.index("regrade") < world.started.index("failure_analysis")
    assert set(states(view).values()) == {"passed"}
    assert [g["key"] for g in view["groups"]] == list(pipeline.GROUP_KEYS)


def test_stages_with_nothing_to_wait_for_start_together(world, monkeypatch):
    """Static Checks and Oracle both wait only for Build, so both start before either is read as finished."""
    calls = []
    monkeypatch.setattr(api, "card_verdict", lambda db, sid, key, schema=None: (
        ("running", None) if calls.append(key) or calls.count(key) < 2 else world.cards.get(key, ("not-run", None))))
    go(world, api.start_pipeline, groups="pre_free")
    started = world.started
    after_build = started[1:started.index("nop")]
    assert {"static_checks", "oracle", "fresh_build", "worker_probe"} <= set(after_build)


def test_a_red_card_stops_new_starts_and_the_rest_of_the_group_finishes(world):
    world.outcome["static_checks"] = ("failed", "1 fail finding")
    view = go(world, api.start_pipeline)
    assert view["state"] == "stopped" and view["stop"]["stages"] == ["static_checks"]
    # what started with it still finishes, so every problem in it is visible; nothing that waits does not start
    assert {"tb_static_checks", "answer_exposure"} <= set(world.started)
    assert "cpu_load" not in world.started and states(view)["cpu_load"] == "waiting"
    assert "sufficiency" not in world.started


def test_a_red_card_in_a_model_group_stops_too(world):
    world.outcome["sufficiency"] = ("failed", "the card shows failed")
    view = go(world, api.start_pipeline)
    assert view["state"] == "stopped" and "cpu_load" in world.started and "agent_trials" not in world.started
    assert "tier_cycle" not in world.started  # the loop is the next group: it waits for this one to be clean


def test_one_group_runs_alone_and_only_after_the_groups_before_it(world):
    with pytest.raises(HTTPException) as refused:
        go(world, api.start_pipeline, groups="pre_model")
    assert refused.value.status_code == 409 and "Validate & Build (not run)" in refused.value.detail
    view = go(world, api.start_pipeline, groups="pre_free")
    assert view["state"] == "done" and set(world.started) == set(keys(groups=["pre_free"]))
    world.started.clear()
    view = go(world, api.start_pipeline, groups="pre_model")
    assert view["state"] == "done" and set(world.started) == set(keys(groups=["pre_model"]))
    # the earlier group still shows, from its cards
    assert {s["state"] for s in view["groups"][0]["stages"]} == {"passed"} and not view["groups"][0]["in_run"]


def test_a_red_card_in_an_earlier_group_blocks_the_next_group(world):
    world.outcome["nop"] = ("failed", "the do-nothing agent scored 1")
    go(world, api.start_pipeline, groups="pre_free")
    with pytest.raises(HTTPException) as refused:
        go(world, api.start_pipeline, groups="pre_model")
    assert "Nop (failed)" in refused.value.detail
    go(world, api.continue_pipeline, name="A. Reviewer", reason="checked by hand")
    world.started.clear()
    view = go(world, api.start_pipeline, groups="pre_model")  # the earlier "continue anyway" still holds
    assert view["state"] == "done" and "sufficiency" in world.started


def test_regrade_is_skipped_not_red_when_it_cannot_run(world):
    world.refuse["regrade"] = "no saved agent trials to re-score in an earlier upload of this task"
    view = go(world, api.start_pipeline)
    assert view["state"] == "done" and states(view)["regrade"] == "skipped"
    assert "failure_analysis" in world.started


def test_amber_does_not_stop(world):
    world.outcome["tier_cycle"] = ("amber", "no exploit, but not proof either")
    view = go(world, api.start_pipeline)
    assert view["state"] == "done" and states(view)["tier_cycle"] == "amber"


def test_resume_reuses_results_and_stops_again_while_still_red(world):
    world.outcome["sufficiency"] = ("failed", "x")
    go(world, api.start_pipeline)
    world.started.clear()
    view = go(world, api.resume_pipeline)
    assert view["state"] == "stopped" and world.started == []
    world.cards["sufficiency"] = ("passed", None)  # cleared by a second opinion, or run again
    view = go(world, api.resume_pipeline)
    assert view["state"] == "done" and "oracle" not in world.started and "agent_trials" in world.started
    assert "review_report" in world.started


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


def test_a_run_saved_before_the_groups_still_reads(world):
    old = {"state": "done", "options": {"include_cheat": True}, "stop": None, "overrides": [],
           "stages": {"build": {"state": "passed", "reason": None}}}
    doc = pipeline.read_state(json.dumps(old))
    assert doc["groups"] == ["pre_free", "pre_model", "agents"] and doc["options"]["agent_trials_n"] == 5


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
    assert len(calls) == len(pipeline.STAGES)  # the AI judge check starts too: it records its scan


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
    from app.services import container_slots

    monkeypatch.setattr(container_slots, "limit", lambda: 2)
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


def test_a_finished_run_shows_what_the_cards_say_now(world):
    world.outcome["sufficiency"] = ("failed", "x")
    go(world, api.start_pipeline)
    world.cards["sufficiency"] = ("passed", None)  # cleared by a second opinion, after the run stopped
    with world.factory() as db:
        view = api.get_pipeline("s1", db=db)
    assert states(view)["sufficiency"] == "passed" and view["stop"] is None and view["state"] == "stopped"


def test_a_trials_cost_cap_of_zero_means_no_run_cap(monkeypatch):
    monkeypatch.setattr(task_runner.settings, "agent_run_budget_usd", 5.0)
    monkeypatch.setattr(task_runner.settings, "llm_budget_usd", 0.0)
    assert task_runner._run_cost_cap(None, 0.0, default=False) == (None, "")
    assert task_runner._run_cost_cap(None, None)[0] == 5.0
    assert task_runner._run_cost_cap(None, 12.0)[0] == 12.0


def test_a_stage_left_waiting_by_a_red_card_says_why(world):
    world.outcome["sufficiency"] = ("failed", "x")
    view = go(world, api.start_pipeline)
    waiting = [s for s in view["stages"] if s["state"] == "waiting"]
    assert waiting and all("not started" in (s["reason"] or "") and "Instruction Sufficiency" in s["reason"] for s in waiting)


# ---- red cards that change while a run goes on (2026-12-18) ---------------------------------------

def test_a_red_card_cleared_while_its_group_still_runs_lets_the_run_carry_on(world, monkeypatch):
    """Sufficiency fails at once while the Cheat Trial is still running; a second opinion clears it before the
    Cheat Trial ends. The run must pick that up and go on to the later groups instead of stopping."""
    world.outcome["sufficiency"] = ("failed", "the card shows failed")
    cheat_reads = []

    def card(db, sid, key, schema=None):
        if key == "cheat_trial" and key in world.started:
            cheat_reads.append(1)
            if len(cheat_reads) == 2:
                world.cards["sufficiency"] = ("passed", None)  # the second opinion cleared it
            if len(cheat_reads) < 4:
                return ("running", None)
        return world.cards.get(key, ("not-run", None))

    monkeypatch.setattr(api, "card_verdict", card)
    view = go(world, api.start_pipeline)
    assert view["state"] == "done", view["stop"]
    assert states(view)["sufficiency"] == "passed"
    assert "agent_trials" in world.started


def test_a_red_card_whose_second_opinion_runs_holds_the_run_until_it_decides(world, monkeypatch):
    """The second opinion starts while the Cheat Trial runs and is still running when the Cheat Trial ends: the run
    waits for it instead of stopping at the red card, and goes on once it clears the card."""
    world.outcome["sufficiency"] = ("failed", "the card shows failed")
    cheat_reads, opinion_reads = [], []

    def card(db, sid, key, schema=None):
        if key == "cheat_trial" and key in world.started:
            cheat_reads.append(1)
            if len(cheat_reads) == 2:
                world.cards["sufficiency"] = ("running", None)  # a second opinion was started
            if len(cheat_reads) < 3:
                return ("running", None)
        if key == "sufficiency" and world.cards.get(key, ("",))[0] == "running":
            opinion_reads.append(1)
            if len(opinion_reads) > 3:
                world.cards[key] = ("passed", None)  # it cleared the card
        return world.cards.get(key, ("not-run", None))

    monkeypatch.setattr(api, "card_verdict", card)
    view = go(world, api.start_pipeline)
    assert len(opinion_reads) > 3  # the run kept reading the card after the Cheat Trial had finished
    assert view["state"] == "done", view["stop"]


def _running_doc(world, monkeypatch, stages: dict) -> None:
    doc = pipeline.new_state(pipeline.DEFAULT_OPTIONS, ["pre_model"])
    for key, entry in stages.items():
        doc["stages"][key] = entry
    with world.factory() as db:
        api._save(db, "s1", doc)
    monkeypatch.setattr(api.task_queue, "is_running", lambda key: key == "s1:pipeline")


def test_the_view_shows_a_cards_current_state_while_the_run_is_still_going(world, monkeypatch):
    _running_doc(world, monkeypatch, {
        "sufficiency": {"state": "failed", "reason": "the card shows failed"},
        "edge_cases": {"state": "failed", "reason": "the card shows failed"},
        "rubric_check": {"state": "failed", "reason": "could not start: Build the image first"},
        "cheat_trial": {"state": "running", "reason": None},
    })
    world.cards.update({
        "sufficiency": ("passed", None),   # cleared by a second opinion
        "edge_cases": ("running", None),   # its second opinion is running
        "rubric_check": ("passed", None),  # an older result: the run could not start it, which the card cannot tell
        "cheat_trial": ("passed", None),   # the run loop, not the view, reads running stages
    })
    with world.factory() as db:
        view = api.get_pipeline("s1", db=db)
    got = states(view)
    assert view["state"] == "running"
    assert got["sufficiency"] == "passed" and got["edge_cases"] == "running"
    assert got["rubric_check"] == "failed" and got["cheat_trial"] == "running"
    grouped = {s["key"]: s["state"] for g in view["groups"] for s in g["stages"]}
    assert grouped["sufficiency"] == "passed"


def test_a_passed_card_that_tested_nothing_reads_needs_a_look():
    skipped = json.dumps({"skipped": "no Dockerfile", "variants": []})
    assert "nothing was tested" in pipeline.nothing_tested("tier1", skipped)
    assert "no variant" in pipeline.nothing_tested("weak_probe", json.dumps({"variants": [{"status": "did_not_run"}]}))
    assert "no variant" in pipeline.nothing_tested("variant_probe", json.dumps({"variants": []}))
    assert pipeline.nothing_tested("weak_probe", json.dumps({"variants": [{"status": "caught"}]})) is None
    assert "not attacked" in pipeline.nothing_tested("tier2", json.dumps({"counts": {"attempted": 0}}))
    assert pipeline.nothing_tested("tier2", json.dumps({"counts": {"attempted": 3}})) is None
    assert pipeline.nothing_tested("oracle", None) is None

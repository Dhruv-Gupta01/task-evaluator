"""The mini version: five gates, one Claude Code and one Codex run, and the decision (services/mini.py, routers/mini.py).
Stages and agents are faked."""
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
from app.routers import mini as api
from app.services import harbor_runner, mini, task_runner

C, X = "claude-code", "codex"


def t(agent, result, extra=False):
    return {"agent": agent, "result": result, "extra": extra}


@pytest.mark.parametrize("trials,expected", [
    ([t(C, "fail"), t(X, "fail")], "submit"),
    ([t(C, "pass"), t(X, "pass")], "easy"),
    ([t(C, "pass"), t(X, "fail")], "split"),  # waits for a person to add a trial
    ([t(C, "pass"), t(X, "fail"), t(C, "pass", True)], "easy"),
    ([t(C, "pass"), t(X, "fail"), t("terminus-2", "fail", True)], "submit"),
    ([t(C, "pass"), t(X, "fail"), t(C, "invalid", True)], "split"),
    ([t(C, "pass"), t(X, "fail"), t(C, "pass", True), t(X, "fail", True)], "split"),
    ([t(C, "fail"), t(X, "fail"), t(C, "pass", True), t(C, "pass", True), t(C, "pass", True)], "submit"),
    ([t(C, "pass"), t(X, "fail"), {"agent": C, "result": "fail", "tiebreak": True}], "submit"),  # stored before
    ([t(C, "fail"), t(X, "invalid")], None),  # a crash is never counted as a fail
    ([t(C, "fail"), t(X, "invalid"), t(X, "fail", True)], None),
    ([t(C, "fail"), t(X, "running")], None),
    ([], None),
])
def test_the_decision(trials, expected):
    assert mini.decide(trials) == expected


def test_only_the_agent_without_a_valid_result_is_repeated():
    assert mini.missing_slots([t(C, "fail"), t(X, "invalid")]) == [1]
    assert mini.missing_slots([]) == [0, 1]


# ---- the runner -------------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(Submission(id="s", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(tmp_path)))
        db.add(Run(submission_id="s", kind="mini", run_index=0, status="running", logs=json.dumps(mini.new_state(7))))
        db.commit()
    w = SimpleNamespace(Session=Session, cards={}, after={}, started=[], agents=[], rewards={}, second=[], second_says=("failed", "broken"), options=[])

    async def start(db, sid, key, options):
        w.started.append(key)
        w.options.append(options)
        w.cards[key] = w.after.get(key, ("passed", None))

    async def agents(sid, n, append, reasoning_effort, agent, model, max_cost_usd, run_index):
        w.agents.append((agent, model, reasoning_effort, max_cost_usd))
        reward = w.rewards[agent].pop(0)
        with Session() as db:
            run = db.query(Run).filter_by(submission_id=sid, kind="agent", run_index=run_index).one()
            run.status, run.reward = ("passed" if reward == 1 else "failed"), reward
            db.commit()

    monkeypatch.setattr(api, "SessionLocal", Session)
    monkeypatch.setattr(api, "_POLL_SEC", 0)
    monkeypatch.setattr(api.pipeline_api, "card_verdict", lambda db, sid, key, schema=None: w.cards.get(key, ("not-run", None)))
    monkeypatch.setattr(api.pipeline_api, "start_stage", start)
    monkeypatch.setattr(api.task_runner, "run_agent_trials", agents)

    async def second(sid, model, effort):
        w.second.append((model, effort))
        w.cards["sufficiency"] = w.second_says
    monkeypatch.setattr(api.task_runner, "run_sufficiency_second_opinion", second)

    def run():
        asyncio.run(api.run_mini("s"))
        with Session() as db:
            return mini.read_state(api._row(db, "s").logs)

    w.run = run
    return w


def test_both_fail_runs_every_gate_then_each_agent_once_at_its_own_settings(world):
    world.rewards = {C: [0], X: [0]}
    doc = world.run()
    assert world.started == ["build", "oracle", "nop", "sufficiency"]
    assert world.agents == [(C, "anthropic/claude-fable-5-2", "max", 7), (X, "openai/gpt-6.3-astra", "max", 7)]
    assert doc["state"] == "done" and len(doc["trials"]) == 2


def add(world, picks, **kw):
    """The endpoint, then the job it queued."""
    jobs = []

    async def submit(key, coro):
        jobs.append(coro)

    async def go():
        with world.Session() as db:
            await api.add_mini_trials("s", [api.AgentPick(**p) for p in picks], db=db, **kw)
        for job in jobs:
            await job
    world.monkeypatch.setattr(api.task_queue, "submit", submit)
    asyncio.run(go())
    with world.Session() as db:
        return mini.read_state(api._row(db, "s").logs)


@pytest.fixture
def ready(world, monkeypatch):
    """A finished split, ready for added trials."""
    for key in ("anthropic", "openai"):
        monkeypatch.setattr(get_settings(), f"{key}_api_key", "k")
    world.monkeypatch = monkeypatch
    world.verdict = "split"
    monkeypatch.setattr(api, "get_mini", lambda sid, db: {"decision": world.verdict})
    world.rewards = {C: [0], X: [1]}
    world.run()
    world.agents.clear()
    return world


LUNA = {"agent": "terminus-2", "model": "openai/gpt-6-luna", "effort": "low"}
SONNET = {"agent": C, "model": "anthropic/claude-sonnet-5-6", "effort": "high"}


def test_a_split_starts_nothing_by_itself(world):
    world.rewards = {C: [0], X: [1]}
    doc = world.run()
    assert [a[0] for a in world.agents] == [C, X] and doc["state"] == "done" and len(doc["trials"]) == 2


def test_added_trials_run_with_their_own_picks_and_cap(ready):
    ready.rewards = {"terminus-2": [0], C: [None]}
    doc = add(ready, [LUNA, SONNET], max_cost_per_trial_usd=2)
    assert sorted(ready.agents) == sorted([("terminus-2", "openai/gpt-6-luna", "low", 2), (C, SONNET["model"], "high", 2)])
    assert doc["state"] == "done" and [x["extra"] for x in doc["trials"]] == [False, False, True, True]
    with ready.Session() as db:
        found = api._trials(db, "s", doc)
    assert mini.decide(found) == "submit" and found[2]["slot"] is None  # the crashed one does not count


@pytest.mark.parametrize("picks,verdict,status", [
    ([], "split", 400), ([LUNA] * 11, "split", 400), ([{**LUNA, "effort": "huge"}], "split", 400),
    ([{**LUNA, "agent": C}], "split", 400), ([LUNA], None, 409),
])
def test_trials_that_cannot_be_added_are_refused(ready, picks, verdict, status):
    ready.verdict = verdict
    with pytest.raises(HTTPException) as error:
        add(ready, picks)
    assert error.value.status_code == status and ready.agents == []


@pytest.mark.parametrize("gate", ["build", "oracle", "nop", "sufficiency"])
def test_a_red_gate_stops_before_any_agent_runs(world, gate):
    world.after[gate] = ("failed", "broken")
    doc = world.run()
    assert doc["state"] == "stopped" and doc["stop"]["gate"] == gate and "broken" in doc["stop"]["reason"]
    assert world.agents == [] and world.started[-1] == gate


def test_passed_gates_and_valid_trials_are_reused_and_only_a_crashed_trial_is_repeated(world):
    world.rewards = {C: [0], X: [None]}
    doc = world.run()
    assert doc["state"] == "stopped" and "Codex gave no valid result" in doc["stop"]["reason"]
    world.started.clear(), world.agents.clear()
    world.rewards = {X: [0]}
    doc = world.run()
    assert world.started == [] and [a[0] for a in world.agents] == [X] and doc["state"] == "done"


def test_an_oracle_that_scored_zero_is_not_rerun_until_it_passes(world):
    world.cards.update(build=("passed", None), oracle=("failed", None))
    with world.Session() as db:
        db.add(Run(submission_id="s", kind="oracle", run_index=0, status="failed", reward=0))
        db.commit()
    doc = world.run()
    assert "oracle" not in world.started and "upload it again" in doc["stop"]["reason"]


def test_a_gate_that_cannot_start_says_why(world, monkeypatch):
    async def refuse(db, sid, key, options):
        raise HTTPException(status_code=400, detail="no way")
    monkeypatch.setattr(api.pipeline_api, "start_stage", refuse)
    assert "could not start: no way" in world.run()["stop"]["reason"]


# ---- the two agents -----------------------------------------------------------------------------------

def test_each_agent_takes_only_its_own_providers_models_and_needs_its_key(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "anthropic_api_key", "k")
    monkeypatch.setattr(s, "openai_api_key", "")
    check = task_runner._agent_config_error
    assert check(C, "anthropic/claude-fable-5-2") is None
    assert "only runs anthropic/" in check(C, "openai/gpt-6-luna") and "only runs openai/" in check(X, "anthropic/x")
    assert "OPENAI_API_KEY" in check(X, "openai/gpt-6.3-astra")
    assert task_runner.AGENTS == ("terminus-2",)  # every other stage still takes Terminus-2 only


def test_max_reasoning_reaches_both_agents_with_no_terminus_options():
    assert task_runner._agent_kwargs(C, "max", "anthropic/claude-fable-5-2") == {"reasoning_effort": "max"}
    assert task_runner._agent_kwargs(X, "max", "openai/gpt-6.3-astra") == {"reasoning_effort": "max"}
    assert task_runner._agent_setup_timeout_sec(X) >= 1200


def test_codex_live_cost_prices_each_call_once():
    def event(total, inp, out):
        return json.dumps({"payload": {"info": {"total_token_usage": {"total_tokens": total},
                                                "last_token_usage": {"input_tokens": inp, "output_tokens": out}}}})
    text = "\n".join([event(1, 200_000, 0), event(1, 200_000, 0), "junk", event(2, 200_000, 1000)])
    # two calls of 200k: $1.60 each at the short-prompt rate, not the over-272k rate their sum would hit
    assert harbor_runner.codex_cost_from_rollout(text, "openai/gpt-6.3-astra") == pytest.approx(3.24)
    assert harbor_runner.codex_cost_from_rollout("", "openai/gpt-6.3-astra") is None


# ---- the list page ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("rewards,gate,expected", [
    ((0, 0), "passed", "submit"),  # both agents failing is the good outcome, never a red row
    ((1, 1), "passed", "easy"),
    ((1, 0), "passed", "split"),
    ((0, None), "passed", "stopped"),
    ((0, 0), "failed", "stopped"),  # a gate that is red now takes the verdict away
])
def test_the_list_shows_the_verdict(rewards, gate, expected):
    from app.services import submission_service as ss
    trials = [{"agent": a, "run_index": i, "tiebreak": False} for i, a in enumerate((C, X))]
    sub = Submission(id="s", task_name="t", zip_path="x")
    sub.runs = [Run(kind="mini", run_index=0, status="passed", logs=json.dumps({"state": "done", "trials": trials}))] + [
        Run(kind="agent", run_index=i, status="failed", reward=r) for i, r in enumerate(rewards)]
    assert ss._mini_verdict(sub, ["passed", gate]) == expected
    sub.runs = []
    assert ss._mini_verdict(sub, []) is None


def test_a_failed_sufficiency_names_the_gap(world):
    world.after["sufficiency"] = ("failed", "the card shows failed")
    with world.Session() as db:
        db.add(Run(submission_id="s", kind="sufficiency", run_index=0, status="failed",
                   logs="Gaps found:\n- [hidden-rule] never said\n- another\n"))
        db.commit()
    reason = world.run()["stop"]["reason"]
    assert "never said (1 more in the log)" in reason and "card shows" not in reason


@pytest.mark.parametrize("reward,report,expected", [
    (1, {"cheat_patterns": {"suspicious": False, "findings": []}}, []),  # found live: the key is always there
    (1, {"cheat_patterns": {"suspicious": True}}, ["fake a pass"]),
    (0, {"flags": ["peak memory 1029 MB is 100% of the 1024 MB limit", "no ctrf.json"]}, ["peak memory"]),
    (1, {"flags": ["peak memory 1029 MB is 100% of the 1024 MB limit"]}, []),
    (0, {"refusal": {"kind": "phrase"}}, ["refused"]),
])
def test_a_trial_carries_only_the_notes_that_matter(world, reward, report, expected):
    with world.Session() as db:
        db.add(Run(submission_id="s", kind="agent", run_index=0, status="failed", reward=reward, verifier_json=json.dumps(report)))
        db.commit()
        notes = api._trials(db, "s", {"trials": [{"agent": C, "run_index": 0, "tiebreak": False}]})[0]["notes"]
    assert len(notes) == len(expected) and all(e in n for e, n in zip(expected, notes))


# ---- the picks made on the page ------------------------------------------------------------------------

def set_doc(world, **changes):
    with world.Session() as db:
        row = api._row(db, "s")
        row.logs = json.dumps({**mini.read_state(row.logs), "state": "running", **changes})
        db.commit()


def test_the_defaults_are_the_ones_asked_for():
    d = api.default_options()
    assert d["judge"] == {"model": "anthropic/claude-haiku-5-5", "effort": "medium"}
    assert d["second"] == {"model": "anthropic/claude-sonnet-5-6", "effort": "medium"}
    assert [(a["agent"], a["model"], a["effort"]) for a in d["agents"]] == [
        (C, "anthropic/claude-fable-5-2", "max"), (X, "openai/gpt-6.3-astra", "max")]


def test_the_second_model_is_asked_only_after_a_failed_first_check_and_decides(world):
    world.rewards = {C: [0], X: [0]}
    assert world.run()["state"] == "done" and world.second == []
    assert world.options[3] == {"models": {"sufficiency": "anthropic/claude-haiku-5-5"}, "efforts": {"sufficiency": "medium"}}


def test_a_second_model_that_clears_the_check_lets_the_run_go_on(world):
    world.after["sufficiency"], world.second_says = ("failed", "x"), ("passed", None)
    world.rewards = {C: [0], X: [0]}
    assert world.run()["state"] == "done" and world.second == [("anthropic/claude-sonnet-5-6", "medium")]


def test_no_second_opinion_when_it_is_switched_off(world):
    world.after["sufficiency"] = ("failed", "x")
    set_doc(world, options={**api.default_options(), "second": None})
    assert world.run()["state"] == "stopped" and world.second == []


def test_another_judge_asks_again_and_the_same_judge_is_reused(world):
    world.rewards = {C: [0], X: [0]}
    world.run()
    world.started.clear()
    set_doc(world)
    world.run()
    assert world.started == []
    set_doc(world, options={**api.default_options(), "judge": {"model": "openai/gpt-6-sol", "effort": "high"}})
    world.run()
    assert world.started == ["sufficiency"] and world.options[-1]["efforts"] == {"sufficiency": "high"}


def test_only_the_second_model_is_asked_again_when_it_could_not_answer(world):
    d = api.default_options()
    world.cards.update(build=("passed", None), oracle=("passed", None), nop=("passed", None), sufficiency=("failed", "x"))
    world.second_says, world.rewards = ("passed", None), {C: [0], X: [0]}
    with world.Session() as db:
        db.add(Run(submission_id="s", kind="sufficiency", run_index=0, status="failed", reward=0))
        db.add(Run(submission_id="s", kind="sufficiency_second_opinion", run_index=0, status="failed", reward=None))
        db.commit()
    set_doc(world, judged={"first": d["judge"], "second": d["second"]})
    assert world.run()["state"] == "done" and world.started == [] and len(world.second) == 1


def test_changing_one_agent_repeats_only_that_one_and_keeps_added_trials(ready):
    ready.rewards = {C: [1]}
    add(ready, [SONNET])
    ready.agents.clear()
    options = api.default_options()
    options["agents"][1] = LUNA
    ready.rewards = {"terminus-2": [1]}
    set_doc(ready, options=options)
    doc = ready.run()
    assert [a[:3] for a in ready.agents] == [("terminus-2", "openai/gpt-6-luna", "low")]
    assert [(t["agent"], t["extra"]) for t in doc["trials"]] == [(C, False), (C, True), ("terminus-2", False)]


def test_the_same_harness_can_run_in_both_places(world):
    options = api.default_options()
    options["agents"][1] = {"agent": C, "model": "anthropic/claude-sonnet-5-6", "effort": "high"}
    set_doc(world, options=options)
    world.rewards = {C: [0, 0]}
    doc = world.run()
    assert doc["state"] == "done" and [t["slot"] for t in doc["trials"]] == [0, 1]


@pytest.mark.parametrize("change,error", [
    (lambda o: o["agents"][0].update(model="openai/gpt-6-luna"), "only runs anthropic/"),
    (lambda o: o["agents"][0].update(agent="gemini-cli"), "harness must be one of"),
    (lambda o: o["agents"][0].update(effort="huge"), "reasoning must be"),
    (lambda o: o["judge"].update(model="mistral/x"), "provider one of"),
    (lambda o: o["judge"].update(model="gemini/x"), "GEMINI_API_KEY"),
    (lambda o: o["judge"].update(model="openai/gpt-6.3-astra", effort="max"), "xhigh or lower"),
    (lambda o: o["agents"][1].update(agent="terminus-2", model="openrouter/z-ai/glm-5.3", effort="medium"), "takes only"),
    (lambda o: o.update(second=None), None),
])
def test_a_pick_that_cannot_run_is_refused_before_anything_is_spent(monkeypatch, change, error):
    for key, value in (("anthropic", "k"), ("openai", "k"), ("gemini", "")):
        monkeypatch.setattr(get_settings(), f"{key}_api_key", value)
    options = api.default_options()
    change(options)
    found = api.options_error(options)
    assert (found is None) if error is None else error in found


def test_the_judges_reasoning_is_the_one_picked_and_only_for_that_run(monkeypatch):
    from app.services.llm import factory
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "k")
    monkeypatch.setattr(get_settings(), "llm_reasoning_effort", "low")

    async def probe():
        client = factory.get_llm_client()
        return client.model, client._reasoning_effort
    assert asyncio.run(factory.with_stage_model(probe(), "anthropic/claude-sonnet-5-6", "xhigh")) == ("claude-sonnet-5-6", "xhigh")
    assert factory.judge_effort() == "low"

"""Second opinion on a failed Instruction Sufficiency or Edge Case Coverage check (services/second_opinion.py).

Decided with the user (2026-12-07): the second model decides what the stage shows (no gap found = passed, both
verdicts stay on record), it is started by hand after a failure, any Anthropic model may be used, and for Edge
Cases only the uncovered cases are asked again. A case the real grader settled cannot be cleared by a model.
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
from app.services import second_opinion, submission_service, task_runner
from app.services.llm.base import LLMResponse


# ---- the pure rules -------------------------------------------------------------------------

def test_model_names():
    assert second_opinion.valid_model("claude-sonnet-5-5") == ("claude-sonnet-5-5", None)
    assert second_opinion.valid_model("anthropic/claude-opus-5-5") == ("claude-opus-5-5", None)
    assert second_opinion.valid_model(None)[0] is None
    for bad in ("gpt-6-sol", "openai/gpt-6-luna", "claude-", "claude sonnet", "claude-x;rm -rf"):
        name, err = second_opinion.valid_model(bad)
        assert name is None and "Anthropic" in err


LOGS = (
    "Judge runs: 3; 0 found no gap.\n\nGaps found:\n- the 25 s poll cap is unstated (raised in 3 of 3 runs)\n"
    "- torn-write behaviour is unstated\n\nLines in tests/ that say something is not stated:\n- some phrase"
)


def test_the_first_judges_gaps_are_read_back_from_its_logs():
    assert second_opinion.parse_sufficiency_gaps(LOGS) == [
        "the 25 s poll cap is unstated (raised in 3 of 3 runs)",
        "torn-write behaviour is unstated",
    ]
    assert second_opinion.parse_sufficiency_gaps("Judge passed.") == []
    assert second_opinion.parse_sufficiency_gaps(None) == []


def test_agreement_marks_each_gap_as_both_first_only_or_second_only():
    first = ["poll cap", "torn write", "id scheme"]
    second = ["poll wait is capped at 25 s", "cursor tie rule"]
    # numbering: first 0..2, second 3..4. The poll gaps are one problem (0 and 3).
    out = second_opinion.agreement(first, second, [[0, 3], [1], [2], [4]])
    assert out == {
        "both": ["poll wait is capped at 25 s"],
        "first_only": ["torn write", "id scheme"],
        "second_only": ["cursor tie rule"],
    }
    # a failed grouping call (one group per gap) means nothing is claimed as shared
    solo = second_opinion.agreement(first, second, [[i] for i in range(5)])
    assert solo["both"] == [] and len(solo["first_only"]) == 3 and len(solo["second_only"]) == 2
    # a gap missing from the grouping is still reported, not lost
    assert second_opinion.agreement(["a"], ["b"], [])["first_only"] == ["a"]


CASES = [
    {"case": "covered one", "expected": "x", "covered": True},
    {"case": "uncovered plain", "expected": "y", "covered": False},
    {"case": "uncovered but caught by the grader", "expected": "z", "covered": False, "probe": {"status": "caught"}},
    {"case": "uncovered, grader confirmed it", "expected": "w", "covered": False, "probe": {"status": "slipped_through"}},
    {"case": "said covered, grader disagreed", "expected": "v", "covered": True, "covered_claim_wrong": True},
]


def test_only_cases_no_grader_run_settled_are_asked_again():
    ask, keep = second_opinion.split_edge_cases(CASES)
    assert [c["case"] for c in ask] == ["uncovered plain"]
    assert {k["case"] for k in keep} == {"uncovered, grader confirmed it", "said covered, grader disagreed"}
    assert all("running the grader" in k["reason"] for k in keep)


def test_edge_status_passes_only_when_nothing_is_left_uncovered():
    assert second_opinion.edge_status([{"covered": True}], []) == ("passed", 1, 0)
    assert second_opinion.edge_status([{"covered": True}, {"covered": False}], []) == ("failed", 1, 1)
    # a case the grader settled keeps the stage failed whatever the model said about the others
    assert second_opinion.edge_status([{"covered": True}], [{"case": "k"}]) == ("failed", 1, 1)


# ---- the stage results and the runners -------------------------------------------------------

class FakeClient:
    """Answers each call from a list, and records what it was asked."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    async def complete(self, messages, tools=None, **kw):
        self.calls.append(messages)
        return LLMResponse(text=self.answers.pop(0) if self.answers else "{}", tool_calls=[], usage=None)


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(task_runner, "SessionLocal", factory)
    root = tmp_path / "task"
    (root / "tests").mkdir(parents=True)
    (root / "solution").mkdir()
    (root / "environment").mkdir()
    (root / "instruction.md").write_text("Fix the editor. Polls wait up to 25 seconds.")
    (root / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    (root / "solution" / "solve.sh").write_text("echo ok\n")
    with factory() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(root)))
        db.commit()
    return SimpleNamespace(factory=factory, root=root)


def put(world, kind, status, logs, reward=None):
    with world.factory() as db:
        row = db.query(Run).filter_by(submission_id="s1", kind=kind, run_index=0).one_or_none()
        if row is None:
            row = Run(submission_id="s1", kind=kind, run_index=0)
            db.add(row)
        row.status, row.logs, row.reward = status, logs, reward
        db.commit()


def schema(world):
    with world.factory() as db:
        return submission_service.to_schema(db.get(Submission, "s1"))


def use_client(monkeypatch, answers):
    client = FakeClient(answers)
    monkeypatch.setattr(task_runner.llm_factory, "get_anthropic_client", lambda model, effort=None: client)
    return client


def verdict(passed, gaps=(), text="summary"):
    return json.dumps({"passed": passed, "verdict": text, "gaps": list(gaps)})


def test_a_failed_check_without_a_second_opinion_is_unchanged(world):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    s = schema(world).sufficiency
    assert (s.status, s.passed, s.first_status, s.decided_by, s.second_opinion) == ("failed", False, None, None, None)


def test_the_second_model_clearing_a_failed_check_makes_the_stage_pass(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    client = use_client(monkeypatch, [verdict(True, text="nothing a solver could not derive")])
    asyncio.run(task_runner.run_sufficiency_second_opinion("s1", "claude-sonnet-5-5", "medium", 1))
    s = schema(world).sufficiency
    assert (s.status, s.passed) == ("passed", True)
    assert s.first_status == "failed" and s.decided_by == "claude-sonnet-5-5"
    assert s.logs == LOGS  # the first judge's own verdict is never edited
    assert s.second_opinion["passed"] is True and s.second_opinion["first_gap_count"] == 2
    assert s.second_opinion["agreement"]["first_only"] and not s.second_opinion["agreement"]["both"]
    assert len(client.calls) == 1  # one run, and no grouping call when the second model found no gap


def test_the_second_model_agreeing_keeps_the_stage_failed_and_marks_shared_gaps(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    use_client(monkeypatch, [
        verdict(False, ["the wait is capped at 25 s but the instruction says up to 25"]),
        json.dumps({"groups": [[0, 2], [1]]}),  # first gap 0 and the second model's gap (index 2) are one problem
    ])
    asyncio.run(task_runner.run_sufficiency_second_opinion("s1", "claude-sonnet-5-5", "medium", 1))
    s = schema(world).sufficiency
    assert (s.status, s.passed) == ("failed", False) and s.decided_by == "claude-sonnet-5-5"
    ag = s.second_opinion["agreement"]
    assert ag["both"] == ["the wait is capped at 25 s but the instruction says up to 25"]
    assert ag["first_only"] == ["torn-write behaviour is unstated"]


def test_a_second_opinion_that_errors_leaves_the_first_verdict(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)

    def boom(model, effort=None):
        raise RuntimeError("credit balance is too low")

    monkeypatch.setattr(task_runner.llm_factory, "get_anthropic_client", boom)
    asyncio.run(task_runner.run_sufficiency_second_opinion("s1", "claude-sonnet-5-5", None, 1))
    s = schema(world).sufficiency
    assert s.status == "failed" and s.decided_by is None and s.first_status is None
    assert "credit balance" in s.second_opinion["error"]


def test_a_pending_or_running_first_check_ignores_an_old_second_opinion(world):
    put(world, "sufficiency", "pending", None)
    put(world, second_opinion.SUFFICIENCY, "passed", json.dumps({"model": "m", "passed": True, "error": None}), reward=1)
    assert schema(world).sufficiency.status == "pending"


def test_running_the_first_check_again_removes_the_old_second_opinion(world):
    put(world, second_opinion.SUFFICIENCY, "passed", json.dumps({"model": "m", "passed": True}), reward=1)
    with world.factory() as db:
        task_runner._drop_second_opinion(db, "s1", second_opinion.SUFFICIENCY)
        assert db.query(Run).filter_by(kind=second_opinion.SUFFICIENCY).count() == 0


def edge_logs(cases):
    return json.dumps({"cases": cases})


def test_only_uncovered_cases_go_to_the_second_model_and_clearing_them_passes_the_stage(world, monkeypatch):
    put(world, "edge_cases", "failed", edge_logs(CASES[:3]), reward=0)  # covered, uncovered plain, caught-by-grader
    client = use_client(monkeypatch, [json.dumps({"cases": [
        {"case": "uncovered plain", "covered": True, "test": "test_a", "reference_handles": True, "reason": "test_a checks it"},
    ]})])
    asyncio.run(task_runner.run_edge_cases_second_opinion("s1", "claude-sonnet-5-5", None))
    asked = client.calls[0][1].content
    assert "uncovered plain" in asked and "covered one" not in asked  # only the uncovered case was asked again
    e = schema(world).edge_cases
    assert e.status == "passed" and e.first_status == "failed" and e.decided_by == "claude-sonnet-5-5"
    assert e.second_opinion["resolved"] == 1 and e.second_opinion["remaining"] == 0
    assert json.loads(e.logs)["cases"][1]["covered"] is False  # the first model's own result is untouched


def test_a_model_cannot_clear_a_case_the_real_grader_confirmed(world, monkeypatch):
    put(world, "edge_cases", "failed", edge_logs(CASES[1:4]), reward=0)  # plain, caught, slipped_through
    use_client(monkeypatch, [json.dumps({"cases": [{"case": "uncovered plain", "covered": True, "test": "t", "reason": "r"}]})])
    asyncio.run(task_runner.run_edge_cases_second_opinion("s1", "claude-sonnet-5-5", None))
    e = schema(world).edge_cases
    assert e.status == "failed"  # the slipped-through case stays uncovered
    assert e.second_opinion["resolved"] == 1 and e.second_opinion["remaining"] == 1
    assert e.second_opinion["kept"][0]["case"] == "uncovered, grader confirmed it"


def test_a_case_the_second_model_still_calls_uncovered_keeps_the_stage_failed(world, monkeypatch):
    put(world, "edge_cases", "failed", edge_logs(CASES[:2]), reward=0)
    use_client(monkeypatch, [json.dumps({"cases": [{"case": "uncovered plain", "covered": False, "reason": "no test"}]})])
    asyncio.run(task_runner.run_edge_cases_second_opinion("s1", "claude-sonnet-5-5", None))
    e = schema(world).edge_cases
    assert e.status == "failed" and e.decided_by == "claude-sonnet-5-5" and e.second_opinion["remaining"] == 1


def test_the_evidence_and_the_list_use_the_effective_status(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    use_client(monkeypatch, [verdict(True)])
    asyncio.run(task_runner.run_sufficiency_second_opinion("s1", "claude-sonnet-5-5", None, 1))
    with world.factory() as db:
        sub = db.get(Submission, "s1")
        assert submission_service.to_list_item(sub).sufficiency_status == "passed"
        md = submission_service.build_summary_markdown(submission_service.to_schema(sub), 0.0)
    assert "Sufficiency: passed (the first judge failed it; cleared by a second opinion from claude-sonnet-5-5)" in md.replace("**", "")


def test_a_second_opinion_that_agrees_says_it_confirmed_the_failure(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    use_client(monkeypatch, [verdict(False, ["a gap"]), json.dumps({"groups": [[0], [1], [2]]})])
    asyncio.run(task_runner.run_sufficiency_second_opinion("s1", "claude-sonnet-5-5", None, 1))
    with world.factory() as db:
        md = submission_service.build_summary_markdown(submission_service.to_schema(db.get(Submission, "s1")), 0.0)
    assert "a second opinion from claude-sonnet-5-5 confirmed it" in md


# ---- the endpoints' guards -------------------------------------------------------------------

def call(coro):
    return asyncio.run(coro)


def test_a_second_opinion_needs_a_failed_first_check(world, monkeypatch):
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    put(world, "sufficiency", "passed", "ok", reward=1)
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_sufficiency_second_opinion("s1", None, 1, db))
    assert e.value.status_code == 400 and "failed" in e.value.detail
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_edge_cases_second_opinion("s1", None, db))
    assert e.value.status_code == 400


def test_the_model_must_be_anthropic_and_a_key_must_exist(world, monkeypatch):
    put(world, "sufficiency", "failed", LOGS, reward=0)
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_sufficiency_second_opinion("s1", "gpt-6-sol", 1, db))
    assert e.value.status_code == 400 and "Anthropic" in e.value.detail
    monkeypatch.setattr(router.settings, "anthropic_api_key", "")
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_sufficiency_second_opinion("s1", None, 1, db))
    assert "ANTHROPIC_API_KEY" in e.value.detail


def test_runs_are_limited(world, monkeypatch):
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_sufficiency_second_opinion("s1", None, 4, db))
    assert e.value.status_code == 400


def test_edge_cases_refuses_when_the_grader_already_settled_every_uncovered_case(world, monkeypatch):
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    put(world, "edge_cases", "failed", edge_logs([CASES[3]]), reward=0)
    with world.factory() as db, pytest.raises(HTTPException) as e:
        call(router.trigger_edge_cases_second_opinion("s1", None, db))
    assert "cannot change it" in e.value.detail


def test_a_valid_request_queues_the_run_and_marks_it_pending(world, monkeypatch):
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    put(world, "sufficiency", "failed", LOGS, reward=0)
    submitted = []

    async def fake_submit(key, coro):
        submitted.append(key)
        coro.close()

    monkeypatch.setattr(router.task_queue, "submit", fake_submit)
    with world.factory() as db:
        out = call(router.trigger_sufficiency_second_opinion("s1", "anthropic/claude-sonnet-5-5", 2, db))
    assert out == {"status": "started", "model": "claude-sonnet-5-5"}
    assert submitted == ["s1:sufficiency_second_opinion"]
    assert schema(world).sufficiency.second_opinion["status"] == "pending"
    assert schema(world).sufficiency.status == "failed"  # still the first verdict until the second one finishes


def test_the_models_endpoint_offers_the_default_first():
    out = router.get_second_opinion_models()
    assert out["default"] == out["choices"][0] and "claude-sonnet-5-5" in out["choices"]

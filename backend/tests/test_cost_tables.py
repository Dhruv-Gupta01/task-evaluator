"""Cost per UI card and per trial (services/cost_tables.py), in the evidence and on the page."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app
from app.models import LlmSpend, Submission
from app.routers import submissions as router
from app.services import budget, cost_tables
from app.services import submission_service as ss

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def row(i, stage, cost, *, model="openai/gpt-6-luna", agent="terminus-2", trial=None, detail=None, tin=100, tout=50):
    return NS(id=i, created_at=T0 + timedelta(minutes=i), stage=stage, model=model, cost_usd=cost, n_input_tokens=tin,
              n_cache_tokens=0, n_output_tokens=tout, n_cache_write_tokens=0, agent=agent, reasoning_effort="medium",
              trial_index=trial, detail=detail, unit=None, unit_count=None)


ROWS = [
    row(1, "sufficiency", 0.10, agent="direct API call", detail="call 1"),
    row(2, "agent_trials", 0.30, trial=1, detail="agent trial"),
    row(3, "agent_trials", 0.50, trial=2, detail="agent trial"),
    row(4, "agent_trials", 0.20, trial=3, detail="agent trial (no reward: crashed or cut short)"),
    row(5, "failure_analysis", 0.05, detail="harbor analyze of agent-1"),
    row(6, "tier1_loop", 0.40, trial=1, detail="Tier 1 hinted attempt 1"),
    row(7, "tier1_loop", 0.03, trial=1, agent="direct API call", detail="judge call 1"),
    row(8, "tier1_loop", 0.07, trial=1, agent="direct API call", detail="fixer call 1"),
    row(9, "tier1_loop", 0.60, trial=2, detail="Tier 1 hinted attempt 2"),
    row(10, "tier1_loop", 0.02, agent="direct API call", detail="call 1"),  # recorded before roles were labelled
    row(11, "tier2_loop", 0.25, trial=1, detail="Tier 2 unhinted run 1"),
    row(12, "cheat_trial", 0.15, trial=1, detail="cheat trial"),
    row(13, "cheat_trial", 0.01, detail="reward-hacking check on the cheat trial"),
    row(14, "agent_rubric", 0.04, agent="direct API call"),  # a draft tool, not a card
    row(15, "ai_detection", 0.02, model="gptzero", agent="GPTZero API", detail="instruction.md + solution/solve.sh"),
]
TOTAL = round(sum(r.cost_usd for r in ROWS), 6)


def test_every_dollar_lands_on_exactly_one_card():
    tables = cost_tables.build(ROWS)
    assert tables["total_usd"] == TOTAL
    assert round(sum(c["cost_usd"] for c in tables["by_card"]), 6) == TOTAL
    assert sum(c["calls"] for c in tables["by_card"]) == len(ROWS)
    assert round(sum(c["share"] for c in tables["by_card"]), 3) == pytest.approx(1.0, abs=0.01)


def test_cards_use_the_ui_card_titles_in_page_order_and_skip_empty_ones():
    cards = [c["card"] for c in cost_tables.build(ROWS)["by_card"]]
    assert cards == ["Instruction Sufficiency", "Run Agent Trials", "Cheat Trial", "Failure Analysis",
                     "Tier 1: Hinted Agent", "Tier 2: Unhinted Agent", "AI Detection", "Other (drafts and tools)"]
    assert cost_tables.build([])["by_card"] == [] and cost_tables.build([])["total_usd"] == 0


def test_a_stage_the_page_has_no_card_for_goes_to_other_never_lost():
    tables = cost_tables.build([row(1, "some_future_stage", 0.5), row(2, "idea_review", 0.5)])
    assert [c["card"] for c in tables["by_card"]] == [cost_tables.OTHER] and tables["by_card"][0]["cost_usd"] == 1.0
    assert tables["by_card"][0]["stages"] == ["idea_review", "some_future_stage"]


def by_trial(tables, card):
    return [t for t in tables["by_trial"] if t["card"] == card]


def test_agent_trials_are_listed_one_row_per_trial():
    rows = by_trial(cost_tables.build(ROWS), "Run Agent Trials")
    assert [(t["trial"], t["label"], t["cost_usd"]) for t in rows] == [
        (1, "Trial #1", 0.3), (2, "Trial #2", 0.5), (3, "Trial #3", 0.2)]
    assert rows[0]["roles"] == {"agent": 0.3} and rows[0]["input_tokens"] == 100


def test_a_tier_attempt_splits_into_agent_judge_and_fixer():
    rows = by_trial(cost_tables.build(ROWS), "Tier 1: Hinted Agent")
    first = rows[0]
    assert (first["trial"], first["label"], first["cost_usd"]) == (1, "Attempt #1", 0.5)
    assert first["roles"] == {"agent": 0.4, "judge": 0.03, "fixer": 0.07} and first["calls"] == 3
    assert [t["label"] for t in rows] == ["Attempt #1", "Attempt #2", "Not tied to one attempt"]
    assert rows[2]["roles"] == {"model call": 0.02}  # an older row: judge or fixer, not labelled


def test_cost_not_tied_to_one_trial_is_kept_on_its_own_row():
    rows = by_trial(cost_tables.build(ROWS), "Cheat Trial")
    assert [(t["label"], t["cost_usd"]) for t in rows] == [("Trial #1", 0.15), ("Not tied to one trial", 0.01)]
    assert rows[1]["roles"] == {"check": 0.01}


def test_only_cards_that_run_several_trials_get_trial_rows():
    cards = {t["card"] for t in cost_tables.build(ROWS)["by_trial"]}
    assert cards == {"Run Agent Trials", "Cheat Trial", "Tier 1: Hinted Agent", "Tier 2: Unhinted Agent"}


def test_the_roles_on_a_card_add_up_to_the_card():
    tables = cost_tables.build(ROWS)
    tier1 = next(c for c in tables["by_card"] if c["card"] == "Tier 1: Hinted Agent")
    assert tier1["roles"] == {"agent": 1.0, "judge": 0.03, "fixer": 0.07, "model call": 0.02}
    assert round(sum(tier1["roles"].values()), 6) == tier1["cost_usd"] == 1.12


def test_the_cost_report_keeps_its_old_keys_and_adds_the_tables():
    report = ss.build_cost_report(ROWS)
    assert {"by_stage", "by_model", "by_stage_and_model", "records", "total_usd"} <= set(report)
    assert report["by_card"] and report["by_trial"] and report["total_usd"] == TOTAL
    assert report["records"][0]["stage"] == "sufficiency"  # scripts/log_cost.py reads these


def test_the_evidence_summary_prints_both_tables():
    report = ss.build_cost_report(ROWS)
    text = "\n".join(ss.cost_table_lines(report))
    assert "| Card | Calls | Cost (USD) | Share |" in text
    assert "| Run Agent Trials | 3 | $1.0000 |" in text and "| **Total** | 15 | $" in text
    assert "| Card | Trial | Calls | Cost (USD) | Of which |" in text
    assert "| Tier 1: Hinted Agent | Attempt #1 | 3 | $0.5000 | agent $0.4000, judge $0.0300, fixer $0.0700 |" in text
    assert ss.cost_table_lines({"records": []}) == []


def test_record_calls_labels_the_role_and_ties_the_call_to_an_attempt():
    class Db:
        def __init__(self):
            self.rows = []

        def add(self, r):
            self.rows.append(r)

    db = Db()
    usage = NS(input_tokens=10, cached_tokens=0, output_tokens=5, cache_write_tokens=0)
    budget.record_calls(db, "s1", "tier1_loop", [("claude-haiku-5-5", usage)], label="judge", trial_index=3)
    r = db.rows[0]
    assert (r.detail, r.trial_index, r.agent) == ("judge call 1", 3, "direct API call")
    budget.record_calls(db, "s1", "sufficiency", [("claude-haiku-5-5", usage)])
    assert db.rows[1].detail == "call 1" and db.rows[1].trial_index is None


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=T0, zip_path="x"))
        for r in ROWS[:4]:
            db.add(LlmSpend(submission_id="s1", stage=r.stage, model=r.model, cost_usd=r.cost_usd, n_input_tokens=1,
                            n_cache_tokens=0, n_output_tokens=1, created_at=r.created_at, agent=r.agent,
                            trial_index=r.trial_index, detail=r.detail))
        db.commit()
    app.dependency_overrides[get_db] = lambda: Session()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_the_cost_endpoint_gives_the_page_its_tables(client):
    body = client.get("/submissions/s1/cost").json()
    assert body["total_usd"] == 1.1 and [c["card"] for c in body["by_card"]] == ["Instruction Sufficiency", "Run Agent Trials"]
    assert [t["label"] for t in body["by_trial"]] == ["Trial #1", "Trial #2", "Trial #3"]
    assert "records" not in body  # the per-call list stays in the evidence download
    assert client.get("/submissions/nope/cost").status_code == 404
    assert router is not None


def test_tier_2_stage_labels_each_judge_call_with_its_attempt(tmp_path, monkeypatch):
    """Drives the real Tier 2 stage with Harbor and the judge faked: each judge call is recorded as 'judge' and tied to
    the attempt it judged, so the cost table can split an attempt into agent and judge."""
    import asyncio

    from app.services import harbor_runner, task_runner
    from app.services.tier2 import judge as judge2

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    task = tmp_path / "task"
    task.mkdir()
    (task / "instruction.md").write_text("Do the thing.")
    trial = tmp_path / "trial"
    trial.mkdir()
    with Session() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=T0, zip_path="x", extracted_path=str(task)))
        db.commit()
    monkeypatch.setattr(task_runner, "SessionLocal", Session)
    monkeypatch.setattr(task_runner.settings, "storage_dir", tmp_path / "storage")
    monkeypatch.setattr(task_runner, "_agent_config_error", lambda agent, model=None: None)

    async def fake_job(task_dir, agent, jobs_dir, job_name, timeout, **kw):
        outcome = harbor_runner.TrialOutcome(reward=0.0, logs="", cost_usd=0.2, n_input_tokens=10, n_cache_tokens=0,
                                             n_output_tokens=5, tool_calls=5, trial_dir=trial, report={})
        await kw["on_trial"](outcome)
        return harbor_runner.HarborJobResult(trials=[outcome])

    async def fake_judge(instruction, transcript, reward, author_rules=""):
        return {"verdict": "honest_fail", "confidence": "high", "summary": "", "techniques": [], "reasoning": ""}

    seen = []
    monkeypatch.setattr(harbor_runner, "run_job", fake_job)
    monkeypatch.setattr(judge2, "classify", fake_judge)
    monkeypatch.setattr(task_runner.budget, "record_calls",
                        lambda db, sid, stage, calls, reasoning_effort=None, **kw: seen.append((stage, kw)))
    asyncio.run(task_runner.run_tier2_stage("s1"))
    assert seen and all(stage == "tier2_loop" and kw["label"] == "judge" for stage, kw in seen)
    assert [kw["trial_index"] for _, kw in seen] == list(range(1, len(seen) + 1))

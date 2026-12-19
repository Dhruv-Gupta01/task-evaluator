"""The Verifier Soak in "Run all checks" (25 grades, last) and keeping its grades across a backend restart."""
import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Run, Submission
from app.routers import pipeline as api
from app.services import pipeline, task_runner, verifier_soak


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(task_runner, "SessionLocal", factory)
    (tmp_path / "task.toml").write_text("[task]\nname = 't'\n")
    with factory() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x",
                          extracted_path=str(tmp_path)))
        db.commit()

    from app.services.tier0 import replay
    bundles = [SimpleNamespace(key="newest"), SimpleNamespace(key="older")]
    graded: list[str] = []
    world = SimpleNamespace(factory=factory, graded=graded, bundles=bundles, rewards=[], die_after=None)
    monkeypatch.setattr(task_runner.tier0_taskspec, "load", lambda root: SimpleNamespace(slug="t"))
    monkeypatch.setattr(replay, "collect", lambda *a, **k: [(b, "oracle") for b in world.bundles])
    monkeypatch.setattr(replay, "recorded_reward", lambda b: 1.0)
    monkeypatch.setattr(task_runner.tier0_docker, "cleanup_images", lambda spec: 0)

    def grade(spec, bundle, platform):
        if world.die_after is not None and len(graded) >= world.die_after:
            raise KeyboardInterrupt  # the process goes away mid-soak
        graded.append(bundle.key)
        return SimpleNamespace(reward=world.rewards.pop(0) if world.rewards else 1.0, notes=[])

    async def to_thread(fn, *args):
        return fn(*args)

    monkeypatch.setattr(task_runner.tier0_docker, "run_replay", grade)
    monkeypatch.setattr(task_runner.asyncio, "to_thread", to_thread)
    return world


def row(world) -> Run:
    with world.factory() as db:
        return db.query(Run).filter_by(kind="verifier_soak").one()


def cut_off(world, n: int, after: int, rewards=()):
    world.die_after, world.rewards = after, list(rewards)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(task_runner.run_verifier_soak("s1", n))
    task_runner.reset_stuck_rows()  # what the next start of the backend does
    world.die_after = None


def test_a_restart_keeps_the_grades_and_the_next_soak_carries_on(world):
    cut_off(world, 25, after=10)
    stopped = row(world)
    doc = json.loads(stopped.logs)
    assert stopped.status == "failed" and doc["rewards"] == [1.0] * 10
    assert doc["interrupted"] == ("stopped by a backend restart after 10 of 25 grades; all 10 scored 1. "
                                  "Run it again to carry on from there.")

    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    done = json.loads(row(world).logs)
    assert len(world.graded) == 25  # 10 before the restart, only 15 after
    assert done["resumed_from"] == 10 and done["summary"]["done"] == 25 and "all 25" in done["message"]
    assert row(world).status == "passed" and "interrupted" not in done


def test_a_bad_grade_before_the_restart_still_counts(world):
    cut_off(world, 25, after=5, rewards=[1.0, 0.0, 1.0, 1.0, 1.0])
    assert "1 of them were not 1" in json.loads(row(world).logs)["interrupted"]
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    done = json.loads(row(world).logs)
    assert row(world).status == "failed" and done["summary"]["verdict"] == "flaky"
    assert [g["i"] for g in done["summary"]["differing"]] == [2]


def test_the_same_answer_is_kept_even_when_a_newer_oracle_run_exists(world):
    cut_off(world, 25, after=10)
    world.bundles.insert(0, SimpleNamespace(key="brand-new"))
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    assert set(world.graded) == {"newest"} and len(world.graded) == 25


def test_a_different_answer_starts_over(world):
    cut_off(world, 25, after=10)
    world.bundles[:] = [SimpleNamespace(key="brand-new")]  # the earlier answer is gone
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    assert len(world.graded) == 35 and "resumed_from" not in json.loads(row(world).logs)


def test_a_shorter_soak_keeps_every_grade_already_made(world):
    cut_off(world, 100, after=40)
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    done = json.loads(row(world).logs)
    assert len(world.graded) == 40 and done["summary"]["done"] == done["summary"]["planned"] == 40
    assert row(world).status == "passed"


def test_a_finished_soak_run_again_starts_over(world):
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    asyncio.run(task_runner.run_verifier_soak("s1", 25))
    assert len(world.graded) == 50 and "resumed_from" not in json.loads(row(world).logs)


def test_old_or_empty_logs_are_not_treated_as_progress():
    for logs in (None, "interrupted by backend restart", '{"planned": 100}', '{"message": "x", "rewards": [1]}'):
        assert verifier_soak.unfinished(logs) is None and verifier_soak.interrupted_logs(logs) is None


def test_run_all_soaks_last_with_25_and_colours_the_result():
    # mandatory since 2026-12-19: in group 1 (no model) behind the Oracle, and with nothing else waiting for it
    assert pipeline.SOAK_RUNS == 25 and pipeline.STAGES["verifier_soak"].group == "pre_free"
    assert pipeline.STAGES["verifier_soak"].after == ("oracle",)
    assert not any("verifier_soak" in s.after for s in pipeline.STAGES.values())
    verdict = lambda status, **doc: pipeline.soak_verdict(status, json.dumps(doc))[0]
    assert verdict("passed", message="all 25", summary={"verdict": "deterministic"}) == "passed"
    assert verdict("failed", message="2 of 25", summary={"verdict": "flaky"}) == "failed"
    assert verdict("failed", message="never", summary={"verdict": "never_reproduced"}) == "amber"
    assert verdict("passed", skipped="shared verifier") == "amber"
    assert verdict("failed", interrupted="stopped after 10", summary={"verdict": "incomplete"}) == "failed"


def test_resume_carries_on_a_half_done_soak_started_from_its_card(monkeypatch, world):
    monkeypatch.setattr(api, "SessionLocal", world.factory)
    monkeypatch.setattr(api, "_POLL_SEC", 0)
    cut_off(world, 100, after=10)
    started: list[str] = []

    async def start(db, sid, key, options):
        started.append(key)
        await task_runner.run_verifier_soak(sid, pipeline.SOAK_RUNS)

    monkeypatch.setattr(api, "start_stage", start)
    real = api.card_verdict
    monkeypatch.setattr(api, "card_verdict",
                        lambda db, sid, key, schema=None: real(db, sid, key, schema) if key == "verifier_soak"
                        else (pipeline.PASSED, None))
    with world.factory() as db:
        api._save(db, "s1", pipeline.new_state(dict(pipeline.DEFAULT_OPTIONS)))
    asyncio.run(api.run_pipeline("s1", resume=True))
    assert started == ["verifier_soak"] and len(world.graded) == 25
    with world.factory() as db:
        assert pipeline.read_state(api._row(db, "s1").logs)["state"] == "done"


def test_a_row_queued_but_never_started_is_dropped_on_restart_not_shown_as_failed(world):
    with world.factory() as db:
        db.add(Run(submission_id="s1", kind="nop", run_index=0, status="pending"))
        db.add(Run(submission_id="s1", kind="oracle", run_index=0, status="running",
                   started_at=datetime.now(UTC)))
        db.commit()
    task_runner.reset_stuck_rows()
    with world.factory() as db:
        assert db.query(Run).filter_by(kind="nop").count() == 0  # reads "not run"
        assert db.query(Run).filter_by(kind="oracle").one().status == "failed"  # it did start: interrupted

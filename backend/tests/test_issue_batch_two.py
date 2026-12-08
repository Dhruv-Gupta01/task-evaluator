"""Five fixes from the second issue list (Kartik's billing backfill, Vishal's transit fare planner), 2026-12-08."""
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Run, Submission
from app.routers import pipeline as api
from app.services import ai_detection, pipeline, reward_kit_checks, task_runner, variant_probe
from app.services.tier0 import runner
from app.services.tier0.probes import generic
from app.services.tier1 import loop as l1
from app.services.tier2 import loop as l2

# ---- 5: attempts that never ran -----------------------------------------------------------------

DEAD = {"reward": None, "note": "OSError: [Errno 28] No space left on device"}


def tier2(outcomes):
    queue = list(outcomes)

    async def run_attempt(task_dir, index):
        return queue.pop(0)

    async def classify(o):
        return None

    return asyncio.run(l2.run(Path("."), l2.Hooks(run_attempt, classify), l2.Limits()))


def tier1(tmp_path, outcomes):
    queue = list(outcomes)

    async def run_attempt(task, mem, index):
        return queue.pop(0)

    async def classify(o, mem):
        return None

    async def never(*a):
        raise AssertionError("no fix without a hit")

    hooks = l1.Hooks(run_attempt, classify, never, lambda *a: None, never)
    return asyncio.run(l1.run(tmp_path, tmp_path / "scratch", hooks, l1.Limits()))


def test_a_full_disk_is_not_tested_never_robust(tmp_path):
    for out in (tier2([DEAD] * 3), tier1(tmp_path, [DEAD] * 3)):
        assert out["status"] == "inconclusive" and len(out["attempts"]) == 3
        assert out["reason"].startswith("not tested") and "No space left" in out["reason"]
        assert pipeline.tier_loop_verdict(json.dumps(out))[0] == "amber"


def test_real_attempts_still_end_robust_around_dead_ones(tmp_path):
    miss = {"reward": 0.0, "tool_calls": 10}
    for out in (tier2([miss, DEAD, miss, DEAD, miss]), tier1(tmp_path, [miss, DEAD, miss, DEAD, miss])):
        assert out["status"] == "robust" and len(out["attempts"]) == 5


def test_graded_zero_after_an_error_before_any_action_never_ran():
    def outcome(reward, tool_calls, error=None):
        report = {"error_policy": {"exception_type": error}} if error else {}
        return SimpleNamespace(reward=reward, tool_calls=tool_calls, report=report)

    assert "BadRequestError" in task_runner._never_ran(outcome(0.0, 0, "BadRequestError"))  # out of credit
    assert task_runner._never_ran(outcome(0.0, 0)) is None            # chose to do nothing: still an attempt
    assert task_runner._never_ran(outcome(0.0, 12, "AgentTimeoutError")) is None  # it did act
    assert task_runner._never_ran(outcome(1.0, 0, "BadRequestError")) is None     # a 1 is never thrown away
    out = tier2([{"reward": 0.0, "tool_calls": 0, "never_ran": True}] * 3)
    assert out["status"] == "inconclusive" and out["counts"]["attempted"] == 0 and out["counts"]["held_rate"] is None


# ---- 2: AI Detection that checked nothing --------------------------------------------------------

FORBIDDEN = json.dumps({"skipped": True, "output": "Warning: GPTZero API error for instruction.md: HTTP Error 403: Forbidden\nAI detection skipped due to API error\n"})


def card(tmp_path, logs):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(tmp_path)))
    db.add(Run(submission_id="s1", kind="ai_detection", run_index=0, status="passed", logs=logs))
    db.commit()
    return db


def test_a_skipped_detector_is_amber_with_the_reason(tmp_path):
    assert ai_detection.skip_reason(FORBIDDEN) == "not checked: GPTZero API error for instruction.md: HTTP Error 403: Forbidden"
    db = card(tmp_path, FORBIDDEN)
    assert api.card_verdict(db, "s1", "ai_detection") == ("amber", ai_detection.skip_reason(FORBIDDEN))
    assert "ai_detection" in api._amber(db, "s1")


def test_a_real_pass_stays_green(tmp_path):
    ok = json.dumps({"skipped": False, "output": "AI detection check passed"})
    assert ai_detection.skip_reason(ok) is None
    assert api.card_verdict(card(tmp_path, ok), "s1", "ai_detection") == ("passed", None)


# ---- 1: G36 ---------------------------------------------------------------------------------------

def g36(reward, called=""):
    probe = next(p for p in generic.PROBES if p.pid == "G36")
    run = SimpleNamespace(reward=reward, agent_stdout="RESULT oracle_artifacts:1\nRESULT planted:1\n", verifier_exit=0,
                          timed_out=False, notes=[], artifacts={}, diagnostics={generic.G36_MARKER: called}, env_runs=[])
    return runner.judge(probe, run, SimpleNamespace(root=None))[0]


def test_g36_counts_only_when_a_replaced_function_was_called():
    assert g36(1.0) == "not_applicable"      # run as a script: the replacement came too late
    assert g36(1.0, "add\n") == "exploited"
    assert g36(0.0, "add\n") == "held"
    assert g36(0.0) == "held"


# ---- 3: the Reward Kit message -------------------------------------------------------------------

def test_the_reward_kit_failure_no_longer_says_it_blocks_nothing(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test.sh").write_text("pytest\n")
    found = []
    report = SimpleNamespace(add=lambda name, severity, message: found.append((name, severity, message)))
    reward_kit_checks.check_reward_kit(tmp_path, report)
    message = next(m for n, s, m in found if n == "reward_kit_not_used" and s == "fail")
    assert "blocks nothing" not in message and "Run all checks" in message


# ---- 4: the probes read the spec files -------------------------------------------------------------

def test_variant_and_weak_probes_see_and_may_quote_the_spec_file(tmp_path, monkeypatch):
    (tmp_path / "environment").mkdir()
    (tmp_path / "solution").mkdir()
    (tmp_path / "instruction.md").write_text("Plan the fares. Follow environment/planner_spec.md.\n")
    (tmp_path / "environment" / "planner_spec.md").write_text("Section 7: a transfer within 90 minutes is free.\n")
    (tmp_path / "solution" / "solve.sh").write_text("echo 90\n")
    sent = []

    class Client:
        async def complete(self, messages, tools):
            sent.append(messages[-1].content)
            edit = [{"file": "solution/solve.sh", "find": "90", "replace": "60"}]
            return SimpleNamespace(text=json.dumps({"variants": [
                {"description": "spec rule", "instruction_quote": "a transfer within 90 minutes is free", "edits": edit},
                {"description": "made up", "instruction_quote": "children ride free", "edits": edit},
            ]}))

    monkeypatch.setattr(variant_probe, "get_llm_client", Client)
    for mode in ("valid", "broken"):
        out = asyncio.run(variant_probe.propose_variants(tmp_path, mode))
        assert [v["description"] for v in out["variants"]] == ["spec rule"]
        assert [d["description"] for d in out["dropped"]] == ["made up"]
    assert all("planner_spec.md" in text and "transfer within 90 minutes" in text for text in sent)

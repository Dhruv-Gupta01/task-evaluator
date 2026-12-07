"""Second opinion on a failed Weak Answer Probe: the grader's reward of 1 stands; only the claim that the change
breaks a stated rule is asked again, and a verdict without a real quote never clears a finding."""
import asyncio
import json

import pytest
from fastapi import HTTPException

from app.routers import submissions as router
from app.services import second_opinion, task_runner
from tests.test_second_opinion import put, schema, use_client, world  # noqa: F401 (fixture)

SLIP = {"status": "slipped_through", "reward": 1.0, "description": "no re-queue on a failed write",
        "instruction_quote": "messages reach a client", "edits": [{"file": "solution/solve.sh", "find": "a", "replace": "b"}]}
LOGS = json.dumps({"variants": [{"status": "caught", "description": "x"}, SLIP]})
DOCS = "After a **dropped connection** anything in flight may be lost. Every message `queued` reaches the client."


@pytest.fixture
def probe(world, monkeypatch):  # noqa: F811
    (world.root / "environment" / "protocol.md").write_text(DOCS)
    monkeypatch.setattr(router.settings, "anthropic_api_key", "k")
    put(world, "weak_probe", "failed", LOGS)
    return world


def ask(monkeypatch, reviews):
    client = use_client(monkeypatch, [json.dumps({"reviews": reviews})])
    asyncio.run(task_runner.run_weak_probe_second_opinion("s1", "claude-sonnet-5-5", None))
    return client


def test_allowed_with_a_real_quote_clears_the_finding(probe, monkeypatch):
    client = ask(monkeypatch, [{"index": 0, "verdict": "allowed",
                                "quote": "After a dropped connection anything in flight may be lost.", "reason": "r"}])
    w = schema(probe).weak_probe
    assert (w.status, w.first_status, w.decided_by) == ("passed", "failed", "claude-sonnet-5-5")
    assert w.logs == LOGS  # the probe's own record, with the reward of 1, is untouched
    assert w.second_opinion["allowed"] == 1 and w.second_opinion["reviews"][0]["verdict"] == "allowed"
    asked = client.calls[0][1].content
    assert "no re-queue on a failed write" in asked and "=== AGENT-VISIBLE: environment/" in asked
    assert '"claimed_effect": "x"' not in asked  # a caught variant is not asked about


def test_a_confirmed_violation_keeps_the_stage_failed(probe, monkeypatch):
    ask(monkeypatch, [{"index": 0, "verdict": "violation", "quote": "Every message queued reaches the client.", "reason": "r"}])
    w = schema(probe).weak_probe
    assert w.status == "failed" and w.decided_by == "claude-sonnet-5-5" and w.second_opinion["violations"] == 1


@pytest.mark.parametrize("review", [
    [{"index": 0, "verdict": "allowed", "quote": "Anything goes here.", "reason": "r"}],  # invented quote
    [{"index": 0, "verdict": "allowed", "quote": "", "reason": "r"}],
    [{"index": 5, "verdict": "allowed", "quote": "anything in flight may be lost", "reason": "r"}],  # wrong index
    [],
])
def test_without_a_real_quote_or_a_verdict_nothing_is_cleared(probe, monkeypatch, review):
    ask(monkeypatch, review)
    w = schema(probe).weak_probe
    assert w.status == "failed" and w.second_opinion["unclear"] == 1 and w.second_opinion["allowed"] == 0


def test_every_slipped_change_must_be_allowed(probe, monkeypatch):
    put(probe, "weak_probe", "failed", json.dumps({"variants": [SLIP, {**SLIP, "description": "second"}]}))
    ask(monkeypatch, [{"index": 0, "verdict": "allowed", "quote": "anything in flight may be lost", "reason": "r"}])
    w = schema(probe).weak_probe
    assert w.status == "failed" and (w.second_opinion["allowed"], w.second_opinion["unclear"]) == (1, 1)


def test_the_endpoint_needs_a_failed_probe_with_a_slip(probe, monkeypatch):
    put(probe, "weak_probe", "failed", json.dumps({"error": "boom", "variants": []}))
    with probe.factory() as db, pytest.raises(HTTPException) as e:
        asyncio.run(router.trigger_weak_probe_second_opinion("s1", None, db))
    assert "nothing to ask about" in e.value.detail
    put(probe, "weak_probe", "passed", LOGS)
    with probe.factory() as db, pytest.raises(HTTPException):
        asyncio.run(router.trigger_weak_probe_second_opinion("s1", None, db))


def test_status_rules():
    assert second_opinion.weak_status([{"verdict": "allowed"}]) == ("passed", 1, 0, 0)
    assert second_opinion.weak_status([]) == ("failed", 0, 0, 0)
    assert second_opinion.weak_status([{"verdict": "allowed"}, {"verdict": "unclear"}])[0] == "failed"

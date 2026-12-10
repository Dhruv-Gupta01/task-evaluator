"""Regrade refuses saved trials that ran a different major [task] version (upstream Terminal-Bench's
rule, 16bb329): a major bump changes what the agent sees, so those trials need new agent runs.
Minor and patch bumps, a missing or malformed version, and a re-score of the same upload go ahead."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services import task_runner, versioning
from tests._fixtures import make_task
from tests.test_regrade_classifier import client, stage_doc, world  # noqa: F401  (fixtures)


def _upload(tmp_path, ident: str, version: str | None):
    root = tmp_path / ident
    make_task(root, version=version or "1.0.0")
    if version is None:  # make_task always writes one; take it out
        toml = root / "task.toml"
        toml.write_text("\n".join(l for l in toml.read_text().splitlines() if not l.startswith("version")) + "\n")
    return SimpleNamespace(id=ident, extracted_path=str(root))


@pytest.mark.parametrize("old,new,refused", [
    ("4.0.0", "10.0.0", True),
    ("3.1.0", "4.0.0", True),
    ("10.0.0", "10.1.0", False),   # minor: the grader changed, the agent saw the same task
    ("1.1.0", "1.1.0", False),
    ("1.2.3", "1.2.4", False),     # patch
    (None, "2.0.0", False),        # no version on one side: regraded, as upstream does
    ("2.0", "3.0.0", False),       # not X.Y.Z
])
def test_major_version_rule(tmp_path, old, new, refused):
    reason = task_runner.regrade_version_skip(_upload(tmp_path, "old", old), _upload(tmp_path, "new", new))
    assert (reason is not None) == refused
    if refused:
        assert old in reason and new in reason and "Run Agent Trials" in reason


def test_the_same_upload_and_no_source_are_never_refused(tmp_path):
    sub = _upload(tmp_path, "s", "2.0.0")
    assert task_runner.regrade_version_skip(sub, sub) is None
    assert task_runner.regrade_version_skip(None, sub) is None


def test_major_helper():
    assert versioning.major("10.1.0") == 10
    assert versioning.major("1.0") is None and versioning.major(None) is None


def test_the_endpoint_refuses_a_different_major_version(client, tmp_path, monkeypatch):  # noqa: F811
    c, seen, _ = client
    old = _upload(tmp_path, "older", "3.1.0")
    (tmp_path / "new" / "task.toml").write_text(
        (tmp_path / "new" / "task.toml").read_text().replace('version = "1.0.0"', 'version = "4.0.0"'))
    monkeypatch.setattr(task_runner, "regrade_sources", lambda db, sub, kind, source: (old, [tmp_path / "job"]))
    r = c.post("/submissions/s1/regrade")
    assert r.status_code == 400 and "3.1.0" in r.json()["detail"] and "4.0.0" in r.json()["detail"]
    assert "args" not in seen  # nothing was queued


def test_the_endpoint_allows_a_minor_bump(client, tmp_path, monkeypatch):  # noqa: F811
    c, seen, _ = client
    old = _upload(tmp_path, "older", "1.0.0")
    (tmp_path / "new" / "task.toml").write_text(
        (tmp_path / "new" / "task.toml").read_text().replace('version = "1.0.0"', 'version = "1.1.0"'))
    monkeypatch.setattr(task_runner, "regrade_sources", lambda db, sub, kind, source: (old, [tmp_path / "job"]))
    assert c.post("/submissions/s1/regrade").status_code == 202 and seen["args"][2] == "previous"


def test_the_result_records_both_versions(world):  # noqa: F811
    asyncio.run(task_runner.run_regrade("s1", "agent", "previous"))
    doc = stage_doc(world)
    assert doc["versions"] == {"source": "1.0.0", "current": "1.0.0"}

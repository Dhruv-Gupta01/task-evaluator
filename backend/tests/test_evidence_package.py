"""The "Download evidence" zip: every stage's full result, the summary and the raw run logs, with secrets and
host usernames removed. Raw logs are written by agents and graders, so a link is never followed."""

import io
import json
import zipfile
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Run, Submission
from app.services import evidence_package

KEY = "sk-ant-api03-" + "A1b2C3d4" * 6


@pytest.fixture
def folder(tmp_path):
    sub = tmp_path / "submissions" / "s1"
    trial = sub / "runs" / "agent" / "harbor" / "agent-job1" / "t__a"
    (trial / "agent").mkdir(parents=True)
    (trial / "verifier").mkdir()
    (trial / "artifacts").mkdir()
    (trial / "agent" / "trajectory.json").write_text(json.dumps({"steps": [{"message": f"key {KEY}"}]}))
    (trial / "trial.log").write_text("ran in /Users/someone/work\n")
    (trial / "verifier" / "ctrf.json").write_text("{}")
    (trial / "artifacts" / "result.json").write_text("agent output")
    (trial / "recovered.tar.gz").write_bytes(b"\0" * 10)
    (sub / "tier1").mkdir()
    (sub / "tier1" / "hardened.diff").write_text("+ line\n")
    (tmp_path / "host-secret").write_text("TOP SECRET HOST FILE")
    (trial / "verifier" / "reward.txt").symlink_to(tmp_path / "host-secret")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "trial.log").write_text("TOP SECRET HOST FILE")
    (trial / "linked-dir").symlink_to(outside, target_is_directory=True)
    return sub


def _open(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n).decode() for n in z.namelist()}


BUNDLE = {"submission_id": "s1", "summary_markdown": "# t summary\n"}
BASE = "raw-logs/runs/agent/harbor/agent-job1/t__a"


def test_the_zip_holds_the_summary_the_bundle_and_the_raw_logs(folder):
    files = _open(evidence_package.build_zip(folder, BUNDLE))
    assert files["summary.md"] == "# t summary\n"
    assert json.loads(files["evidence.json"])["submission_id"] == "s1"
    assert {f"{BASE}/agent/trajectory.json", f"{BASE}/trial.log", f"{BASE}/verifier/ctrf.json",
            "raw-logs/tier1/hardened.diff"} <= set(files)


def test_artifacts_and_other_files_are_left_out(folder):
    names = set(_open(evidence_package.build_zip(folder, BUNDLE)))
    assert not any("artifacts" in n or n.endswith(".tar.gz") for n in names)


def test_links_are_never_followed(folder):
    files = _open(evidence_package.build_zip(folder, BUNDLE))
    assert not any("TOP SECRET" in text for text in files.values())


def test_keys_and_usernames_are_removed_from_the_logs(folder):
    files = _open(evidence_package.build_zip(folder, BUNDLE))
    assert not any(KEY in text or "/Users/someone/" in text for text in files.values())
    assert "<redacted" in files[f"{BASE}/trial.log"]


def test_a_file_over_the_size_limit_is_listed_not_cut(folder, monkeypatch):
    monkeypatch.setattr(evidence_package, "MAX_FILE_BYTES", 5)
    files = _open(evidence_package.build_zip(folder, BUNDLE))
    assert f"{BASE}/trial.log" not in files
    assert "runs/agent/harbor/agent-job1/t__a/trial.log" in files["not-included.txt"]


def test_the_endpoints_carry_every_stage(folder, monkeypatch):
    from app.routers import submissions as router

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    monkeypatch.setattr(router.settings, "storage_dir", folder.parents[1])
    db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x"))
    db.add(Run(submission_id="s1", kind="sufficiency", run_index=0, status="failed",
               logs=json.dumps({"passed": False, "logs": "THE GAP"})))
    db.commit()

    bundle = json.loads(router.get_evidence_bundle("s1", db).body)
    for stage in ("sufficiency", "nop", "agent_trials", "failure_analysis", "review_report", "ai_detection"):
        assert stage in bundle["all_stages"], stage
    assert "THE GAP" in json.dumps(bundle["all_stages"]["sufficiency"])

    res = router.get_evidence_zip("s1", db)
    assert res.media_type == "application/zip" and "s1-evidence.zip" in res.headers["content-disposition"]
    files = _open(res.body)
    assert "THE GAP" in files["evidence.json"] and f"{BASE}/trial.log" in files

"""AI-judged tasks are not accepted (services/ai_judge.py): detected by plain code, then blocked with no approval
and no override."""
from pathlib import Path

import pytest

from app.services import ai_judge, pipeline

JUDGE_TOML = '[judge]\njudge = "anthropic/claude-haiku-5-5"\n\n[[criterion]]\nname = "a"\ndescription = "d"\n'
TASK_TOML = '[verifier]\ntimeout_sec = 600\nenvironment_mode = "separate"\n[agent]\ntimeout_sec = 300\n[environment]\nnetwork_mode = "public"\n'


def make(root: Path, judge=True, separate=True, code=False) -> Path:
    for d in ("tests", "solution", "environment"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "task.toml").write_text(TASK_TOML if separate else TASK_TOML.replace('"separate"', '"shared"'))
    (root / "README.md").write_text("A model judges this because wording varies.")
    if judge:
        (root / "tests" / "judge.toml").write_text(JUDGE_TOML)
    if code:
        (root / "tests" / "checks.py").write_text("import rewardkit as rk\n@rk.criterion\ndef x(w):\n    return True\n")
    return root


def test_detection(tmp_path):
    found = ai_judge.detect(make(tmp_path / "a"))
    assert found["judged"] and not found["code_checks"] and found["models"] == ["anthropic/claude-haiku-5-5"]
    assert ai_judge.detect(make(tmp_path / "b", code=True))["code_checks"]
    assert not ai_judge.detect(make(tmp_path / "c", judge=False, code=True))["judged"]
    direct = make(tmp_path / "d", judge=False)
    (direct / "tests" / "grade.py").write_text("from anthropic import Anthropic\n")
    assert ai_judge.detect(direct)["direct_calls"]


def test_the_static_check_fails_a_judged_task(tmp_path):
    found = ai_judge.static_findings(make(tmp_path / "a"))
    assert [(n, sev) for n, sev, _ in found] == [("ai_judge_task", "fail")] and "not accepted" in found[0][2]
    assert ai_judge.static_findings(make(tmp_path / "b", judge=False)) == []


def keys(options):
    return [k for _, ks in pipeline.included(options) for k in ks]


# ---- the block ---------------------------------------------------------------------------------

import asyncio
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Submission
from app.routers import pipeline as pipeline_api
from app.routers import submissions as router


@pytest.fixture
def world(tmp_path):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    root = make(tmp_path / "task")
    with sessionmaker(bind=engine)() as db:
        db.add(Submission(id="s1", task_name="t", uploaded_at=datetime.now(UTC), zip_path="x", extracted_path=str(root)))
        db.commit()
        yield db, root


def blocked(db):
    try:
        router._require_grader_isolation("s1", db)
    except HTTPException as error:
        return error.status_code == 409 and "not accepted" in error.detail
    return False


def show(db):
    db.expire_all()
    return router.submission_service._ai_judge_review_result(db.get(Submission, "s1"))


def test_a_judged_task_is_blocked_and_there_is_no_way_to_approve_it(world):
    db, _ = world
    assert blocked(db) and show(db).status == "failed"
    assert router.scan_for_ai_judge("s1", db)["status"] == "failed" and blocked(db)  # clicking changes nothing
    assert pipeline_api.card_verdict(db, "s1", "ai_judge_review")[0] == "failed"
    assert not [r for r in router.router.routes if "ai-judge-decision" in r.path]


def test_a_code_graded_task_passes_once_checked_and_is_never_blocked(world):
    db, root = world
    (root / "tests" / "judge.toml").unlink()
    assert (show(db).status, show(db).checked) == ("not-run", False) and not blocked(db)
    assert router.scan_for_ai_judge("s1", db)["status"] == "passed"
    assert (show(db).status, show(db).judged) == ("passed", False)


def test_run_all_stops_there_and_continue_anyway_cannot_pass_it(world):
    db, _ = world
    options = pipeline.for_judged_task(pipeline.DEFAULT_OPTIONS, judged=True)
    assert keys(options).index("ai_judge_review") < keys(options).index("oracle")
    assert "ai_judge_review" not in keys(pipeline.for_judged_task(pipeline.DEFAULT_OPTIONS, judged=False))
    doc = pipeline.new_state(options)
    doc["state"], doc["stop"] = "stopped", {"stages": ["ai_judge_review"], "reasons": {}}
    pipeline_api._save(db, "s1", doc, "failed")
    with pytest.raises(HTTPException) as e:
        asyncio.run(pipeline_api.continue_pipeline("s1", "me", "please", db))
    assert "cannot be continued past" in e.value.detail


@pytest.mark.parametrize("name,text", [
    ("grade.py", 'import requests\nrequests.post("https://api.anthropic.com/v1/messages", json={})\n'),
    ("grade.py", 'URL = "https://openrouter.ai/api/v1/chat/completions"\n'),
    ("grade.js", 'const OpenAI = require("openai");\n'),
    ("grade.mjs", 'import Anthropic from "@anthropic-ai/sdk";\n'),
    ("grade.ts", 'await fetch("https://api.openai.com/v1/chat/completions");\n'),
    ("grade.go", 'url := "https://generativelanguage.googleapis.com/v1beta"\n'),
    ("grade.sh", 'curl https://api.groq.com/openai/v1/chat/completions\n'),
])
def test_a_grader_calling_a_model_any_of_these_ways_is_caught(tmp_path, name, text):
    root = make(tmp_path, judge=False)
    (root / "tests" / name).write_text(text)
    found = ai_judge.detect(root)
    assert found["judged"] and found["files"] == [f"tests/{name}"] and found["direct_calls"]


@pytest.mark.parametrize("name,text", [
    ("grade.js", 'const assert = require("assert"); // opens the notes app\nimport x from "./openai-helpers.js";\n'),
    ("grade.py", 'def test_open():\n    assert open("a").read() == "api reference"\n'),
    ("testdata.json", '{"url": "https://api.openai.com/v1"}'),
])
def test_ordinary_graders_and_data_files_are_not_flagged(tmp_path, name, text):
    root = make(tmp_path, judge=False)
    (root / "tests" / name).write_text(text)
    assert not ai_judge.is_judged(root)


def test_third_party_code_under_tests_is_not_read(tmp_path):
    root = make(tmp_path, judge=False)
    (root / "tests" / "node_modules" / "x").mkdir(parents=True)
    (root / "tests" / "node_modules" / "x" / "index.js").write_text('require("openai")\n')
    assert not ai_judge.is_judged(root)

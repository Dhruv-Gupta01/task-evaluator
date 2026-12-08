import json
import os
import time

from app.services import live_logs


def _trial(sub, job="agent-1a2b", trial="task__AbC123", steps=None, result=None):
    root = sub / "runs" / "agent" / "harbor" / job / trial
    (root / "agent").mkdir(parents=True)
    (root / "verifier").mkdir()
    (root / "trial.log").write_text("starting\nagent running\n")
    (root / "verifier" / "test-stdout.txt").write_text("1 passed\n")
    (root / "agent" / "terminus_2.pane").write_text("\x1b[?2004hagent@x:/app$ ls\r\nfile.txt\n")
    steps = steps or [
        {"source": "user", "message": "do the task"},
        {"source": "agent", "message": "looking", "tool_calls": [{"arguments": {"keystrokes": "ls -la\n"}}]},
        {"source": "agent", "message": "", "tool_calls": [{"arguments": {"keystrokes": "pytest -x\ncat out\n"}}, {"arguments": {}}]},
    ]
    (root / "agent" / "trajectory.json").write_text(
        json.dumps({"steps": steps, "final_metrics": {"total_cost_usd": 0.42}})
    )
    if result is not None:
        (root / "result.json").write_text(json.dumps(result))
    (sub / "runs" / "agent" / "harbor" / f"{job}.out").write_text("harbor says hi\n")
    return root


def test_sources_and_trial_line(tmp_path):
    root = _trial(tmp_path)
    (root / "artifacts").mkdir()
    (root / "artifacts" / "trial.log").write_text("agent-written, never listed")
    got = live_logs.sources(tmp_path, "agent_trials")
    paths = {s["path"] for s in got["sources"]}
    assert "runs/agent/harbor/agent-1a2b/task__AbC123/agent/trajectory.json" in paths
    assert "runs/agent/harbor/agent-1a2b.out" in paths
    assert not any("artifacts" in p for p in paths)
    labels = {s["label"] for s in got["sources"]}
    assert "agent-1a2b · AbC123 · Agent steps" in labels
    [trial] = got["trials"]
    assert trial["turns"] == 2 and trial["cost_usd"] == 0.42
    assert trial["last_command"] == "pytest -x"
    assert trial["finished"] is False and trial["reward"] is None


def test_finished_trial_reward(tmp_path):
    _trial(tmp_path, result={"finished_at": "x", "verifier_result": {"rewards": {"reward": 1.0}}})
    [trial] = live_logs.sources(tmp_path, "agent_trials")["trials"]
    assert trial["finished"] is True and trial["reward"] == 1.0


def test_since_leaves_out_older_runs(tmp_path):
    root = _trial(tmp_path)
    old = time.time() - 3600
    for path in root.rglob("*"):
        os.utime(path, (old, old))
    os.utime(tmp_path / "runs/agent/harbor/agent-1a2b.out", (old, old))
    got = live_logs.sources(tmp_path, "agent_trials", since=time.time() - 10)
    assert got["sources"] == [] and got["trials"] == []


def test_build_log_belongs_to_its_stage(tmp_path):
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "build.log").write_text("#1 load\n")
    (tmp_path / "live" / "fresh-build.log").write_text("#1 pull\n")
    assert [s["path"] for s in live_logs.sources(tmp_path, "build")["sources"]] == ["live/build.log"]
    assert [s["path"] for s in live_logs.sources(tmp_path, "fresh_build")["sources"]] == ["live/fresh-build.log"]
    assert live_logs.sources(tmp_path, "static_checks")["sources"] == []


def test_append_reads_from_offset_and_holds_a_half_line(tmp_path):
    (tmp_path / "live").mkdir()
    log = tmp_path / "live" / "build.log"
    log.write_text("one\ntwo\nthr")
    first = live_logs.read(tmp_path, "live/build.log")
    assert first["text"] == "one\ntwo\n" and first["offset"] == 8
    with open(log, "a") as fh:
        fh.write("ee\nfour\n")
    second = live_logs.read(tmp_path, "live/build.log", first["offset"])
    assert second["text"] == "three\nfour\n"
    # A file rewritten shorter (a new build) starts again from the top.
    log.write_text("new\n")
    assert live_logs.read(tmp_path, "live/build.log", second["offset"])["text"] == "new\n"


def test_long_file_shows_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(live_logs, "CHUNK", 100)
    (tmp_path / "live").mkdir()
    log = tmp_path / "live" / "build.log"
    log.write_text("".join(f"line {i}\n" for i in range(100)))
    got = live_logs.read(tmp_path, "live/build.log")
    assert got["skipped"] > 0 and got["text"].startswith("line ") and got["text"].endswith("line 99\n")
    assert got["offset"] == log.stat().st_size


def test_snapshots_render_steps_and_strip_terminal_codes(tmp_path):
    _trial(tmp_path)
    base = "runs/agent/harbor/agent-1a2b/task__AbC123/agent/"
    steps = live_logs.read(tmp_path, base + "trajectory.json")
    assert steps["mode"] == "snapshot" and "pytest -x" in steps["text"]
    pane = live_logs.read(tmp_path, base + "terminus_2.pane")
    assert "\x1b" not in pane["text"] and "agent@x:/app$ ls" in pane["text"]


def test_keys_are_redacted(tmp_path):
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "build.log").write_text("key sk-ant-api03-" + "a" * 40 + "\n")
    assert "sk-ant-api03" not in live_logs.read(tmp_path, "live/build.log")["text"]


def test_paths_that_are_refused(tmp_path):
    root = _trial(tmp_path)
    (root / "artifacts").mkdir()
    (root / "artifacts" / "trial.log").write_text("x\n")
    (tmp_path / "extracted").mkdir()
    (tmp_path / "extracted" / "job.log").write_text("x\n")
    outside = tmp_path.parent / "outside.log"
    outside.write_text("secret\n")
    (tmp_path / "runs" / "agent" / "link").symlink_to(root)
    (root / "evil.log").symlink_to(outside)
    for rel in [
        "../outside.log",
        str(outside),
        "runs/agent/harbor/agent-1a2b/task__AbC123/artifacts/trial.log",
        "extracted/job.log",
        "runs/agent/link/trial.log",
        "runs/agent/harbor/agent-1a2b/task__AbC123/evil.log",
        "runs/agent/harbor/agent-1a2b/task__AbC123/result.json",
        "raw.zip",
        "",
    ]:
        assert live_logs.read(tmp_path, rel) is None, rel

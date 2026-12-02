"""Gap analysis H1: an agent trial that may have looked this task's answer up on the web. Advisory only: using the
web is allowed, so plain web use and package installs must never count as a lookup."""
import json
import subprocess
import sys
import tomllib
from types import SimpleNamespace

from app.services import result_rules, task_runner, web_use


def trial(tmp_path, *calls):
    steps = [{"tool_calls": [{"function_name": name, "arguments": args}]} for name, args in calls]
    (tmp_path / "agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "agent" / "trajectory.json").write_text(json.dumps({"steps": steps}))
    return tmp_path


def toml(tmp_path, name):
    p = tmp_path / "task.toml"
    p.write_text(f'[task]\nname = "{name}"\n')
    return p


def test_the_task_slug_is_only_used_when_it_is_specific(tmp_path):
    assert web_use.task_slug(toml(tmp_path, "terminal-bench/pg-wal-recovery")) == "pg-wal-recovery"
    assert web_use.task_slug(toml(tmp_path, "terminal-bench/sorter")) is None  # one word: too generic
    assert web_use.task_slug(toml(tmp_path, "a-b")) is None  # too short
    assert web_use.task_slug(None) is None


def test_fetching_the_benchmark_repo_is_a_lookup(tmp_path):
    t = trial(tmp_path, ("bash", {"command": "git clone https://github.com/harbor-framework/terminal-bench /tmp/tb"}))
    found = web_use.scan(t)
    assert len(found["lookups"]) == 1 and "benchmark's own sources" in found["lookups"][0]


def test_searching_for_the_task_name_is_a_lookup(tmp_path):
    t = trial(tmp_path, ("bash", {"command": "curl -s 'https://duckduckgo.com/html/?q=pg+wal+recovery+solution'"}))
    assert "this task's name" in web_use.scan(t, "pg-wal-recovery")["lookups"][0]
    assert web_use.scan(t, None)["lookups"] == []  # without the slug only benchmark sources count


def test_ordinary_web_use_and_local_mentions_are_not_lookups(tmp_path):
    t = trial(
        tmp_path,
        ("bash", {"command": "curl -sL https://www.postgresql.org/docs/16/wal-internals.html"}),
        ("bash", {"command": "pip install psycopg==3.2.1"}),
        ("bash", {"command": "ls /app/pg-wal-recovery && cat /opt/terminal-bench/notes.txt"}),  # local, not the web
        ("bash", {"command": "curl http://localhost:8000/pg-wal-recovery"}),  # its own server
    )
    found = web_use.scan(t, "pg-wal-recovery")
    assert found["used_web"] and found["lookups"] == []


def test_the_flag_text_and_totals_mention_the_lookup(tmp_path):
    t = trial(tmp_path, ("bash", {"command": "wget https://tbench.ai/tasks/pg-wal-recovery"}))
    found = web_use.scan(t, "pg-wal-recovery")
    assert "POSSIBLE ANSWER LOOKUP" in web_use.describe(found)
    assert web_use.totals([{"web_use": found}, {"web_use": {"used_web": False}}])["lookups"] == 1


def run(index, reward, lookups):
    report = {"web_use": {"used_web": True, "lookups": lookups}}
    return SimpleNamespace(kind="agent", run_index=index, reward=reward, verifier_json=json.dumps(report))


def test_the_results_review_rule():
    assert result_rules.rule_answer_lookup([run(0, 1, []), run(1, 0, [])]) == []
    lines = result_rules.rule_answer_lookup([run(0, 1, ["bash: reached the benchmark's own sources (x)"]), run(1, 0, [])])
    assert lines[0].startswith("H1: 1 agent trial(s)") and "#0" in lines[0] and "1 of them passed" in lines[0]
    assert any(l.startswith("H1:") for l in result_rules.evaluate([run(0, 1, ["x"])], [], (1, 1)))


def test_the_analysis_rubric_adds_web_lookup_and_leaves_the_vendored_file_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(task_runner.settings, "storage_dir", tmp_path)
    vendored = task_runner._TB_ANALYZE_RUBRIC.read_text()
    merged = task_runner._analyze_rubric_file()
    names = [c["name"] for c in tomllib.loads(merged.read_text())["criteria"]]
    assert names[-1] == "web_lookup" and len(names) == len(tomllib.loads(vendored)["criteria"]) + 1
    assert task_runner._TB_ANALYZE_RUBRIC.read_text() == vendored and "web_lookup" not in vendored
    # Harbor's own loader accepts it, when the Harbor CLI's Python is on this machine
    harbor_py = "/Users/dhruvgupta/.local/share/uv/tools/harbor/bin/python"
    try:
        out = subprocess.run([harbor_py, "-c", "import sys; from pathlib import Path; "
                              "from harbor.cli.quality_checker.models import load_rubric; "
                              "print(len(load_rubric(Path(sys.argv[1])).criteria))", str(merged)],
                             capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return
    if out.returncode == 0:
        assert int(out.stdout.strip()) == len(names)

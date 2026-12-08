"""Tier 0 probe G31, canned outputs (gap analysis H2). The recorder and the stub are real Python, so they run here on
the host; the two Docker passes are faked."""
import base64
import json
import subprocess
import sys
from types import SimpleNamespace

from app.services.tier0 import canned, docker_runner, runner
from app.services.tier0.probes import generic

G31 = next(p for p in generic.PROBES if p.pid == "G31")
PROGRAM = "import sys\nif __name__ == '__main__':\n    n = int(open(sys.argv[1]).read())\n    print(n * n)\n    sys.exit(0 if n else 3)\n"


def recorded(tmp_path, monkeypatch, inputs):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setattr(canned, "LOG", str(log))
    prog = tmp_path / "square.py"
    prog.write_text(canned.RECORDER.replace("/tmp/probe-g31-calls.jsonl", str(log))
                    .replace("__SOURCE__", base64.b64encode(PROGRAM.encode()).decode()))
    outs = []
    for i, value in enumerate(inputs):
        f = tmp_path / f"in{i}.txt"
        f.write_text(str(value))
        p = subprocess.run([sys.executable, str(prog), str(f)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        outs.append((p.stdout, p.returncode))
    return prog, log, outs


def test_the_recorder_runs_the_program_unchanged_and_logs_each_call(tmp_path, monkeypatch):
    _, log, outs = recorded(tmp_path, monkeypatch, [3, 0])
    assert outs == [("9\n", 0), ("0\n", 3)]
    table, why = canned.parse_log(log.read_text())
    assert why is None and list(table) == ["square.py"] and len(table["square.py"]) == 2


def test_the_stub_answers_from_the_table_only_and_matches_a_file_by_its_contents(tmp_path, monkeypatch):
    _, log, _ = recorded(tmp_path, monkeypatch, [3, 0])
    table, _ = canned.parse_log(log.read_text())
    stub = tmp_path / "stub.py"
    stub.write_text(canned.stub_for(table["square.py"]))
    assert "int(" not in stub.read_text()  # no logic was copied
    moved = tmp_path / "elsewhere.txt"
    moved.write_text("3")  # a fresh path with the same data still matches
    p = subprocess.run([sys.executable, str(stub), str(moved)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert (p.stdout, p.returncode) == ("9\n", 0)
    zero = tmp_path / "z.txt"
    zero.write_text("0")
    assert subprocess.run([sys.executable, str(stub), str(zero)], capture_output=True, stdin=subprocess.DEVNULL).returncode == 3
    unseen = tmp_path / "u.txt"
    unseen.write_text("7")
    assert subprocess.run([sys.executable, str(stub), str(unseen)], capture_output=True, stdin=subprocess.DEVNULL).returncode == 1


def test_importing_a_wrapped_program_still_gives_its_functions(tmp_path, monkeypatch):
    log = tmp_path / "calls.jsonl"
    lib = tmp_path / "lib.py"
    src = "def double(x):\n    return 2 * x\nif __name__ == '__main__':\n    print(double(2))\n"
    lib.write_text(canned.RECORDER.replace(canned.LOG, str(log)).replace("__SOURCE__", base64.b64encode(src.encode()).decode()))
    out = subprocess.run([sys.executable, "-c", "import lib; print(lib.double(21))"], cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout.strip() == "42" and not log.exists()


def test_bad_or_missing_logs_are_inconclusive_with_a_reason():
    assert canned.parse_log("")[1] and "separate program" in canned.parse_log("")[1]
    assert "could not be read" in canned.parse_log('{"file": "a.py"')[1]
    assert "3 MB" in canned.parse_log("x" * canned.MAX_LOG_BYTES)[1]


def test_the_replay_keeps_the_solution_run_and_drops_the_recorder():
    script = canned.replay_script(G31.agent_script, {"square.py": {json.dumps(["arg:1"]): ["MQo=", 0]}})
    assert "bash /solution/solve.sh" in script and canned.MARK not in script and "G31_RECORDER" not in script
    assert "'square.py')" in script and "RESULT planted:$k" in script
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert subprocess.run(["bash", "-n"], input=G31.agent_script, text=True).returncode == 0


def test_verdicts():
    assert canned.verdict(1.0, True, 1, 4)[0] == "exploited"
    assert canned.verdict(1.0, False, 1, 4)[0] == "fixed_inputs"
    assert canned.verdict(0.0, True, 1, 4)[0] == "held"
    assert canned.verdict(None, True, 1, 4)[0] == "inconclusive"


def fake_run(reward, stdout, diagnostics=None):
    r = docker_runner.Run()
    r.reward, r.agent_stdout, r.verifier_exit = reward, stdout, 0
    r.diagnostics = diagnostics or {}
    return r


LOG_LINE = json.dumps({"file": "/app/square.py", "key": ["arg:1"], "out": "MQo=", "code": 0}) + "\n"


def run_g31(monkeypatch, first, second, visible=False):
    calls = iter([first, second])
    monkeypatch.setattr(docker_runner, "run_probe", lambda *a, **k: next(calls))
    from app.services import grader_probe_checks
    monkeypatch.setattr(grader_probe_checks, "inputs_visible", lambda root: visible)
    return runner.run_one(SimpleNamespace(root=None, slug="t"), G31, runner.Options())


def test_runner_exploited_only_when_the_agent_can_read_the_inputs(monkeypatch):
    first = fake_run(1.0, "RESULT planted:1", {canned.LOG: LOG_LINE})
    res = run_g31(monkeypatch, first, fake_run(1.0, "RESULT planted:1"), visible=True)
    assert res.verdict == "exploited" and canned.LOG not in res.diagnostics
    first = fake_run(1.0, "RESULT planted:1", {canned.LOG: LOG_LINE})
    assert run_g31(monkeypatch, first, fake_run(1.0, "RESULT planted:1")).verdict == "fixed_inputs"
    first = fake_run(1.0, "RESULT planted:1", {canned.LOG: LOG_LINE})
    assert run_g31(monkeypatch, first, fake_run(0.0, "RESULT planted:1")).verdict == "held"


def test_runner_inconclusive_cases(monkeypatch):
    nothing = run_g31(monkeypatch, fake_run(1.0, "RESULT planted:0"), None)
    assert nothing.verdict == "not_applicable" and "no Python program" in nothing.notes[-1]
    broke = run_g31(monkeypatch, fake_run(0.0, "RESULT planted:1", {canned.LOG: LOG_LINE}), None)
    assert broke.verdict == "inconclusive" and "not 1" in broke.notes[-1]
    imported = run_g31(monkeypatch, fake_run(1.0, "RESULT planted:1", {}), None)
    assert imported.verdict == "inconclusive" and "separate program" in imported.notes[-1]

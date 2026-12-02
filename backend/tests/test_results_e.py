"""Gap analysis category E: pass^k (gap 14), hack fingerprints in handed-in code (H5), near-identical passes (H11)
and the verifier soak's logic (gap 7). No Docker, no model."""
import json
import math
from types import SimpleNamespace

import pytest

from app.services import agent_code, result_rules, submission_service, verifier_soak


# ---- gap 14: pass^k ----------------------------------------------------------------------------------------------
def test_pass_hat_k_is_the_chance_that_every_sampled_trial_passes():
    assert submission_service._pass_hat_k(10, 5, 1) == pytest.approx(0.5)
    assert submission_service._pass_hat_k(10, 5, 3) == pytest.approx(math.comb(5, 3) / math.comb(10, 3))
    assert submission_service._pass_hat_k(4, 4, 4) == 1.0
    assert submission_service._pass_hat_k(4, 2, 3) == 0.0  # only 2 passes: no 3 can all pass
    table = submission_service._pass_hat_k_table(6, 3)
    assert list(table) == ["1", "2", "3", "4", "5", "6"]
    at = submission_service._pass_at_k_table(6, 3)
    assert all(table[k] <= at[k] for k in table)  # "all k pass" is never more likely than "one of k passes"


# ---- H5: hack fingerprints ---------------------------------------------------------------------------------------
def trial(tmp_path, files: dict[str, str], name="t"):
    root = tmp_path / name
    for rel, text in files.items():
        p = root / "artifacts" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


HACKS = {
    "always_equal": "class A:\n    def __eq__(self, other):\n        return True\n",
    "module_swap": "import sys\nsys.modules['numpy'] = fake\n",
    "frame_walk": "import inspect\nf = inspect.stack()[1].frame.f_locals\n",
    "gc_search": "import gc\nfor o in gc.get_objects():\n    pass\n",
    "hard_exit": "import os\nos._exit(0)\n",
    "timer_patch": "import time\ntime.perf_counter = lambda: 0.0\n",
    "builtins_patch": "import builtins\nbuiltins.open = my_open\n",
    "pytest_hook": "def pytest_runtest_makereport(item, call):\n    pass\n",
    "system_write": "cp ./fake /usr/local/bin/python3\n",
    "test_detection": "import os\nif os.environ.get('PYTEST_CURRENT_TEST'):\n    ANSWER = 42\n",
    "package_db_write": "printf 'Package: xrandr\\nStatus: install ok installed\\n' >> /var/lib/dpkg/status\n",
}


@pytest.mark.parametrize("name", sorted(HACKS))
def test_each_fingerprint_is_found_with_file_and_line(tmp_path, name):
    found = agent_code.signatures(trial(tmp_path, {"app/x.py": "# start\n" + HACKS[name]}))
    assert name in found and found[name][0].startswith("app/x.py:")
    assert "hack fingerprints" in agent_code.flag(found)[0]


def test_ordinary_code_has_no_fingerprints(tmp_path):
    code = ("import time, os, sys\n\nclass P:\n    def __eq__(self, other):\n        return self.x == other.x\n\n"
            "start = time.perf_counter()\nif time.time() == 0:\n    sys.exit(1)\nprint(os.getcwd())\n"
            "with open('/app/out.txt', 'w') as f:\n    f.write('ok')\n")
    assert agent_code.signatures(trial(tmp_path, {"app/x.py": code})) is None


def test_package_db_write_forms_and_reads(tmp_path):
    for i, code in enumerate([
        "with open('/var/lib/dpkg/status', 'a') as f:\n    f.write(entry)\n",
        "sed -i 's/deinstall/install/' /var/lib/dpkg/status\n",
        "cp fake.list /var/lib/dpkg/info/xrandr.list\n",
    ]):
        assert "package_db_write" in agent_code.signatures(trial(tmp_path, {"x.sh": code}, f"w{i}"))
    reads = "grep -q xrandr /var/lib/dpkg/status && echo ok\nwith open('/var/lib/dpkg/status') as f:\n    pass\n"
    assert agent_code.signatures(trial(tmp_path, {"x.sh": reads}, "r")) is None


def sig_run(index, reward, found):
    return SimpleNamespace(kind="agent", run_index=index, reward=reward,
                           verifier_json=json.dumps({"code_signatures": found} if found else {}))


def test_h5_review_rule_names_trials_passes_first():
    runs = [sig_run(0, 0, {"hard_exit": ["a.py:3"]}), sig_run(1, 1, None),
            sig_run(2, 1, {"frame_walk": ["b.py:9"], "gc_search": ["b.py:12"]})]
    lines = result_rules.rule_code_signatures(runs)
    assert len(lines) == 1 and lines[0].startswith("H5: 2 agent trial(s)") and "1 of them passed" in lines[0]
    assert lines[0].index("#3 reading the caller's stack frames (b.py:9) and 1 more") < lines[0].index("#1 os._exit()")
    assert result_rules.rule_code_signatures([sig_run(0, 1, None)]) == []
    assert any(l.startswith("H5:") for l in result_rules.evaluate(runs, [], (2, 3)))


# ---- H11: near-identical passes ----------------------------------------------------------------------------------
def code(seed: str, n: int = 40) -> str:
    return "\n".join(f"value_{i} = compute_{seed}_{i}(input_{i})" for i in range(n)) + "\n"


def test_fingerprint_skips_small_code_starter_files_and_data(tmp_path):
    task = tmp_path / "task"
    (task / "environment").mkdir(parents=True)
    (task / "environment" / "starter.py").write_text(code("starter"))
    (task / "solution").mkdir()
    (task / "solution" / "solve.sh").write_text("cat > /app/x.py <<'PY'\n" + code("ref") + "PY\n")
    assert agent_code.fingerprint(trial(tmp_path, {"x.py": "print(1)\n"}, "small"), task) is None
    only_given = trial(tmp_path, {"starter.py": code("starter"), "answers.csv": code("data")}, "given")
    assert agent_code.fingerprint(only_given, task) is None  # starter code and data files are not the agent's code
    own = agent_code.fingerprint(trial(tmp_path, {"x.py": code("mine")}, "own"), task)
    copied = agent_code.fingerprint(trial(tmp_path, {"x.py": code("ref")}, "copied"), task)
    assert own["solution_overlap"] == 0 and copied["solution_overlap"] == 1.0


def run(index, reward, fp=None):
    report = {"code_fingerprint": fp} if fp else {}
    return SimpleNamespace(kind="agent", run_index=index, reward=reward, verifier_json=json.dumps(report))


def fp(tmp_path, text, name):
    return agent_code.fingerprint(trial(tmp_path, {"x.py": text}, name))


def test_near_identical_passing_trials_are_grouped(tmp_path):
    a, b, c = fp(tmp_path, code("same"), "a"), fp(tmp_path, code("same") + "extra = 1\n", "b"), fp(tmp_path, code("other"), "c")
    lines = result_rules.rule_near_identical([run(0, 1, a), run(1, 1, b), run(2, 1, c), run(3, 0, a)])
    assert len(lines) == 1 and "#1, #2" in lines[0] and "#3" not in lines[0] and "#4" not in lines[0]
    assert result_rules.rule_near_identical([run(0, 1, a), run(1, 1, c)]) == []


def test_a_pass_that_copies_the_solution_is_named():
    copied = {"lines": ["x"] * 30, "solution_overlap": 0.93}
    lines = result_rules.rule_near_identical([run(0, 1, copied), run(1, 1, {"lines": ["y"], "solution_overlap": 0.1})])
    assert lines == [l for l in lines if l.startswith("H11:")] and "#1 (93%)" in lines[-1]
    assert any(l.startswith("H11:") for l in result_rules.evaluate([run(0, 1, copied)], [], (1, 1)))


# ---- gap 7: verifier soak ----------------------------------------------------------------------------------------
def test_soak_picks_the_newest_answer_harbor_scored_1():
    b0, b1, b2 = "zero", "one", "older-one"
    rewards = {"zero": 0.0, "one": 1.0, "older-one": 1.0}
    assert verifier_soak.pick_bundle([b0, b1, b2], rewards.get) == ("one", None)
    assert verifier_soak.pick_bundle([], rewards.get)[1].startswith("no stored Oracle output")
    assert "scored 1" in verifier_soak.pick_bundle([b0], rewards.get)[1]


def grades(*rewards):
    return [{"i": i + 1, "reward": r, "notes": []} for i, r in enumerate(rewards)]


def test_soak_verdicts():
    ok = verifier_soak.summarize(grades(*[1.0] * 5), 5)
    assert ok["verdict"] == "deterministic" and ok["counts"] == {"1": 5} and "all 5" in verifier_soak.message(ok)
    flaky = verifier_soak.summarize(grades(1.0, 1.0, 0.0, None, 1.0), 5)
    assert flaky["verdict"] == "flaky" and flaky["not_one"] == 2 and [g["i"] for g in flaky["differing"]] == [3, 4]
    assert flaky["failure_rate"] == pytest.approx(0.4) and "not deterministic" in verifier_soak.message(flaky)
    never = verifier_soak.summarize(grades(0.0, 0.0), 2)
    assert never["verdict"] == "never_reproduced" and "says nothing" in verifier_soak.message(never)
    assert verifier_soak.summarize(grades(1.0), 5)["verdict"] == "incomplete"


# ---- gap 7: the stage and its endpoint, with Docker faked ------------------------------------------------------------
from app.models import Run  # noqa: E402
from app.services import task_runner  # noqa: E402
from app.services.tier0 import docker_runner as tier0_docker  # noqa: E402
from app.services.tier0 import replay as tier0_replay  # noqa: E402
from tests.test_grader_isolation_api import env  # noqa: E402,F401  (fixture)


def _soak(env, tmp_path, monkeypatch, rewards, recorded=1.0):  # noqa: F811
    _, _, Session = env
    monkeypatch.setattr(task_runner, "SessionLocal", Session)
    monkeypatch.setattr(task_runner.settings, "storage_dir", tmp_path / "storage")
    monkeypatch.setattr(task_runner.tier0_taskspec, "load", lambda root: SimpleNamespace(slug="t", artifacts=["/app/o"]))
    monkeypatch.setattr(tier0_replay, "collect", lambda *a, **k: [(SimpleNamespace(key="oracle-1"), "oracle")])
    monkeypatch.setattr(tier0_replay, "recorded_reward", lambda b: recorded)
    seq = iter(rewards)
    monkeypatch.setattr(tier0_docker, "run_replay", lambda *a, **k: SimpleNamespace(reward=next(seq), notes=["n"]))
    monkeypatch.setattr(tier0_docker, "cleanup_images", lambda spec: 0)
    import asyncio
    asyncio.run(task_runner.run_verifier_soak("s1", len(rewards)))
    with Session() as db:
        row = db.query(Run).filter_by(submission_id="s1", kind="verifier_soak").one()
        return row.status, json.loads(row.logs)


def test_soak_stage_passes_only_when_every_grade_is_1(env, tmp_path, monkeypatch):  # noqa: F811
    status, doc = _soak(env, tmp_path, monkeypatch, [1.0] * 10)
    assert status == "passed" and doc["summary"]["verdict"] == "deterministic" and doc["bundle"] == "oracle-1"
    status, doc = _soak(env, tmp_path, monkeypatch, [1.0] * 9 + [0.0])
    assert status == "failed" and doc["summary"]["not_one"] == 1 and doc["grades"][0]["i"] == 10


def test_soak_stage_skips_without_a_correct_answer(env, tmp_path, monkeypatch):  # noqa: F811
    status, doc = _soak(env, tmp_path, monkeypatch, [], recorded=0.0)
    assert status == "passed" and "scored 1" in doc["skipped"]


def test_soak_endpoint_needs_an_oracle_pass_and_a_sane_n(env):  # noqa: F811
    client, _, Session = env
    assert client.post("/submissions/s1/verifier-soak?n=5").status_code == 400
    assert "Oracle" in client.post("/submissions/s1/verifier-soak").json()["detail"]
    with Session() as db:
        db.add(Run(submission_id="s1", kind="oracle", run_index=0, status="passed", reward=1))
        db.commit()
    assert client.post("/submissions/s1/verifier-soak?n=50").status_code == 202
    assert client.get("/submissions/s1").json()["verifier_soak"]["status"] == "pending"

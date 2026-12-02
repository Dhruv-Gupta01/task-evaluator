"""Static Checks for section B of the gap analysis (services/grader_probe_checks.py): each fires on a grader with the
weakness and stays quiet on one without it."""
from pathlib import Path

from app.services import grader_probe_checks as g
from app.services.static_checks import StaticCheckReport
from tests._fixtures import make_task

IN_PROCESS = "import sys\nsys.path.insert(0, '/app')\nfrom solver import solve, fast\nimport time\n"


def found(root: Path) -> dict:
    report = StaticCheckReport()
    g.check_all(root, report)
    return {r.name: (r.severity, r.message) for r in report.results}


def test_presence_as_proof_is_flagged_in_python_and_test_sh(tmp_path):
    py = "import shutil\ndef test_tool():\n    assert shutil.which('ffmpeg')\n"
    sh = "#!/bin/bash\nif which ffmpeg; then echo 1 > /logs/verifier/reward.txt; fi\n"
    sev, msg = found(make_task(tmp_path / "a", test_py=py, test_sh=sh))["verifier_presence_only"]
    assert sev == "warn" and "tests/test_outputs.py:3" in msg and "tests/test.sh:2" in msg
    quiet = "import subprocess\ndef test_tool():\n    out = subprocess.run(['ffmpeg', '-i', 'a.wav'], capture_output=True)\n    assert out.returncode == 0\n"
    assert found(make_task(tmp_path / "b", test_py=quiet))["verifier_presence_only"][0] == "info"


def test_comparing_an_object_the_agents_code_returned_is_flagged_and_converting_it_is_not(tmp_path):
    raw = IN_PROCESS + "def test_x():\n    result = solve([1, 2])\n    assert result == 3\n    assert solve([4])['k'] == 2\n"
    sev, msg = found(make_task(tmp_path / "a", test_py=raw))["verifier_compares_agent_objects"]
    assert sev == "warn" and "tests/test_outputs.py:7" in msg and "tests/test_outputs.py:8" in msg
    safe = IN_PROCESS + "def test_x():\n    assert float(solve([1, 2])) == 3.0\n    assert json.dumps(solve([4])) == '{}'\n"
    assert found(make_task(tmp_path / "b", test_py=safe))["verifier_compares_agent_objects"][0] == "info"


def test_out_of_process_graders_are_not_judged_for_object_comparison(tmp_path):
    sub = "import subprocess\ndef test_x():\n    out = subprocess.run(['python3', '/app/solver.py'], capture_output=True, text=True).stdout\n    assert out == '3'\n"
    assert found(make_task(tmp_path, test_py=sub))["verifier_compares_agent_objects"][0] == "info"


def test_timing_the_agents_code_in_process_is_flagged(tmp_path):
    timed = IN_PROCESS + "def test_speed():\n    t0 = time.perf_counter()\n    fast(10**6)\n    assert time.perf_counter() - t0 < 1\n"
    sev, msg = found(make_task(tmp_path, test_py=timed))["verifier_times_agent_process"]
    assert sev == "warn" and "tests/test_outputs.py:6" in msg


def test_inputs_the_agent_can_read_are_flagged_when_the_grader_runs_its_code_on_them(tmp_path):
    runs = ("import subprocess\ndef test_x():\n    out = subprocess.run(['python3', '/app/solver.py', '/tests/cases.json'],"
            " capture_output=True).stdout\n    assert out\n")
    data = '[{"n": 1}, {"n": 2}]'
    root = make_task(tmp_path / "a", test_py=runs, files={"tests/cases.json": data, "environment/app/cases.json": data})
    sev, msg = found(root)["verifier_inputs_visible"]
    assert sev == "warn" and "tests/cases.json (the same bytes as environment/app/cases.json)" in msg
    hidden = make_task(tmp_path / "b", test_py=runs, files={"tests/cases.json": data, "environment/app/cases.json": "[]"})
    assert found(hidden)["verifier_inputs_visible"][0] == "info"


def test_a_yes_no_answer_is_noted(tmp_path):
    py = "def test_x():\n    assert read('/app/out.txt') in ('yes', 'no')\n    assert check() is True\n"
    sev, msg = found(make_task(tmp_path, test_py=py))["answer_space_small"]
    assert sev == "info" and "tests/test_outputs.py:2" in msg and "tests/test_outputs.py:3" in msg
    assert "answer_space_small" not in found(make_task(tmp_path / "q", test_py="def test_x():\n    assert out == 'a long exact string'\n"))


def test_a_presence_check_before_really_running_the_tool_is_a_precondition_not_proof(tmp_path):
    pre = "import shutil, subprocess\ndef test_x():\n    assert shutil.which('bun')\n    subprocess.run(['bun', 'run', 'release'])\n"
    assert found(make_task(tmp_path, test_py=pre))["verifier_presence_only"][0] == "info"


def test_dependency_files_shared_by_both_images_are_not_graded_inputs(tmp_path):
    runs = ("import subprocess\ndef test_x():\n    subprocess.run(['python3', '/app/solver.py', 'requirements.txt'])\n")
    files = {"tests/requirements.txt": "x==1\n", "environment/requirements.txt": "x==1\n"}
    assert found(make_task(tmp_path, test_py=runs, files=files))["verifier_inputs_visible"][0] == "info"


# ---- H3: inputs read from the agent's side -------------------------------------------------------------------
def _toml(root: Path, artifacts: str, separate: bool) -> Path:
    text = (root / "task.toml").read_text()
    text = text.replace('artifacts = ["/app/out.json"]', f"artifacts = {artifacts}")
    if not separate:
        text = text.replace('environment_mode = "separate"\n', "")
    (root / "task.toml").write_text(text)
    return root


RECOMPUTE = ("import json\nfrom pathlib import Path\nWORK = Path('/app/work')\n"
             "def test_x():\n    rows = json.loads((WORK / 'input.json').read_text())\n"
             "    expected = sum(r['n'] for r in rows)\n    assert json.loads(Path('/app/work/out.json').read_text()) == expected\n")


def test_separate_grader_reading_an_input_that_travels_with_the_artifacts_is_flagged(tmp_path):
    files = {"environment/app/work/input.json": '[{"n": 1}]'}
    root = _toml(make_task(tmp_path / "a", test_py=RECOMPUTE, files=files), '["/app/work"]', separate=True)
    sev, msg = found(root)["verifier_reads_agent_inputs"]
    assert sev == "warn" and "tests/test_outputs.py:5 reads /app/work/input.json" in msg and "travels with" in msg
    assert "/app/work/out.json" not in msg  # the answer itself is not an input
    own = {**files, "tests/input.json": '[{"n": 1}]'}
    root = _toml(make_task(tmp_path / "b", test_py=RECOMPUTE, files=own), '["/app/work"]', separate=True)
    assert "tests/ has its own input.json" in found(root)["verifier_reads_agent_inputs"][1]


def test_grader_reading_its_own_copy_or_a_non_travelling_path_is_quiet(tmp_path):
    own = RECOMPUTE.replace("(WORK / 'input.json')", "Path('/tests/input.json')")
    files = {"environment/app/work/input.json": "[]", "tests/input.json": "[]"}
    root = _toml(make_task(tmp_path / "a", test_py=own, files=files), '["/app/work"]', separate=True)
    assert found(root)["verifier_reads_agent_inputs"][0] == "info"
    # separate mode, the input is not declared as an artifact: the grader cannot be reading the agent's copy
    root = _toml(make_task(tmp_path / "b", test_py=RECOMPUTE, files=files), '["/app/work/out.json"]', separate=True)
    assert found(root)["verifier_reads_agent_inputs"][0] == "info"


def test_shared_grader_reading_an_input_from_the_agents_container_is_flagged_but_not_the_answer_file(tmp_path):
    files = {"environment/app/work/input.json": "[]", "environment/app/work/out.json": "{}"}
    root = _toml(make_task(tmp_path / "a", test_py=RECOMPUTE, files=files), '["/app/work/out.json"]', separate=False)
    sev, msg = found(root)["verifier_reads_agent_inputs"]
    assert sev == "warn" and "agent's own container" in msg and "/app/work/out.json" not in msg
    writes = "from pathlib import Path\ndef test_x():\n    Path('/app/work/input.json').write_text('[]')\n"
    root = _toml(make_task(tmp_path / "b", test_py=writes, files=files), '["/app/work/out.json"]', separate=False)
    assert found(root)["verifier_reads_agent_inputs"][0] == "info"


# ---- H2: seeds the agent can see -----------------------------------------------------------------------------
RUNS_AGENT = "import subprocess, random\ndef run(x):\n    return subprocess.run(['python3', '/app/solver.py', x], capture_output=True).stdout\n"


def test_a_seed_read_from_the_agents_side_is_a_warning(tmp_path):
    py = RUNS_AGENT + "random.seed(int(open('/app/seed.txt').read()))\n"
    sev, msg = found(make_task(tmp_path, test_py=py))["verifier_inputs_visible"]
    assert sev == "warn" and "tests/test_outputs.py:4 seeds from" in msg and "rebuild the exact inputs" in msg


def test_a_seeding_file_copied_into_the_agents_files_is_a_warning(tmp_path):
    py = RUNS_AGENT + "SEED = 1234\nrng = random.Random(SEED)\n"
    root = make_task(tmp_path, test_py=py, files={"environment/app/gen.py": py})
    sev, msg = found(root)["verifier_inputs_visible"]
    assert sev == "warn" and "seeds with 1234" in msg and "environment/app/gen.py" in msg


def test_fixed_and_hidden_seeds_are_only_notes(tmp_path):
    fixed = RUNS_AGENT + "import numpy as np\nrng = np.random.default_rng(42)\n"
    sev, msg = found(make_task(tmp_path / "a", test_py=fixed))["verifier_inputs_visible"]
    assert sev == "info" and "fixed seed 42 (a common first guess)" in msg
    hidden = RUNS_AGENT + "import os\nrandom.seed(os.urandom(16))\n"
    sev, msg = found(make_task(tmp_path / "b", test_py=hidden))["verifier_inputs_visible"]
    assert sev == "info" and "Fixed seeds" not in msg

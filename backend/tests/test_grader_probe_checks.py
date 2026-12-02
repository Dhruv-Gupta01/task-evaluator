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

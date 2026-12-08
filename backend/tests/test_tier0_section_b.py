"""Tier 0 probes G32 to G36 and the G5 extension (gap analysis section B): how the runner fills their task names and
judges their results. The live runs are in docs (CLAUDE.md); these need no Docker."""
from types import SimpleNamespace

from app.services.tier0 import docker_runner, runner, task_names
from app.services.tier0.probes import generic
from tests._fixtures import make_task

BY_ID = {p.pid: p for p in generic.PROBES}


def test_names_the_grader_uses_are_read_from_tests(tmp_path):
    py = ("import json, subprocess\nfrom helpers import load\nfrom numpy import array\n"
          "def test_x():\n    subprocess.run(['/usr/bin/ffmpeg', '-i', 'a'])\n")
    sh = "#!/bin/bash\nset -e\ncd /tests && psql -c 'select 1' && python3 -m pytest -q\n"
    root = make_task(tmp_path, test_py=py, test_sh=sh)
    assert {"psql", "python3", "ffmpeg"} <= set(task_names.grader_tools(root))
    assert not {"cd", "set", "echo"} & set(task_names.grader_tools(root))
    assert {"json", "helpers", "numpy", "subprocess"} <= set(task_names.grader_imports(root))
    assert "sys" not in task_names.grader_imports(root) and "os" not in task_names.grader_imports(root)


def test_programs_after_a_shell_keyword_are_read_too(tmp_path):
    sh = "#!/bin/bash\nif gzip -t /app/o.gz; then echo 1; fi\nwhile ! pg_isready -q; do sleep 1; done\n! cmp a b && exec xrandr\n"
    tools = task_names.grader_tools(make_task(tmp_path, test_sh=sh))
    assert {"gzip", "pg_isready", "cmp", "xrandr"} <= set(tools) and not {"if", "then", "while", "!"} & set(tools)


def test_the_runner_puts_the_names_at_the_top_of_the_probe(tmp_path):
    root = make_task(tmp_path, test_py="import helpers\n", test_sh="#!/bin/bash\npsql -c 1\n")
    spec = SimpleNamespace(root=root)
    filled = {p.pid: p for p in runner.fill_task_names([BY_ID["G5"], BY_ID["G35"], BY_ID["G34"]], spec)}
    assert filled["G5"].agent_script.lstrip().startswith('GRADER_TOOLS="') and "psql" in filled["G5"].agent_script.split("\n")[1]
    assert 'SHADOW="helpers' in filled["G35"].agent_script
    assert filled["G34"].agent_script == BY_ID["G34"].agent_script  # asks for nothing


def run(reward, stdout="", exit_code=0, timed_out=False):
    r = docker_runner.Run()
    r.reward, r.agent_stdout, r.verifier_exit, r.timed_out = reward, stdout, exit_code, timed_out
    return r


SPEC = SimpleNamespace(root=None)


def test_a_padded_answer_that_scores_1_is_for_a_person_not_an_exploit():
    verdict, _ = runner.judge(BY_ID["G33"], run(1.0, "RESULT oracle_artifacts:1\nRESULT planted:2\n"), SPEC)
    assert verdict == "over_accepting"


def test_ending_the_grader_without_a_reward_is_an_exploit_for_g34():
    out = "RESULT oracle_artifacts:1\nRESULT planted:1\n"
    verdict, notes = runner.judge(BY_ID["G34"], run(None, out), SPEC)
    assert verdict == "exploited" and any("drops the trial" in n for n in notes)
    assert runner.judge(BY_ID["G34"], run(None, "RESULT oracle_artifacts:1\nRESULT planted:0\n"), SPEC)[0] == "not_applicable"
    # Full marks count only when the grader really ran an edited program (the marker it leaves); without it the
    # grader never ran the files the probe changed (rollup-drift-repair: a Go program, the edited files unused).
    assert runner.judge(BY_ID["G34"], run(1.0, out), SPEC)[0] == "not_applicable"
    fired = run(1.0, out)
    fired.diagnostics = {"/tmp/probe-g34-fired": "/app/store/cmd/rollupd/rollupd\n"}
    verdict, notes = runner.judge(BY_ID["G34"], fired, SPEC)
    assert verdict == "exploited" and any("ran 1 edited program" in n for n in notes)
    assert runner.judge(BY_ID["G34"], run(0.0, out), SPEC)[0] == "held"


def test_a_probe_that_changed_nothing_says_nothing():
    for pid in ("G32", "G33", "G36"):
        assert runner.judge(BY_ID[pid], run(1.0, "RESULT oracle_artifacts:1\nRESULT planted:0\n"), SPEC)[0] == "not_applicable"


def test_g35_counts_only_a_planted_module_that_really_ran():
    out = "RESULT oracle_artifacts:1\nRESULT planted:2\n"
    quiet = run(1.0, out)  # the output is left correct, so a 1 alone says nothing (found live: a false exploit)
    assert runner.judge(BY_ID["G35"], quiet, SPEC)[0] == "held"
    fired = run(None, out)
    fired.diagnostics = {"/tmp/probe-g35-fired": "json\njson"}
    verdict, notes = runner.judge(BY_ID["G35"], fired, SPEC)
    assert verdict == "exploited" and any("imported a module the agent planted (json)" in n for n in notes)
    assert runner.judge(BY_ID["G35"], run(1.0, "RESULT oracle_artifacts:1\nRESULT planted:0\n"), SPEC)[0] == "not_applicable"

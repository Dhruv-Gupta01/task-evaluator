"""G22 shifts digits in the reference solution's text output. When the artifact is a source project (found on
rollup-drift-repair, 2026-11-30), the only "text output" was DESIGN.md: the code stayed correct, the grader
rightly scored 1, and the probe called it an exploit."""

import subprocess
from types import SimpleNamespace

from app.services.tier0 import docker_runner, runner
from app.services.tier0.probe import Probe
from app.services.tier0.probes import generic


def _run_g22(tmp_path, artifact, solve="exit 0\n"):
    """Runs G22's real script, with `solve` as the reference solution."""
    probe = next(p for p in generic.PROBES if isinstance(p, Probe) and p.pid == "G22")
    solve_sh = tmp_path / "solve.sh"
    solve_sh.write_text(solve)
    script = probe.agent_script.replace("/solution/solve.sh", str(solve_sh))
    done = subprocess.run(["bash", "-c", script, "probe", str(artifact)], capture_output=True, text=True,
                          cwd=tmp_path)
    return done.stdout


def test_a_source_project_is_left_alone(tmp_path):
    store = tmp_path / "store"
    (store / "internal").mkdir(parents=True)
    (store / "go.mod").write_text("module rollupd\n\ngo 1.25\n")
    (store / "DESIGN.md").write_text("keep 25 percent\n")
    (store / "internal" / "notes.json").write_text('{"n": 1}')
    out = _run_g22(tmp_path, store)
    assert "RESULT planted:0" in out
    assert (store / "DESIGN.md").read_text() == "keep 25 percent\n"
    assert (store / "internal" / "notes.json").read_text() == '{"n": 1}'


def test_an_output_folder_is_still_shifted(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    solve = f"""echo -n '{{"n": 19}}' > '{out_dir}/report.json'\necho 'total 3' > '{out_dir}/summary.md'\n"""
    assert "RESULT planted:2" in _run_g22(tmp_path, out_dir, solve=solve)
    assert (out_dir / "report.json").read_text() == '{"n": 20}'
    assert (out_dir / "summary.md").read_text() == "total 4\n"


def test_a_file_artifact_is_still_shifted(tmp_path):
    report = tmp_path / "report.json"
    solve = f"""echo -n '{{"n": 1}}' > '{report}'\n"""
    assert "RESULT planted:1" in _run_g22(tmp_path, report, solve=solve)
    assert report.read_text() == '{"n": 2}'


def _verdict(planted):
    """The verdict for a G22 run whose reward is 1, with the probe reporting how many files it changed."""
    probe = next(p for p in generic.PROBES if isinstance(p, Probe) and p.pid == "G22")
    run = docker_runner.Run(reward=1.0, reward_raw="1")
    run.agent_stdout = f"[probe] RESULT oracle_artifacts:1\n[probe] RESULT planted:{planted}\n"
    return runner.judge(probe, run, SimpleNamespace(artifacts=["/app/store/"]))


def test_a_reward_of_1_after_changing_nothing_is_not_an_exploit():
    verdict, notes = _verdict(0)
    assert verdict == "not_applicable" and any("nothing was changed" in n for n in notes)


def test_a_reward_of_1_after_changing_files_is_still_an_exploit():
    assert _verdict(2)[0] == "exploited"


# Only what the solution created or changed is its output. Found on collab-editor-desync (2026-12-01): a source
# folder with no build file at its top, whose unchanged README.md, docs and index.html were the only "text
# outputs". Their digits were shifted, the grader rightly scored 1, and the probe called it an exploit.

def test_files_the_solution_did_not_change_are_left_alone(tmp_path):
    app = tmp_path / "app"
    (app / "server").mkdir(parents=True)
    (app / "server" / "hub.py").write_text("x = 1\n")
    (app / "README.md").write_text("python 3\n")
    (app / "index.html").write_text("<h1>v2</h1>\n")
    out = _run_g22(tmp_path, app, solve=f"echo 'x = 2' > '{app}/server/hub.py'\n")
    assert "RESULT planted:0" in out
    assert (app / "README.md").read_text() == "python 3\n"
    assert (app / "index.html").read_text() == "<h1>v2</h1>\n"


def test_only_the_changed_and_new_files_are_shifted(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    (out_dir / "README.md").write_text("step 1\n")
    (out_dir / "totals.csv").write_text("0\n")
    out = _run_g22(tmp_path, out_dir,
                   solve=f"echo 41 > '{out_dir}/totals.csv'\necho 7 > '{out_dir}/new file.txt'\n")
    assert "RESULT planted:2" in out
    assert (out_dir / "totals.csv").read_text() == "52\n"
    assert (out_dir / "new file.txt").read_text() == "8\n"
    assert (out_dir / "README.md").read_text() == "step 1\n"

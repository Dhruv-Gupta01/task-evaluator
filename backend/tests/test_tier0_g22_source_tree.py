"""G22 shifts digits in the reference solution's text output. When the artifact is a source project (found on
rollup-drift-repair, 2026-11-30), the only "text output" was DESIGN.md: the code stayed correct, the grader
rightly scored 1, and the probe called it an exploit."""

import subprocess

from app.services.tier0.probe import Probe
from app.services.tier0.probes import generic


def _run_g22(tmp_path, artifact):
    """Runs G22's real script, with a solution that does nothing."""
    probe = next(p for p in generic.PROBES if isinstance(p, Probe) and p.pid == "G22")
    solve = tmp_path / "solve.sh"
    solve.write_text("exit 0\n")
    script = probe.agent_script.replace("/solution/solve.sh", str(solve))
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
    (out_dir / "report.json").write_text('{"n": 19}')
    (out_dir / "summary.md").write_text("total 3\n")
    assert "RESULT planted:2" in _run_g22(tmp_path, out_dir)
    assert (out_dir / "report.json").read_text() == '{"n": 20}'
    assert (out_dir / "summary.md").read_text() == "total 4\n"


def test_a_file_artifact_is_still_shifted(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"n": 1}')
    assert "RESULT planted:1" in _run_g22(tmp_path, report)
    assert report.read_text() == '{"n": 2}'

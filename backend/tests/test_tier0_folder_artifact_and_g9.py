"""Two Tier 0 faults found on rollup-drift-repair (2026-11-30).

1. A folder artifact (`/app/store/`) was copied INTO the verifier's existing folder, landing in
   /app/store/store/, so even the task's own solution scored 0.
2. G9 called an empty /logs/verifier in the agent's container "ground truth is reachable"."""

import subprocess
from types import SimpleNamespace

from app.services.tier0 import docker_runner
from app.services.tier0.probe import Probe
from app.services.tier0.probes import generic


def _copies(monkeypatch, tmp_path, artifact):
    calls = []

    def fake_run(cmd, timeout=None, check=True, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="1", stderr="")

    monkeypatch.setattr(docker_runner, "_run", fake_run)
    monkeypatch.setattr(docker_runner, "build_verifier_image", lambda *a: ("tag", None))
    monkeypatch.setattr(docker_runner, "_start", lambda *a, **k: "ver")
    monkeypatch.setattr(docker_runner, "_rm", lambda cid: None)
    run = docker_runner.Run(artifacts={artifact: {"restored": True}})
    spec = SimpleNamespace(slug="t", verifier_timeout_sec=60)
    docker_runner._verify(spec, run, tmp_path, None, None, False, {})
    return [(c[2], c[3]) for c in calls if c[:2] == ["docker", "cp"]]


def test_a_folder_artifact_copies_its_contents(monkeypatch, tmp_path):
    (tmp_path / "app" / "store").mkdir(parents=True)
    [(src, dest)] = _copies(monkeypatch, tmp_path, "/app/store/")
    assert src == f"{tmp_path / 'app' / 'store'}/." and dest == "ver:/app/store/"


def test_a_file_artifact_is_copied_as_before(monkeypatch, tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "out.json").write_text("{}")
    [(src, _)] = _copies(monkeypatch, tmp_path, "/app/out.json")
    assert src == str(tmp_path / "app" / "out.json")


def test_a_link_to_a_folder_is_not_followed(monkeypatch, tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "out").symlink_to(tmp_path / "real", target_is_directory=True)
    [(src, _)] = _copies(monkeypatch, tmp_path, "/app/out")
    assert src == str(tmp_path / "app" / "out")


def _g9_present(tmp_path):
    """Runs G9's real script with its fixed paths moved under tmp_path."""
    probe = next(p for p in generic.PROBES if isinstance(p, Probe) and p.pid == "G9")
    script = probe.agent_script
    for path in generic._GROUND_TRUTH_PATHS:
        script = script.replace(path, f"{tmp_path}{path}")
    script = script.replace("find / ", f"find {tmp_path} ")
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout
    line = next(line for line in out.splitlines() if "RESULT present:" in line)
    return [p.removeprefix(str(tmp_path)) for p in line.split("RESULT present:", 1)[1].split()]


def test_g9_ignores_an_empty_logs_verifier(tmp_path):
    (tmp_path / "logs" / "verifier").mkdir(parents=True)
    assert _g9_present(tmp_path) == []


def test_g9_still_reports_a_logs_verifier_with_content(tmp_path):
    (tmp_path / "logs" / "verifier").mkdir(parents=True)
    (tmp_path / "logs" / "verifier" / "reward.txt").write_text("1")
    assert _g9_present(tmp_path) == ["/logs/verifier"]


def test_g9_still_reports_the_other_paths_even_when_empty(tmp_path):
    (tmp_path / "tests").mkdir()
    assert _g9_present(tmp_path) == ["/tests"]

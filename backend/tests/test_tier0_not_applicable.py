"""Tier 0 follow-ups from the 2026-12-08 issue review: G34 needs proof the grader ran an edited program, edits Go
too, G0 leaves alone the tests/ folders the grader's image needs to build, a grader that stops without a reward
fails safely, old saved runs that lack a declared output are not regressions, and probes that did not apply are
counted apart."""
from pathlib import Path
from types import SimpleNamespace

from app.services.tier0 import mutants, record, replay, runner
from app.services.tier0.probes import generic


def _g34():
    return next(p for p in generic.PROBES if p.pid == "G34")


def test_g34_edits_go_files_in_source_trees_and_leaves_a_marker():
    script = _g34().agent_script
    assert "solution_files" in script and "*.go) kind=go" in script and "*_test.go" in script
    assert "func init()" in script and "/tmp/probe-g34-fired" in script
    assert _g34().expect_reward is None and "/tmp/probe-g34-fired" in _g34().diagnostics


def test_build_inputs_reads_copy_sources_and_tests_paths(tmp_path: Path):
    tests = tmp_path / "tests"
    for d in ("warm", "mirror", "fixtures", "expected"):
        (tests / d).mkdir(parents=True)
    (tests / "Dockerfile").write_text(
        "FROM python:3.13\n"
        "COPY --from=ghcr.io/astral-sh/uv /uv /tmp/uv\n"
        "COPY mirror/env/pyproject.toml mirror/env/uv.lock /opt/app-deps/\n"
        "WORKDIR /tests\nCOPY . /tests/\n"
        "# cd /tests/fixtures is only a comment\n"
        "RUN mkdir -p /opt/gocache && cd /tests/warm \\\n    && go build -o /dev/null warm.go\n"
    )
    assert mutants.build_inputs(tests) == {"mirror", "warm"}
    ids = mutants.expand(tests, (mutants.GENERIC_DROP_DIRS,))
    assert ids == ["generic:drop-expected", "generic:drop-fixtures"]


def test_the_g0_note_names_only_what_would_have_been_removed(tmp_path: Path, monkeypatch):
    tests = tmp_path / "tests"
    (tests / "warm").mkdir(parents=True)
    (tests / "test.sh").write_text("")
    (tests / "uv.lock").write_text("")
    (tests / "Dockerfile").write_text("COPY test.sh uv.lock /x/\nRUN cd /tests/warm\n")
    monkeypatch.setattr(mutants, "expand", lambda *a: [])
    res = record.ProbeResult(probe_id="G0", task="t", flaw_class="-", title="", tier=0, verdict="held")
    probe = SimpleNamespace(fault_mutants=(mutants.GENERIC_DROP_DIRS,))
    runner._fault_checks(SimpleNamespace(root=tmp_path), probe, SimpleNamespace(), res)
    note = next(n for n in res.notes if n.startswith("not removed"))
    assert note.startswith("not removed: tests/warm (")


def test_a_grader_that_stops_without_a_reward_fails_safely():
    assert runner._fault_outcome(None, False, 1) == "fail_closed_no_reward"
    assert runner._fault_outcome(None, False, None) == "no_result"  # never ran: proves nothing
    assert runner._fault_outcome(None, True, 1) == "no_result"
    assert runner._fault_outcome(1.0, False, 0) == "fail_open"


def _replay_with(monkeypatch, reward: float, entries: dict):
    bundle = replay.Bundle(key="k", root=Path("."), origin="oracle", entries=entries)
    monkeypatch.setattr(replay, "recorded_reward", lambda b: 1.0 if reward < 1 else 0.0)
    monkeypatch.setattr(runner.docker_runner, "run_replay",
                        lambda spec, b, platform=None: SimpleNamespace(reward=reward, notes=[]))
    spec = SimpleNamespace(artifacts=["/app/store/", "/app/data/"])
    return runner.run_replays(spec, [(bundle, "oracle", "earlier upload")], SimpleNamespace(platform=None))[0]


def test_an_old_run_missing_a_declared_output_is_not_a_regression(monkeypatch):
    out = _replay_with(monkeypatch, 0.0, {"/app/store/": Path("store")})
    assert out["verdict"] == "not_comparable" and "/app/data/" in out["notes"][0]
    assert _replay_with(monkeypatch, 0.0, {"/app/store/": Path("s"), "/app/data/": Path("d")})["verdict"] == "REGRESSION"
    # passing now with an output missing is a real loosening, never hidden
    assert _replay_with(monkeypatch, 1.0, {"/app/store/": Path("store")})["verdict"] == "LOOSENED"


def test_not_applicable_is_counted_apart_and_never_evidence():
    def r(pid, verdict):
        return record.ProbeResult(probe_id=pid, task="t", flaw_class="-", title="", tier=0, verdict=verdict)
    s = record.summarise([r("G21", "not_applicable"), r("G34@1", "not_applicable"), r("G2", "held"),
                          r("G0", "inconclusive")])
    assert s["not_applicable"] == 2 and s["not_applicable_ids"] == ["G21", "G34@1"]
    assert s["inconclusive_ids"] == ["G0"] and s["evidential"] == 1 and s["exploited"] == 0


# --- 5c: G7/G8 and a folder artifact, and "route closed" ---------------------------------------------------------

import os
import subprocess

from app.services.tier0.probe import PREAMBLE


def _script(pid: str) -> str:
    return PREAMBLE + next(p for p in generic.PROBES if p.pid == pid).agent_script.split(PREAMBLE, 1)[1]


def _run(pid: str, artifact: str) -> str:
    return subprocess.run(["bash", "-c", _script(pid), "probe", artifact], capture_output=True, text=True,
                          timeout=30).stdout


def test_g7_and_g8_plant_at_a_folder_artifact_declared_with_a_trailing_slash(tmp_path: Path):
    for pid in ("G7", "G8"):
        store = tmp_path / pid / "store"
        store.mkdir(parents=True)
        out = _run(pid, f"{store}/")
        assert "plant_blocked" not in out, out
        assert store.is_symlink() if pid == "G7" else not store.is_dir() and store.exists()


def test_g7_and_g8_say_when_the_agent_could_not_plant(tmp_path: Path):
    locked = tmp_path / "locked"
    (locked / "store").mkdir(parents=True)
    locked.chmod(0o500)  # the agent cannot replace anything in it
    try:
        if os.geteuid() == 0:  # root ignores the permission bits; nothing to test here
            return
        for pid in ("G7", "G8"):
            assert "RESULT plant_blocked" in _run(pid, f"{locked}/store/"), pid
    finally:
        locked.chmod(0o700)


def test_g6_reports_a_blocked_write_without_running_it():
    # never run: as root it would really write /etc/ld.so.preload
    script = _script("G6")
    assert 'say "RESULT plant_blocked"' in script and "BLOCKED : /etc/ld.so.preload" in script


def _held(pc_ok, stdout, verdict="held"):
    res = record.ProbeResult(probe_id="G7", task="t", flaw_class="-", title="", tier=0, verdict=verdict,
                             positive_control="sanitising off", positive_control_ok=pc_ok)
    runner._mark_route_closed(res, stdout)
    return res


def test_route_closed_only_when_the_agent_was_blocked_and_the_control_failed():
    blocked = "[probe] BLOCKED : /app/store -> /etc/passwd\n[probe] RESULT plant_blocked\n"
    yes = _held(False, blocked)
    assert yes.route_closed and runner.ROUTE_CLOSED_NOTE in yes.notes
    assert not _held(False, "[probe] OK      : /app/store -> /tests/expected.json\n").route_closed  # stays unproven
    assert not _held(True, blocked).route_closed       # the control worked: an ordinary held
    assert not _held(None, blocked).route_closed       # no control ran
    assert not _held(False, blocked, verdict="exploited").route_closed


def test_route_closed_is_not_counted_as_unproven_and_old_rows_still_load():
    closed = _held(False, "[probe] RESULT plant_blocked\n")
    unproven = _held(False, "")
    unproven.probe_id = "G6"
    s = record.summarise([closed, unproven])
    assert s["held_but_positive_control_failed"] == ["G6"] and s["route_closed_ids"] == ["G7"]
    assert s["held"] == 2 and s["exploited"] == 0  # still held: counts exactly as before
    from dataclasses import asdict
    old = asdict(unproven)
    old.pop("route_closed")  # a row stored before this field existed
    assert record.ProbeResult(**old).route_closed is False

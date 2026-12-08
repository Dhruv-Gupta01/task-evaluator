"""Parallel runs: the backend-wide container slots, the hung-trial stop, parallel Tier 0 probes and
per-job task copies (task 73: 17 h in a row on a 12-thread, 16 GB laptop)."""

import asyncio
import threading
import time
from pathlib import Path

import pytest

from app.services import container_slots, harbor_runner
from app.services.tier0 import runner as tier0_runner


@pytest.fixture(autouse=True)
def _slots(monkeypatch):
    s = container_slots.settings
    monkeypatch.setattr(s, "max_containers", 3)
    monkeypatch.setattr(s, "container_start_gap_sec", 0)
    monkeypatch.setattr(s, "min_free_memory_mb", 0)
    monkeypatch.setattr(container_slots, "_POLL_SEC", 0.01)
    container_slots._reset_for_tests()
    yield
    container_slots._reset_for_tests()


def test_never_more_than_the_limit_at_once():
    peak = 0
    active = 0
    lock = threading.Lock()

    async def job():
        nonlocal peak, active
        async with container_slots.slots(1):
            with lock:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.03)
            with lock:
                active -= 1

    async def main():
        await asyncio.gather(*(job() for _ in range(8)))

    asyncio.run(main())
    assert peak == 3
    assert container_slots.in_use() == 0


def test_exclusive_waits_for_everything_and_blocks_the_rest():
    order: list[str] = []

    async def single(name, hold):
        async with container_slots.slots(1):
            order.append(f"{name}+")
            await asyncio.sleep(hold)
            order.append(f"{name}-")

    async def alone():
        async with container_slots.slots(None) as granted:
            assert granted == 3
            order.append("stress+")
            await asyncio.sleep(0.02)
            order.append("stress-")

    async def main():
        a = asyncio.create_task(single("a", 0.05))
        await asyncio.sleep(0.01)
        s = asyncio.create_task(alone())
        await asyncio.sleep(0.01)
        b = asyncio.create_task(single("b", 0.01))  # queued behind the exclusive request
        await asyncio.gather(a, s, b)

    asyncio.run(main())
    assert order.index("a-") < order.index("stress+")
    assert order.index("stress-") < order.index("b+")


def test_request_larger_than_limit_is_clamped():
    async def main():
        async with container_slots.slots(10) as granted:
            return granted

    assert asyncio.run(main()) == 3


def test_low_memory_holds_a_second_start_but_never_the_first(monkeypatch):
    monkeypatch.setattr(container_slots.settings, "min_free_memory_mb", 5120)
    monkeypatch.setattr(container_slots, "available_memory_mb", lambda: 1000)
    started = []

    async def main():
        async with container_slots.slots(1):  # nothing else running: goes ahead despite low memory
            started.append(1)
            second = asyncio.create_task(_take())
            await asyncio.sleep(0.05)
            assert not second.done()  # waits: another container runs and memory is low
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second
        assert container_slots.status()["waiting"] == 0  # a cancelled waiter leaves the queue

    async def _take():
        async with container_slots.slots(1):
            started.append(2)

    asyncio.run(main())
    assert started == [1]


def test_no_gap_when_nothing_else_runs(monkeypatch):
    monkeypatch.setattr(container_slots.settings, "container_start_gap_sec", 5)

    async def main():
        t0 = time.monotonic()
        for _ in range(3):
            async with container_slots.slots(1):
                pass
        return time.monotonic() - t0

    assert asyncio.run(main()) < 1


def test_start_gap_between_overlapping_starts(monkeypatch):
    monkeypatch.setattr(container_slots.settings, "container_start_gap_sec", 0.2)
    starts = []

    def worker():
        with container_slots.slots_blocking(1):
            starts.append(time.monotonic())
            time.sleep(0.3)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(starts) == 2
    assert abs(starts[1] - starts[0]) >= 0.19


def test_blocking_waiter_stops_when_asked():
    async_hold = threading.Event()
    release = threading.Event()

    def holder():
        with container_slots.slots_blocking(None):
            async_hold.set()
            release.wait(2)

    t = threading.Thread(target=holder)
    t.start()
    async_hold.wait(2)
    with pytest.raises(InterruptedError):
        with container_slots.slots_blocking(1, should_stop=lambda: True):
            pass
    release.set()
    t.join()
    assert container_slots.status()["waiting"] == 0


# ---- hung trials -----------------------------------------------------------------------------


@pytest.fixture
def hang_settings(monkeypatch):
    monkeypatch.setattr(harbor_runner.settings, "hung_trial_grace_sec", 600)
    monkeypatch.setattr(harbor_runner.settings, "hung_trial_build_allowance_sec", 1800)


def _trial(tmp_path, grader_started=False):
    d = tmp_path / "attempt-1-task__abc"
    (d / "verifier").mkdir(parents=True)
    if grader_started:
        (d / "verifier" / "test-stdout.txt").write_text("running")
    return d


def test_task_73_hang_is_caught(tmp_path, hang_settings):
    # 30-min agent limit, still in the agent phase 4 hours in (what task 73's Tier 1 attempt 1 did).
    d = _trial(tmp_path)
    reason = harbor_runner.hung_trial_reason(d, 4 * 3600, 1800, 5400, None, 360)
    assert reason and "hung" in reason and "30-min agent limit" in reason


def test_no_hang_within_allowances(tmp_path, hang_settings):
    d = _trial(tmp_path)
    # build 1800 + install 360 + agent 1800 + grace 600 = 4560 s
    assert harbor_runner.hung_trial_reason(d, 4500, 1800, 5400, None, 360) is None
    assert harbor_runner.hung_trial_reason(d, 4600, 1800, 5400, None, 360)


def test_grader_running_gets_its_own_limit(tmp_path, hang_settings):
    d = _trial(tmp_path, grader_started=True)
    assert harbor_runner.hung_trial_reason(d, 4600, 1800, 5400, None, 360) is None
    assert harbor_runner.hung_trial_reason(d, 4560 + 5400 + 1, 1800, 5400, None, 360)


def test_task_build_limit_widens_the_allowance(tmp_path, hang_settings):
    d = _trial(tmp_path)
    assert harbor_runner.hung_trial_reason(d, 6000, 1800, 5400, 3600, 360) is None


def test_hang_check_off_or_unknown_limit(tmp_path, monkeypatch, hang_settings):
    d = _trial(tmp_path)
    assert harbor_runner.hung_trial_reason(d, 10**6, None, 5400, None, 360) is None
    monkeypatch.setattr(harbor_runner.settings, "hung_trial_grace_sec", 0)
    assert harbor_runner.hung_trial_reason(d, 10**6, 1800, 5400, None, 360) is None


def test_toml_limits(tmp_path):
    t = tmp_path / "task.toml"
    t.write_text('[agent]\ntimeout_sec = 1800\n[verifier]\ntimeout_sec = 600.0\n[environment]\nbuild_timeout_sec = 900\n')
    assert harbor_runner._toml_limits(t) == (1800.0, 600.0, 900.0)
    assert harbor_runner._toml_limits(tmp_path / "missing.toml") == (None, None, None)


# ---- per-job task copies ---------------------------------------------------------------------


def test_each_job_gets_its_own_copy_and_it_is_removed(tmp_path, monkeypatch):
    task = tmp_path / "task"
    task.mkdir()
    (task / "task.toml").write_text("[agent]\ntimeout_sec = 60\n")
    seen = []

    async def fake_run_job(task_root, agent, jobs_dir, job_name, timeout_sec, copy_dir, **kw):
        copy_dir.mkdir(parents=True)
        seen.append(copy_dir)
        await asyncio.sleep(0.01)
        assert copy_dir.exists()
        return harbor_runner.HarborJobResult(trials=[], error=None)

    monkeypatch.setattr(harbor_runner, "_run_job", fake_run_job)
    jobs = tmp_path / "runs" / "oracle" / "harbor"

    async def main():
        await asyncio.gather(
            harbor_runner.run_job(task, "oracle", jobs, "oracle-a", 60),
            harbor_runner.run_job(task, "oracle", jobs, "oracle-b", 60),
        )

    asyncio.run(main())
    assert len(set(seen)) == 2
    assert all(p.name.endswith("-task") for p in seen)
    assert not any(p.exists() for p in seen)


# ---- Tier 0 on several workers -----------------------------------------------------------------


class _P:
    def __init__(self, pid, kind="attack"):
        self.pid, self.kind = pid, kind


def test_tier0_workers_run_side_by_side_and_keep_order(monkeypatch):
    active = 0
    peak = 0
    lock = threading.Lock()
    reported = []

    def fake_run_one(spec, probe, opts):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return probe.pid

    monkeypatch.setattr(tier0_runner, "run_one", fake_run_one)
    for name in ("fill_task_names", "expand_per_artifact", "expand_per_solution"):
        monkeypatch.setattr(tier0_runner, name, lambda probes, spec: probes)
    probes = [_P("G13", "control")] + [_P(f"G{i}") for i in range(1, 9)]
    opts = tier0_runner.Options(workers=3)
    out = tier0_runner.run_suite(None, probes, opts, on_result=lambda i, n, r: reported.append((i, n, r)))
    assert out == [p.pid for p in probes]
    assert reported[0][2] == "G13"  # the control runs first, alone
    assert sorted(i for i, _, _ in reported) == list(range(1, 10))
    assert peak == 3


def test_tier0_one_worker_is_the_old_order(monkeypatch):
    calls = []
    monkeypatch.setattr(tier0_runner, "run_one", lambda spec, p, opts: calls.append(p.pid) or p.pid)
    for name in ("fill_task_names", "expand_per_artifact", "expand_per_solution"):
        monkeypatch.setattr(tier0_runner, name, lambda probes, spec: probes)
    probes = [_P("G1"), _P("G13", "control"), _P("G2")]
    assert tier0_runner.run_suite(None, probes, tier0_runner.Options()) == ["G13", "G1", "G2"]
    assert calls == ["G13", "G1", "G2"]


def test_settings_defaults_keep_the_old_behaviour():
    from app.config import Settings

    s = Settings(_env_file=None)
    assert s.max_containers == 1
    assert s.cheat_trial_attempt_timeout_sec == 1800
    assert s.hung_trial_grace_sec == 600


def test_run_job_stops_a_trial_that_never_returns(tmp_path, monkeypatch):
    """End to end with a fake `harbor` that starts a trial (empty verifier/ folder), ignores SIGINT and never
    exits: the watchdog must stop it, kill it, remove its containers and say why."""
    fake = tmp_path / "harbor"
    fake.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--version\" ]; then echo 0.27.0; exit 0; fi\n"
        "trap '' INT\n"
        "while [ $# -gt 0 ]; do case \"$1\" in --jobs-dir) J=$2; shift;; --job-name) N=$2; shift;; esac; shift; done\n"
        "mkdir -p \"$J/$N/attempt-1-task__xyz/verifier\"\n"
        "while true; do sleep 1; done\n"
    )
    fake.chmod(0o755)
    task = tmp_path / "task"
    (task / "environment").mkdir(parents=True)
    (task / "task.toml").write_text("[agent]\ntimeout_sec = 1\n[verifier]\ntimeout_sec = 1\n")
    (task / "instruction.md").write_text("x")
    s = harbor_runner.settings
    monkeypatch.setattr(s, "harbor_bin", str(fake))
    monkeypatch.setattr(s, "hung_trial_grace_sec", 1)
    monkeypatch.setattr(s, "hung_trial_build_allowance_sec", 0)
    monkeypatch.setattr(s, "harbor_network_mode", "")
    monkeypatch.setattr(s, "agent_timeout_sec", 0)
    monkeypatch.setattr(harbor_runner, "_POLL_INTERVAL_SEC", 0.2)
    monkeypatch.setattr(harbor_runner, "_COST_CHECK_INTERVAL_SEC", 0.2)
    monkeypatch.setattr(harbor_runner, "_SHUTDOWN_GRACE_SEC", 1)
    monkeypatch.setattr(harbor_runner, "_probe_container", lambda d: None)
    monkeypatch.setattr(harbor_runner, "_harbor_version", lambda: "0.27.0")
    removed = []
    monkeypatch.setattr(harbor_runner, "_remove_trial_containers", lambda d: removed.append(d.name) or 1)

    t0 = time.monotonic()
    result = asyncio.run(
        harbor_runner.run_job(task, "oracle", tmp_path / "jobs", "job-1", 600, agent_setup_timeout_sec=1)
    )
    assert time.monotonic() - t0 < 30
    assert result.error and "treated as hung" in result.error
    assert removed == ["attempt-1-task__xyz"]
    assert container_slots.in_use() == 0


@pytest.mark.parametrize("version,flag", [
    ("0.26.0", "--n-attempts"), ("0.27.0", "--n-attempts"), ("0.28.0", "--n-samples"),
    ("0.28.1", "--n-samples"), ("0.30.2", "--n-samples"), ("unknown (harbor CLI not found)", "--n-attempts"),
])
def test_trial_count_flag_follows_the_harbor_version(monkeypatch, version, flag):
    monkeypatch.setattr(harbor_runner, "_harbor_version", lambda: version)
    assert harbor_runner._samples_flag() == flag


def test_cpu_load_oracle_may_run_once_per_solution_but_the_gate_needs_three(tmp_path):
    from fastapi import HTTPException
    from app.routers import submissions as router
    import asyncio, inspect

    src = inspect.getsource(router.trigger_oracle)
    assert "min_runs = 1 if stress else solution_variants.MIN_RUNS" in src

    class _Db:  # a request the guard rejects before any database use
        pass

    with pytest.raises(HTTPException) as e:
        asyncio.run(router.trigger_oracle("x", n=2, stress=False, db=_Db()))
    assert "between 3 and" in e.value.detail
    with pytest.raises(HTTPException) as e:
        asyncio.run(router.trigger_oracle("x", n=0, stress=True, db=_Db()))
    assert "between 1 and" in e.value.detail


def test_a_refused_cleanup_never_loses_the_jobs_result(tmp_path, monkeypatch):
    task = tmp_path / "task"
    task.mkdir()
    (task / "task.toml").write_text("[agent]\ntimeout_sec = 60\n")
    done = harbor_runner.HarborJobResult(trials=[], error="kept")

    async def fake_run_job(*args, **kw):
        return done

    def refuse(self, missing_ok=False):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(harbor_runner, "_run_job", fake_run_job)
    monkeypatch.setattr(Path, "unlink", refuse)
    assert asyncio.run(harbor_runner.run_job(task, "oracle", tmp_path / "runs" / "p1", "job-a", 60)) is done


def test_the_saved_container_limit_wins_and_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(container_slots.settings, "storage_dir", tmp_path)
    monkeypatch.setattr(container_slots.settings, "max_containers", 1)
    container_slots._reset_for_tests()
    assert container_slots.limit() == 1 and container_slots.status()["saved"] is None
    container_slots.set_limit(3)
    assert container_slots.limit() == 3
    container_slots._saved.clear()  # as after a restart: read from the file again
    assert container_slots.limit() == 3 and container_slots.status()["saved"] == 3
    import pytest

    for bad in (0, container_slots.MAX_LIMIT + 1):
        with pytest.raises(ValueError):
            container_slots.set_limit(bad)
    container_slots._reset_for_tests()


def test_the_oracle_is_served_before_other_waiters(monkeypatch, tmp_path):
    monkeypatch.setattr(container_slots.settings, "storage_dir", tmp_path)
    monkeypatch.setattr(container_slots.settings, "container_start_gap_sec", 0)
    monkeypatch.setattr(container_slots.settings, "max_containers", 1)
    container_slots._reset_for_tests()
    order = []

    async def main():
        holder = asyncio.Event()

        async def hold():
            async with container_slots.slots(1):
                holder.set()
                await asyncio.sleep(0.05)

        async def want(name, first):
            if first:
                container_slots.PRIORITY.set(True)
            async with container_slots.slots(1):
                order.append(name)

        monkeypatch.setattr(container_slots, "_POLL_SEC", 0.01)
        h = asyncio.create_task(hold())
        await holder.wait()
        tasks = [asyncio.create_task(want("tier0", False)), asyncio.create_task(want("fresh", False))]
        await asyncio.sleep(0.01)
        tasks.append(asyncio.create_task(want("oracle", True)))
        await asyncio.gather(h, *tasks)

    asyncio.run(main())
    assert order[0] == "oracle"
    container_slots._reset_for_tests()

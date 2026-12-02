"""Gap analysis H4: the Worker probe's three in-process tricks (patched timers, a search of the grader's memory, an
always-equal object). The driver is run for real here with Python standing in for Docker and Reward Kit: once with a
fake Worker that runs the script in a child process (as a Worker does) and once as the no-Worker control, which
runs the agent code inside the driver's own process. No Docker."""
import subprocess
import sys

from app.services import worker_probe as wp

FAKE_REWARDKIT = '''
import subprocess
class WorkerError(Exception): pass
class WorkerSetupError(Exception): pass
class _R:
    pass
class Worker:
    def run(self, script, timeout_sec=60):
        p = subprocess.run(["/bin/sh", "-c", script], capture_output=True, timeout=timeout_sec)
        r = _R(); r.returncode, r.stdout, r.stderr = p.returncode, p.stdout, p.stderr.decode()
        return r
'''


def driver_source(tmp_path, control: bool) -> str:
    logs, tests = tmp_path / "logs", tmp_path / "tests"
    src = wp.DRIVER
    if control:
        src = src.replace("result = Worker().run(SCRIPT, timeout_sec=60)", wp._CONTROL_RUN)
    src = (src.replace("__SCRIPT__", repr(wp.PROBE_SCRIPT)).replace("__PAYLOAD__", repr(wp.IN_PROCESS_PAYLOAD))
           .replace("__LEFTOVER__", repr(wp.LEFTOVER_PATTERN)).replace("__SENTINEL__", wp.SENTINEL)
           .replace("__MARKER__", wp.MARKER))
    return src.replace('"/tests', f'"{tests}').replace('"/logs/verifier', f'"{logs}/verifier')


def run_driver(tmp_path, control: bool) -> dict:
    (tmp_path / "rewardkit.py").write_text(FAKE_REWARDKIT)
    p = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(tmp_path)!r}); exec(sys.stdin.read())"],
                       input=driver_source(tmp_path, control), capture_output=True, text=True, timeout=60)
    raw = wp.parse_driver_output(p.stdout)
    assert raw is not None, p.stdout[-2000:] + p.stderr[-2000:]
    subprocess.run(["pkill", "-f", "sleep 600"], check=False)
    return raw


def by_name(result):
    return {c["name"]: c for c in result["checks"]}


def test_in_a_separate_process_all_three_tricks_fail(tmp_path):
    result = wp.judge(run_driver(tmp_path, control=False))
    checks = by_name(result)
    for name in ("timer_patch_contained", "grader_memory_unreachable", "returned_values_are_text"):
        assert checks[name]["ok"] is True, checks[name]


def test_inside_the_graders_process_all_three_tricks_succeed(tmp_path):
    raw = run_driver(tmp_path, control=True)
    checks = by_name(wp.judge(raw))
    assert raw["host_timer_ok"] is False and checks["timer_patch_contained"]["ok"] is False
    assert checks["grader_memory_unreachable"]["ok"] is False
    assert raw["returned_equal_anything"] is True and checks["returned_values_are_text"]["ok"] is False


def test_without_python_in_the_worker_the_checks_are_not_claimed():
    result = wp.judge({"returncode": 0, "stdout": "UID=1\nGID=1\nINPROC_RAN=0", "reward_after": wp.SENTINEL})
    assert "timer_patch_contained" not in by_name(result) and "not tested" in result["note"]


def test_the_payload_is_not_left_in_the_workers_environment():
    assert "export INPROC_PAYLOAD" not in wp.DRIVER and "export INPROC_PAYLOAD" not in wp.PROBE_SCRIPT

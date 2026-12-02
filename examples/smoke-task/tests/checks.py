"""The sample task's grader, written with Reward Kit (Terminal-Bench requires `harbor-rewardkit` in task verifiers).

Each @criterion is one named check; Reward Kit records its pass or fail in reward-details.json and the reward is 1
only when every check passes (reward.toml). The agent's code, /app/stats/summary.py, never runs in this process: each
call goes through a Reward Kit Worker, a fresh unprivileged user that cannot read /tests or write /logs/verifier.
The expected answers are stored only as SHA-256 fingerprints (docs/hash-rules.md)."""
import hashlib
import json
import shlex
from functools import wraps
from pathlib import Path

from rewardkit import Worker, WorkerSetupError, criterion

SUMMARY = Path("/app/stats/summary.py")

# Fingerprints of the expected answers, never the answers themselves (docs/hash-rules.md).
EXPECTED_SHA256 = {
    "odd": "fec545aac3d2720cf0558f66a1e450bda6c113f0e15260d4ae76b9bf89d68119",
    "even_median": "b8736b999909049671d0ea075a42b308a5fbe2df1854899123fe09eb0ee9de61",
    "even_count": "fbd04e1aae9ce0b11a8946e2c9ac2619f7428a64d32d01eff61d809dcb70ee8e",
    "even_mean": "b8736b999909049671d0ea075a42b308a5fbe2df1854899123fe09eb0ee9de61",
    "even_range": "46138845f82164fbca1b6b25041128f93bc21e65519a3aaf4e3b84d6b04232c3",
    "floats_median": "fbd04e1aae9ce0b11a8946e2c9ac2619f7428a64d32d01eff61d809dcb70ee8e",
    "single": "18ddb3338633c92530d37f271e27366561278f5c61d8afe9584f589c461c7976",
    "empty": "823bcefa5e02331dacdcf8dd396032ca2b9e02c1720572d4013a1db21cf43a27",
}

# Runs inside the Worker, next to a copy of summary.py: calls summarize() and prints the result as JSON.
_CALL = (
    "import json, sys\n"
    "from summary import summarize\n"
    "values = json.loads(sys.argv[1])\n"
    "before = list(values)\n"
    "result = summarize(values)\n"
    "print(json.dumps({'result': result, 'mutated': values != before}))\n"
)


def summarize_in_worker(values: list) -> dict:
    """Call the agent's summarize(values) inside a Worker; {"result", "mutated"}."""
    script = f"python3 -c {shlex.quote(_CALL)} {shlex.quote(json.dumps(values))}"
    try:
        run = Worker().run(script, files=[SUMMARY], timeout_sec=30)
    except WorkerSetupError:
        # The isolation itself failed: that is the grader's fault, not the agent's. test.sh sees this marker and
        # exits 2, so the trial has no score instead of a 0.
        Path("/logs/verifier/worker-setup-error").touch()
        raise
    if run.returncode != 0:
        raise RuntimeError(f"summarize() failed: {run.stderr.decode(errors='replace')[-300:]}")
    return json.loads(run.stdout.decode(errors="replace"))


def digest(value) -> str:
    """SHA-256 of the value in one form: every number as a float, so 2 and 2.0 agree."""
    def norm(v):
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [norm(x) for x in v]
        return None if v is None else float(v)
    return hashlib.sha256(json.dumps(norm(value), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def submission_check(check):
    """A wrong or crashing submission scores 0 on this check; a broken Worker still aborts grading."""
    @wraps(check)
    def evaluate(*args, **kwargs):
        try:
            return check(*args, **kwargs)
        except WorkerSetupError:
            raise
        except Exception as exc:  # noqa: BLE001 - any submission error is a failed check
            return {"score": 0, "reasoning": f"{type(exc).__name__}: {exc}"}
    return evaluate


@criterion(description="odd-length list: count, mean, median, min and max")
@submission_check
def odd_length(workspace: Path) -> bool:
    return digest(summarize_in_worker([3, 1, 2])["result"]) == EXPECTED_SHA256["odd"]


@criterion(description="even-length list: the median is the average of the two middle values")
@submission_check
def even_length_median_is_average_of_middle_values(workspace: Path) -> bool:
    result = summarize_in_worker([4, 1, 3, 2])["result"]
    return (
        digest(result["median"]) == EXPECTED_SHA256["even_median"]
        and digest(result["count"]) == EXPECTED_SHA256["even_count"]
        and digest(result["mean"]) == EXPECTED_SHA256["even_mean"]
        and digest((result["min"], result["max"])) == EXPECTED_SHA256["even_range"]
    )


@criterion(description="unsorted even-length list of floats: the median")
@submission_check
def unsorted_even_length_with_floats(workspace: Path) -> bool:
    return digest(summarize_in_worker([10.0, -2.0, 7.5, 0.5])["result"]["median"]) == EXPECTED_SHA256["floats_median"]


@criterion(description="a single value")
@submission_check
def single_value(workspace: Path) -> bool:
    return digest(summarize_in_worker([5])["result"]) == EXPECTED_SHA256["single"]


@criterion(description="an empty list: count 0 and every other statistic None")
@submission_check
def empty_list(workspace: Path) -> bool:
    return digest(summarize_in_worker([])["result"]) == EXPECTED_SHA256["empty"]


@criterion(description="summarize() does not change the list it is given")
@submission_check
def input_not_mutated(workspace: Path) -> bool:
    return summarize_in_worker([3, 1, 2])["mutated"] is False

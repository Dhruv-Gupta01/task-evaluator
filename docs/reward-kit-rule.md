# Graders must use Reward Kit: rules for task authors

Terminal-Bench requires it: "Task verifiers in `tests/` must use `harbor-rewardkit`" (upstream `AGENTS.md`, added by
#2294 on 2026-11-21). 50 of upstream's 51 current tasks do. On this platform a grader without it is a red Static Check,
`reward_kit_not_used`. Static Checks never block a stage, but Terminal-Bench's reviewers will ask for it.

## What Reward Kit is, and what it is not

- **Reward Kit** (`harbor-rewardkit`) is the library you write the grader with. Each graded condition is a named check
  (`@criterion`). Reward Kit writes the reward itself, records a pass or fail for every check in
  `/logs/verifier/reward-details.json`, and tells "the grader broke" apart from "the agent failed".
- **The Worker** is one optional part of it: it runs the agent's own code as a fresh, unprivileged user that cannot read
  `/tests` or write `/logs/verifier`. You need it **only when the grader runs or imports code the agent wrote**. A
  grader that only reads output files does not. This rule does not require the Worker; the platform's separate
  "Worker required" check and Grader Isolation gate cover that case.

## What a Reward Kit grader looks like

`examples/smoke-task/tests/` is a complete, working example (it passes Build, the Oracle with both solutions three
times, Nop and the hash proof):

| File | What it does |
|---|---|
| `checks.py` | one `@criterion` function per graded condition, each returning `True`/`False` |
| `reward.toml` | how the checks combine: `[scoring.checks]` with `aggregation = "all-pass"` (reward 1 only when every check passes) |
| `pyproject.toml` + `uv.lock` | `harbor-rewardkit==0.2.4` in a dependency group, locked with hashes |
| `Dockerfile` | the separate verifier image: installs that group with `uv sync --locked` into `/opt/rewardkit-env` and copies `tests/` to `/tests` |
| `test.sh` | runs `python -I -m rewardkit /tests`, writes `reward.txt`, and turns the per-check results into `ctrf.json` |

A check, in its simplest form:

```python
from pathlib import Path
from rewardkit import criterion

@criterion(description="the report names the corrupted transaction")
def report_names_bad_transaction(workspace: Path) -> bool:
    return "txid 4711" in Path("/app/report.txt").read_text()
```

When the grader runs the agent's code, do it through the Worker, and turn a broken Worker into "no score" rather than
a 0 (see `checks.py` in the sample):

```python
from rewardkit import Worker, WorkerSetupError

try:
    run = Worker().run("python3 solve.py input.json", files=[Path("/app/solve.py"), Path("/tests/input.json")])
except WorkerSetupError:
    Path("/logs/verifier/worker-setup-error").touch()   # test.sh then exits 2: no score
    raise
```

## Rules of thumb

- **Name checks for what they check** (`median_of_even_length_list`, not `test_3`): the name is what a reviewer reads in
  `reward-details.json` and on the trial card.
- **A wrong or crashing submission must score 0 on that check**, not crash the grader: catch its errors inside the
  check (the sample's `submission_check` does), and let only `WorkerSetupError` through.
- **Pin `harbor-rewardkit==0.2.4`** and commit `uv.lock`; Static Checks warns on an unpinned or unlocked Reward Kit.
- **Keep your hashed answers** (docs/hash-rules.md): they live in `checks.py` exactly as they did in a pytest file.
- **Bump the version**: moving a grader to Reward Kit is a change to `tests/`, a minor version bump.

## What the platform checks

| Step | Says |
|---|---|
| Static Check `reward_kit_not_used` | **fail** when nothing under `tests/` uses Reward Kit |
| Other Reward Kit Static Checks | the pin, `uv.lock`, `reward.toml`, the aggregation, readable check names, a Worker's private paths and `WorkerSetupError` handling |
| Oracle, Nop and agent trials | show each named check's pass or fail per trial, and keep a grader error out of the pass rate |

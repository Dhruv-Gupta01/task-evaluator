# Vendored: Terminal-Bench official static checks

Source: https://github.com/harbor-framework/terminal-bench
Path: `scripts/checks/check-*.sh`, `scripts/checks/check-cpu-threads.py`, `scripts/checks/check-lockfiles.py`, `scripts/checks/check_ai_detection.py`
Commit: `3ed8cf9397ba1fd5ae10968cfdc665427ce15c67` (2026-11-30)
License: Apache License 2.0 (see upstream repo's `LICENSE`)

Refreshed on 2026-12-02 from the 2026-11-16 pin (`bdf6034`) to upstream `3ed8cf9` (29 commits; the one
later commit, `def9e92`, touches no check or prompt). Six scripts changed upstream and were copied again:

- `check-pip-pinning.sh` (#2272): checks every install in a chained command (`pip install a==1 && pip install b`),
  not only the first.
- `check-separate-verifier.sh` (#2286): reads the real destination of a COPY/ADD of `tests/`, so a copy to the wrong
  place no longer passes.
- `check-verifier-tooling-baked.sh` (#2284): recognises quoted installs in `test.sh`.
- `check-task-fields.sh` (#2275): validates the taxonomy fields from the parsed `task.toml`, so quoting and
  indentation no longer fool it.
- `check-task-absolute-path.sh` (#2270): keeps findings for unquoted file names in `instruction.md`.
- `check-task-changelog.sh` (#2225): a new Change Log entry must keep the existing entries.

The new scripts parse TOML with `tomllib`, which needs Python 3.11+. They run with this backend's own interpreter
(`tb_static_checks._script_env` puts it first on PATH as `python3`), not the machine's: macOS's `/usr/bin/python3`
is 3.9 and fails them. Upstream's own tests for them (`test-pip-pinning.sh` 17/17, `test-separate-verifier-copy.sh`
16/16, `test-task-absolute-path.sh` 4/4, `test-task-changelog.sh`, `test-verifier-tooling-baked.sh` 16/16,
`test_task_fields_taxonomy.py` 8/8) all pass against these copies with that interpreter; they are not vendored.
Old against new on the 7 stored real tasks: no result changed. On upstream's own 51 `tasks/` at `3ed8cf9`: four now
fail `check-task-absolute-path` for a bare file name in the instruction (data-anonymization, formal-crypto,
glycan-ms2-elucidation, roy-polymorph-cn); upstream's CI checks only the tasks a PR changes, so those were never
re-checked. Every vendored script is byte-identical to `3ed8cf9` (ignoring line endings).

Refreshed on 2026-11-17 from the 2026-10-15 pin (`2e29ca9`) to upstream HEAD `bdf6034`
(the last change under `scripts/checks/` is `73d6279`, 2026-11-03). It brought in:

- `check-lockfiles.sh` + `check-lockfiles.py` (upstream #2107): every dependency
  install in a Dockerfile must come from a committed lockfile. A `pip install` needs a
  preceding `uv export --locked` and `--require-hashes --no-deps`; uv needs
  `--locked`; npm needs `npm ci`; Cargo `--locked`; conda an explicit lock file. It
  reads Dockerfiles without running them and needs PyYAML (the backend's own
  interpreter has it). That makes 29 `check-*.sh` scripts.

Every other vendored script is byte-identical to `bdf6034` (ignoring line endings).

Refreshed on 2026-10-19 from the 2026-09-28 pin (`1dcda87`), which brought in:

- `check-compose-volumes.sh` (upstream #1520): rejects every compose volume,
  named or bind. It replaces `check-compose-host-binds.sh`, which upstream
  removed and which is removed here too.
- `check-task-changelog.sh` (upstream #2193): a new Change Log entry must add,
  not replace, a line and must carry the task version as `X.Y.Z` after the PR
  link; with `PR_NUMBER` and `REPO_URL` set it must also link that PR. Neither
  variable is set here, so the PR-link part does not run on this platform.
- `check-cpu-threads.sh` + `check-cpu-threads.py`: an advisory scan of thread
  pool settings (OMP/MKL/OpenBLAS) against `[environment].cpus`. It prints
  `WARN` lines and exits 0, so its output is shown even when it passes.
- `check-image-digests.sh`: every `FROM` and compose `image:` must be digest
  pinned. It needs the `dockerfile-pin` CLI (upstream CI installs v1.5.0 from
  github.com/azu/dockerfile-pin). The backend installs it at startup when it is
  missing (`app/services/tools.py`, `AUTO_INSTALL_TOOLS`, default on), and
  `uv run python scripts/install_dockerfile_pin.py` does the same by hand; both put the same version, checked against its release sha256, in `backend/.tools/bin/`,
  which the checks add to PATH. Without it the check is reported as "not run" and
  the stage as incomplete, never as a pass.

Upstream's `test-*.sh`/`test-*.py` files test the checks themselves and
`rubric_review.py` drives their CI; neither is vendored. The canary change
discussed upstream (#2200/#2210) is not merged as of this commit, so
`check-canary.sh` is unchanged.

`check_ai_detection.py` (Layer 3 of Terminal-Bench's own three-layer AI-usage
detection -- see `docs/prompts/task-implementation.toml`'s `instruction_concision`
criterion for Layer 2, already run via the platform's Rubric Check "TB" option)
is genuinely NOT one of the `check-*.sh` scripts (29 since the 2026-11-17 refresh; `check-cpu-threads.py` and `check-lockfiles.py` are helpers their shell scripts call) and is NOT wired into any
of TB's own automatic CI workflows -- confirmed directly against their
`.github/workflows/`: it's optional, off by default, enabled only by adding a
step with a `GPTZERO_API_KEY` secret. It calls a real third-party service
(GPTZero, api.gptzero.me) to check `instruction.md` and `solution/solve.sh`
for AI-generated text (threshold 0.70 on `completely_generated_prob`), and
gracefully no-ops (prints a warning, exit 0) when `GPTZERO_API_KEY` isn't set
-- same behavior this platform's own wrapper (`app/services/ai_detection.py`)
relies on rather than reimplementing.

These are copied verbatim, unmodified, from the upstream repo at the commit
above. They're vendored (not cloned at runtime) so results are reproducible
and don't silently shift if upstream changes its check requirements — that
already happened once: an earlier manual run of these checks reported 25
checks all passing, but the actual current script set has 26 checks
(`check-no-cheat-dir.sh` wasn't in that report), and running all 26 here
found one genuine failure (`check-task-fields.sh`: the task's README is
missing an `Author:` line matching `task.toml`).

To update: re-clone the upstream repo, diff `scripts/checks/check-*.sh`
against this directory, and update the commit hash above.

This is separate from and does not replace `app/services/static_checks.py`,
which checks a different, platform-specific set of rules (instruction
formatting, Dockerfile hygiene) with almost no overlap with these.

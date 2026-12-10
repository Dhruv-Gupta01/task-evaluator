# Vendored: Terminal-Bench's `harbor lint` rules

Source: https://github.com/harbor-framework/terminal-bench
Paths: `scripts/lint/rules/` (copied verbatim to `rules/`) and the `[metadata.harbor.lint]`
section of `tasks/dataset.toml` (in `dataset.toml` here, with the rules path changed from
`../scripts/lint/rules` to `rules`; the rest of upstream's file lists tasks and authors, which
`harbor lint` does not read).
Commit: `d67599388f60e132642ea8b428f31a2f7e3268cc` (2026-12-09). The rules last changed upstream at
`39f943e` (2026-12-02).

## What this replaced

On 2026-12-02 (`c409b20`, PR #2930) upstream deleted its 29 bash `scripts/checks/check-*.sh`
scripts and moved the same rules into Python `harbor lint` rules, run by
`.github/workflows/lint-tasks.yml`. Two later fixes are in this copy: every finding that can have a
line has one (`39f943e`, #2939), and a bare file name next to an absolute directory is no longer
reported as an absolute path (`33e0049`, #2937). The platform used to run the bash scripts from
`vendor/tb_checks/scripts/` (last pinned at `3ed8cf9`); they were removed when this copy came in.

Old script to new rule:

- Same name, as `terminal-bench/<name>`: canary, compose-volumes, cpu-threads, dockerfile-platform,
  gpu-types, image-digests, instruction-headings, instruction-suffix, lockfiles, no-cheat-dir, nproc,
  pytest-version, resource-sizes, separate-verifier, task-absolute-path, task-changelog,
  task-fields, task-package-name, task-slug, task-timeout, test-file-references,
  trial-network-fetch.
- `check-allow-internet` and `check-no-allow-internet-true`: one rule, `terminal-bench/allow-internet`.
- `check-dockerfile-sanity`: its pinned-apt failure is `terminal-bench/apt-pinning`. Its two
  warnings (apt install without update, no apt list cleanup) were dropped upstream; the platform
  never showed them (it only showed lines starting `WARN `).
- To Harbor's built-in rules, which Static Checks' `harbor_lint` already reports:
  `check-pip-pinning` is `unpinned-python-dependency`, `check-verifier-tooling-baked` is
  `verifier-runtime-install`, `check-dockerfile-references` is `agent-image-test-leak`, and
  `check-test-sh-sanity` (a shared-verifier test.sh without uv isolation) is covered by
  `shared-verifier` (and by this platform's own `task_toml_format`, which fails shared mode).
- `image-digests` no longer needs the `dockerfile-pin` program: it is Python now, and Harbor's
  own `unpinned-image` reads the Dockerfiles and compose files.

## How the platform runs them

`app/services/tb_static_checks.py` copies the task into a temporary folder named after its
`[task] name` (task-slug and task-package-name read the folder name; `harbor lint` resolves
symlinks, so a link does not work) and runs `harbor lint <copy>/ --dataset dataset.toml
--dangerously-trust-dataset --output-format json` twice: once for the default rules (blocking
upstream) and once with `--select terminal-bench/cpu-threads`, the one opt-in rule (advisory: a
separate non-blocking job upstream, shown here as WARN lines on a passing rule). It keeps the
`terminal-bench/*` findings and `unpinned-image` (the one built-in upstream's dataset.toml turns
on); Harbor's other built-ins belong to Static Checks. If a run gives no answer (a rule raised, a
compose file Harbor cannot load, a timeout), each of its rules is run alone, so one broken rule is
"not run" and the others still report. Needs Harbor 0.28.0 or newer (`--dataset`).

`--dangerously-trust-dataset` runs these files as Python on this machine. They are read and pinned
here for that reason; do not point the platform at an unpinned upstream checkout.

`terminal-bench/task-changelog` only reports inside a git checkout of a pull request (it compares
with the base commit); on the platform's copy it never reports, as the bash script did not.

To update: `uv run python scripts/diff_vendored_checks.py` shows what changed upstream; copy
`scripts/lint/rules/*.py` over `rules/`, check `tasks/dataset.toml`'s lint section against
`dataset.toml`, and update the commit above.

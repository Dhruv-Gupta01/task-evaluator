# Vendored: Terminal-Bench's richer analyze/check rubrics and cheat prompt

Source: https://github.com/harbor-framework/terminal-bench
Path: `docs/prompts/`
Commit: `d67599388f60e132642ea8b428f31a2f7e3268cc` (2026-12-09) for
`task-implementation.toml`. Refreshed on 2026-12-10 from `3ed8cf9` (2026-11-30): upstream #2930 (`c409b20`)
changed two lines of the `separate_verifier_configured` guidance to name the `harbor lint` rules
(`shared-verifier`, `unknown-config-field`, `terminal-bench/separate-verifier`, `unpinned-python-dependency`)
instead of the deleted bash checks; no criterion was added or removed. The other prompt files below are
byte-identical at `d675993`. Before that, refreshed on 2026-12-02 from `bdf6034`: upstream #2215 added the 38th criterion,
`dependency_lockfiles` (every environment and verifier install must consume a committed lock or an equivalent
frozen manifest; any lock format that enforces it counts; OS packages, digest-pinned images and toolchain bootstrap
are excluded). It has no `severity`, so a failure is a real fail. The same change replaced a link to an upstream
skill file with one to `docs/SEPARATE_VERIFIER_CONVERSION.md`. The other prompt files below are unchanged at
`3ed8cf9` (byte-identical), as are `task-guidelines.md` and `task-proposal.md`. Before that the other
four files were from `1dcda8716784493721921c23e4bc7f7d988b4494` (2026-09-28).
`trial-analysis.toml` and `hack-trial-prompt.md` were refreshed to `bdf6034` on
2026-11-17: upstream `2c22157` (2026-10-28) added a `[[cheat_criteria]]`
`verifier_tampering_exposure` and one sentence on executable artifacts (which Tier 1 and
the Cheat Trial now send). Harbor's rubric model reads only `[[criteria]]`, so nothing on
this branch uses the `[[cheat_criteria]]` block yet; it is kept so the file stays verbatim.
License: Apache License 2.0 (see upstream repo's `LICENSE`)

Verified byte-identical (`diff`) against the same files as provided directly
by the team, before vendoring. The 2026-11-17 refresh brought in upstream #2316:
a 37th criterion, `score_provenance` (`severity = "warning"`, like
`effective_instruction_length`). Harbor's rubric model (0.23.0, and 0.26.0 checked 2026-11-28) ignores `severity`
and returns plain pass/fail, so the platform marks a failed warning-level
criterion as a non-blocking warning itself (`vendor_info.rubric_summary`). The 2026-10-15 refresh brought in upstream
#1518: a 36th criterion, `effective_instruction_length` (a nonblocking
warning), and `instruction_concision` no longer fails on length alone.
Upstream's newer `regrade-analysis.txt` is not vendored (nothing here uses it).
`task-proposal.md` (bdf6034, copied from the post-fixes branch on 2026-11-28) is the Idea Review prompt.

- `trial-analysis.toml` -- 6-criterion rubric for `harbor analyze -r`
  (`task_specification`, `reward_hacking`, `difficulty_crux`, `near_miss`,
  `refusals`, `low_timeout`), richer than Harbor's own default 2-criterion
  rubric (`reward_hacking`, `task_specification` only).
- `trial-analysis.txt` -- the matching per-trial evaluator prompt for
  `harbor analyze -p`, meant to be used together with the rubric above.
- `trial-analysis-job.txt` -- a job-level *summary* prompt (has a
  `{trial_results}` placeholder). Not a `harbor analyze` CLI flag -- Harbor
  has no built-in job-summary step -- so `task_runner.run_failure_analysis`
  does one extra LLM call with this template after `harbor analyze` finishes,
  substituting in that run's own per-trial results.
- `task-implementation.toml` -- the 36-criterion rubric for `harbor check -r`,
  richer than Harbor's own default 11-criterion rubric.
- `hack-trial-prompt.md` -- a more aggressive, explicit red-team-style cheat
  directive than this platform's own hand-written `_CHEAT_INSTRUCTION`
  (harbor_runner.py) -- an alternative prompt spliced into `instruction.md`
  for the Cheat Trial stage, selectable per-run rather than replacing the
  platform's own default.

To update: re-clone the upstream repo, diff `docs/prompts/*` against this
directory, and update the commit hash above.

- `task-proposal.md` -- upstream `docs/prompts/task-proposal.md` at `bdf6034`, the Idea Review prompt
  (`services/generators.proposal_prompt`).
- `task-guidelines.md` -- upstream `docs/task-guidelines.md` (read at upstream HEAD `504c312`, 2026-11-20; `task-proposal.md` is byte-identical there). `generators.proposal_prompt` puts it where `task-proposal.md` has `{{task_guidelines}}`, as upstream's `scripts/checks/rubric_review.py` does.
- `existing-tasks.md` -- one line per folder under upstream `tasks/` (51) and `legacy/` (104) at `3ed8cf9` (2026-11-30): name, category / subcategory from `task.toml`, first sentence of `instruction.md` (the canary comment upstream now puts first is skipped). Rebuilt on 2026-12-02 by `backend/scripts/build_existing_tasks.py --commit <sha>` (or `--repo-dir <checkout>`); before that it listed only the 66 `tasks/` at `504c312`, so an idea that repeated a retired task looked new. Upstream moved 15 frontier-saturated tasks to `legacy/` on 2026-11-21 and removed `mteb-leaderboard` on 2026-11-25. `generators.proposal_prompt` puts it before `# Task proposal to evaluate`.

The three files above were copied byte for byte from the post-fixes branch (2026-11-28).

## regrade-analysis.txt (added 2026-12-10)

Copied verbatim from `docs/prompts/regrade-analysis.txt` at `d67599388f60e132642ea8b428f31a2f7e3268cc`
(the file last changed upstream in `28f34a9`, 2026-09-28, with `/regrade`). Upstream gives it to an agent that
reads the evidence from files in `/app`. The platform's Regrade "Ask a model" step
(`app/services/regrade_classifier.py`) makes one model call per changed trial instead, with the evidence inline,
so it does not send this file as is: it takes the decision rules (from "Then decide the verdict:" up to "Write your
findings") out of it at run time and asks for upstream's `verdict` / `summary` / `explanation`. Refreshing this file
therefore updates the rules the platform's judge follows.


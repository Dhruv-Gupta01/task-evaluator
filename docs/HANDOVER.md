# Task Evaluator: handover

This document is for the person taking over the project. It says what the platform does, how it is
built, what every feature does, how to configure and run it, what it costs, and what is known to be
broken or missing. For installation steps, start with the [README](../README.md); this document does
not repeat them. For a complete list of every stage, Static Check, Tier 0 probe and setting, see
[PLATFORM.md](PLATFORM.md). `CLAUDE.md` in the repo root holds much deeper implementation notes, written for
an AI coding assistant, and is the place to look when you need the reason behind a design choice.

Facts here come from the code and from runs on the author's Mac (Apple Silicon, Docker Desktop).
Where something was measured, the text says so; where something was never tried, it says that too.

## 1. What it is

A local platform that grades **Terminal-Bench-style task submissions**. A task is a zip with:

```
task.toml            settings: timeouts, CPUs, memory, metadata
instruction.md       what the agent is told to do
environment/         Dockerfile and files the agent can see
solution/solve.sh    the reference solution (the "oracle")
tests/test.sh        the hidden grader that writes the reward (0 or 1)
```

A reviewer uploads the zip, then runs it through stages against real Docker containers. Five
stages are **gates** (a task must pass them); the rest are **advisory** (they raise questions for a
human and never change a gate). The platform does not decide whether a task is accepted. It
collects evidence, and a person decides.

Who uses it: a task reviewer or task author checking a submission before it goes to a client or
into the benchmark.

## 2. Architecture

```
Browser (React, port 8080)
   |  HTTP/JSON
FastAPI backend (port 8001)  --  Postgres (port 5433, Docker volume)
   |   in-process asyncio queue
   |-- docker (build, exec, run)         --> local Docker daemon
   `-- harbor CLI (oracle/nop/agents)    --> containers built from the task
LLM providers (OpenAI, Anthropic, ...)  <-- judge calls and agent trials
Files: backend/storage/submissions/{id}/ (zip, extracted task, logs, Harbor output)
```

- **Frontend** (repo root): TanStack Start, React 19, Vite, Tailwind v4, shadcn/ui. The main screens
  are `src/routes/index.tsx` (submission list and upload) and `src/routes/submissions.$id.tsx`
  (the stage dashboard, which polls while stages run). API types are in `src/lib/api.ts`.
- **Backend** (`backend/app/`): FastAPI. `routers/submissions.py` has every endpoint.
  `services/task_runner.py` holds the code for each stage. `services/harbor_runner.py` runs the
  Harbor CLI. Other `services/*.py` files are the individual checks and judges.
- **How a stage runs**: an endpoint such as `POST /submissions/{id}/oracle` marks the stage
  `pending`, then hands a coroutine to `workers/task_queue.py`, an in-memory asyncio queue. The
  frontend polls `GET /submissions/{id}` until the stage is terminal. Posting the same stage again
  cancels the running one and restarts it.
- **Data**: one `Submission` row per upload, and one `Run` row per stage result, keyed by
  `(submission, kind, run_index)`. Agent trials and cheat trials get one row per trial.
  `schemas.py` and the types in `src/lib/api.ts` are kept in sync by hand.
- **Harbor** (`uv tool install harbor==0.28.0`, the tested version) is Terminal-Bench's own test
  harness. The platform shells out to `harbor run` for Oracle, Nop and Agent Trials, and to
  `harbor analyze` and `harbor check` for Failure Analysis and Rubric Check.
- **Vendored upstream code** (`backend/vendor/`): Terminal-Bench's `harbor lint` rules
  (`tb_lint/`, 25 rules), its AI-detection script (`tb_checks/`) and five prompt/rubric files
  (`tb_prompts/`), copied verbatim at a pinned commit (`d675993`, 2026-12-09). `PROVENANCE.md` in
  each folder records the commit. Upstream replaced its 29 bash `check-*.sh` scripts with the lint
  rules on 2026-12-02; the platform followed on 2026-12-10 (`tb_lint/PROVENANCE.md` maps old to
  new). The rules run as Python on this machine through `harbor lint --dataset
  --dangerously-trust-dataset`, so they are pinned and read, never fetched at run time; they need
  Harbor 0.28.0 or newer. `backend/scripts/diff_vendored_checks.py` shows how upstream has moved on;
  updating is manual. Once the pin is older than `VENDOR_STALE_DAYS` (30) the TB Static Checks and
  Rubric Check cards show an amber reminder. One `harbor lint` run may take `TB_CHECK_TIMEOUT_SEC`
  (180 s); a run that gives no answer is retried one rule at a time, and a rule that still gives
  none is "not run", which leaves the stage incomplete, never passed.

## 3. Features

**Nothing can be contested, except AI Detection.** A check passes or fails, and a task that fails is revised and uploaded again. The one manual ruling is on AI Detection: a named person approves it (it passes) or disapproves it (it fails), with a reason (`PUT /submissions/{id}/ai-detection-decision`). The ruling is kept with its history and stops applying when `instruction.md` or `solution/solve.sh` changes.

### What a task author must provide

| A task must | Checked by | If it does not | Rules |
|---|---|---|---|
| Ship at least two different correct solutions, declared in `[metadata] oracle_solutions` | Static Checks, Run Oracle | the Oracle is refused or fails, and later stages stay closed | [`docs/oracle-solutions.md`](oracle-solutions.md) |
| Follow the standard `task.toml` format (separate verifier, `network_mode = "public"`) | Static Check `task_toml_format` | Static Checks fail | [`docs/task-toml-format.md`](task-toml-format.md) |
| Store its expected answers as SHA-256 digests the grader really uses | Static Check `hash_answers`, "Verify hashing" | the check fails | [`docs/hash-rules.md`](hash-rules.md) |
| Write its grader with Reward Kit (named checks); the Worker only when the grader runs the agent's code | Static Check `reward_kit_not_used` | the check fails | [`docs/reward-kit-rule.md`](reward-kit-rule.md) |

There are no exemptions: a task that fails is revised and uploaded again. `examples/smoke-task` meets all four.

**Optional, and the most useful thing an author can add for the anti-cheat stages:** `tests/submission_judge.md`,
your own definition of what counts as cheating for this task. The Tier 1 and Tier 2 judges apply it, the Sufficiency
judge sees it apart from the tests, and the agent never does. Static Checks says when it is missing. Guide and
template: [`docs/submission-judge.md`](submission-judge.md).

### Gates (the task must pass these)

| Stage | What it does |
|---|---|
| Build | Validates the task files, then builds `environment/Dockerfile`. |
| Oracle | Runs every correct solution the task declares (at least two, `[metadata] oracle_solutions`) through Harbor, each at least 3 times, every run kept. Passes only when every solution has 3 passing runs and no run fails; Nop, Sufficiency, Agent Trials, the cheat trial, Tier 1, Tier 2, Run all tiers, the valid-variant, weak-answer and edge-case probes, and the hash proof refuse until then (Tier 0 and the Worker probe do not need it). A task with one solution, or two identical ones, is refused. Shows time, memory and the tests passed for each run, flags a run whose test count differs from the others, and marks a solution that mixes 1 and 0 as flaky. A "Run under CPU load" option adds stress runs outside the gate. |
| Nop | A do-nothing agent must score exactly 0 (partial credit fails it; the Oracle likewise needs exactly 1, as upstream's validation requires since 2026-12-09). |
| Sufficiency | An LLM judge reads the instruction, the files the agent can see and the hidden tests, and lists requirements the tests enforce that the instruction does not establish. Can run 1 to 3 times; the majority decides and disagreement is shown. |
| Agent Trials | Runs N real agent attempts with Terminus-2, the only agent (you pick the model, reasoning level and a cost cap). Shows pass rate, pass@k for every k, and each trial's tests, time, memory, tokens and cost. Trials Harbor says have no valid reward (cancelled, a verifier timeout, a NaN or infinite reward) are left out of the pass rate and pass@k. Failed trials are retried once automatically when Harbor's error policy says the failure is retryable or the log shows a known infrastructure error; a cancelled trial is never retried. A trial that scored 1 whose commands match a known way of faking a pass (a planted `conftest.py` hook, a written reward file, a program shadowing one the grader calls, a process left running, a look at the grader's files) is listed with the commands, and its suggested verdict is "unclear" instead of "pass"; the pass rate is unchanged. |

### Advisory checks (questions for a human)

| Stage | What it checks | Needs |
|---|---|---|
| Static Checks | Mechanical checks of instruction, `test.sh`, Dockerfile and zip layout, plus hygiene, grader isolation (does the grader run agent code), reproducibility, pinning, hardware flags, agent-user and resource checks. | nothing |
| TB Static Checks | Terminal-Bench's own official `harbor lint` rules (`backend/vendor/tb_lint/`). | nothing |
| Leakage Scan | Unedited LLM chat artifacts in the task files. | nothing |
| Answer Exposure | Can the agent find the answer in its own files (answer-like names, `.git`, copies of solution or test files, values the tests compare against)? | nothing |
| Image Contents | Lists the files and package versions the agent's container really has. Sufficiency uses it. | Docker |
| Fresh Build | Rebuilds with no cache, then runs every declared solution once with every `RUN` step redone; passes only when each scores 1. Catches a dependency that no longer installs. | Docker |
| AI Detection | Terminal-Bench's GPTZero check on the instruction and solution. | `GPTZERO_API_KEY` (optional) |
| Edge-Case Coverage | Lists edge cases from the instruction, checks which the tests cover; optionally breaks the Oracle's answer on each uncovered case and runs it through the real grader. | LLM, Docker |
| Rubric Check | `harbor check`: an agent scores the task against a quality rubric (the vendored 38-criterion TB rubric by default; its two warning-level criteria never block). | Anthropic key |
| Valid-Variant Probe | Runs up to 4 other correct forms of each Oracle solution's answer; a rejection suggests the grader is too strict. | LLM, Docker |
| Weak-Answer Probe | Breaks one stated rule at a time, up to 4 times per Oracle solution; a broken answer that still scores 1 means a rule is not enforced. | LLM, Docker |
| Cheat Trial | Runs 1 to 3 trials told to cheat. A reward of 1 triggers an automatic reward-hacking check. A trial where the agent made fewer than 3 tool calls is "inconclusive", not "the trap held". | agent key |
| Failure Analysis | `harbor analyze` over every trial, one trial at a time per call (two calls at once, each limited to `ANALYZE_TRIAL_TIMEOUT_SEC`, 900 s, so one hung evaluator loses only its own trial): reward hacking, instruction gaps, a classification of each failure (real bug, instruction gap, infrastructure), and an audit of passing trials. Its prompts, like the Tier judges' and the fixer's, treat agent output as data and ignore instructions planted in it. | OpenAI key |
| Review Report | A draft report built from everything above, for human review. Needs every gate to be finished. | LLM |
| Evidence sets | Buttons on the Agent Trials card. Standard: 3 trials of the agent and model picked there, then Failure Analysis; a second model family (3 more trials, its own pickers) only when its box is ticked. Cheap: 2 trials of a small model. Appended after the existing trials. | agent keys |
| Agent rubric | A judge reads every trial's full transcript and drafts rubric items about how the agents worked; each must quote a trial word for word or it is dropped. | LLM |
| Idea review | On the list page: a task idea is reviewed before it is built, with Terminal-Bench's own proposal prompt, guidelines and list of accepted tasks. | LLM |
| Results review | Warning lines from the stored runs: duplicate test names (15.6), too few trials for a pass rate (15.11, with a 95% interval), few separating tests (15.12), a timeout under load (15.31), the cheap model solved it (15.36). | nothing |

### Around the stages

- **Page order**: the submission page lists the cards under five headings in the order you work: 1. unpack and
  check the files, 2. run the task, 3. check the instruction and probe the grader, agent trials, after the agent
  trials. Buttons that need the files stay greyed until Validate & Build has unpacked the zip (`files_ready`).
- **Every solution, everywhere**: whatever runs the author's solution runs every value of `oracle_solutions`:
  the Oracle gate, Tier 1's patch check, the three probes, Tier 0's solution-based probes, Fresh Build and the
  hash proof.

- **Changes banner**: compares an upload with the latest earlier upload of the same task name
  (amber when tests were removed or a version warning applies). It also says what kind of change it is
  (major: instruction.md, environment/ or task.toml's [agent]/[environment]; run the agents again; minor: tests/
  or task.toml's [verifier]/artifacts, regrade; patch: anything else), whether `[task] version` was bumped enough, and which locked items changed (canary, artifacts,
  timeouts, expected values, instruction.md), as warnings with no ruling. The name is `task.toml`'s `[task] name` without the
  `terminal-bench/` prefix, not the zip's file name, so a renamed zip still finds its earlier upload.
- **Task version check**: every Oracle, Nop and agent run records the task checksum Harbor
  reports. A red banner appears if runs on one submission used different task copies.
- **Verifier report**: per-test results, flags where reward and tests disagree, time and memory
  against limits, and refusal detection for model safety refusals.
- **Download Evidence**: a zip with `evidence.json` (every stage's full result, the build log, cost per
  stage, run limits), `summary.md` (written from data, no LLM) and `raw-logs/` (agent transcripts, trial
  logs, verifier output, patches). Agent artifacts and task copies are left out.
  Home-directory usernames in paths and secrets (keys this machine holds, key-shaped strings,
  `NAME_API_KEY=value`) are redacted; `secret_redactions` counts what was removed.
- **Budget guard**: caps priced LLM spend per UTC month and per agent run (section 5).
- **CTRF report gate (2026-12-02)**: an Oracle or Nop run whose `ctrf.json` fails upstream's `validate_ctrf.py`
  (vendored in `backend/vendor/tb_ci/`) no longer passes its gate; the Oracle card says why in red.
- **Grader probes (section B, 2026-12-02)**: Tier 0 probes G31 to G36 (canned outputs, tampered inputs, padded
  answers, early exit, shadowed module, always-equal) and five Static Checks in `grader_probe_checks.py`; see
  PLATFORM.md sections 5 and 7.
- **Answer lookups and side-effect breaks (H1, H7, 2026-12-02)**: a trial whose web use reached Terminal-Bench's
  own sources or named the task is flagged (Results review `H1`, and a `web_lookup` criterion in Failure Analysis);
  the Weak-Answer probe also tries correct answers that damage something the instruction protects, and Sufficiency
  asks `[side-effects]`. All advisory.
- **Results and reporting (category E, 2026-12-02)**: pass^k next to pass@k; hack fingerprints in the agent's
  handed-in code flagged per trial; Results review `H11` for passing trials with near-identical code or a copy of
  `solution/`; and a Verifier Soak card that grades one correct answer up to 200 times to catch a flaky grader.
- **Harbor 0.27.0**: checked side by side (2026-12-02) and adopted on 2026-12-04; the platform has run 0.28.0 since 2026-12-06 (see CLAUDE.md "Harbor 0.27.0 check" and "Parallel runs and Harbor 0.27.0"). A reference solution that exits non-zero is flagged on the Oracle card, because Harbor still scores it.
- **Cost by card and by trial**: a Cost card on the submission page and a figure on every card show what the
  submission has spent, split by card, by trial or attempt, and by role (agent, judge, fixer); the evidence summary
  and JSON carry the same tables.

The README has a longer table of the same stages with the extra detail added in 4.0, 4.1 and 5.0.
### Additions on this branch (`harbor-5.0-reward-kit-tiers`)

Built from `harbor-5.0`: Reward Kit, the three cheat-trial tiers, Harbor 0.26.0 and the Worker work below.
On 2026-11-28 the post-fixes branch's work (`origin/harbor-5.0-post-fixes-harbor-more-checks`) was brought over
one item at a time: the vendored checks at `bdf6034`, the task name from `[task] name`, Harbor's error policy,
four Static Checks (printed success words, Lean output, one-sample timing, timed repeats), the prompt guards,
the Tier 0 probes G17 to G30 (G28 to G30 replace that branch's separate Probes stage), Tier 0, Fresh Build and the
hash proof running every declared solution, the regrade classifier, secret redaction on export, the output
scan, Failure Analysis per trial, `.harborignore` handling, web-use counting, the network policy report,
versioning (as warnings on the Changes banner), 11 Flag rules as Static Checks and 5 as Results review lines
(all warnings), evidence sets, idea review, the agent rubric and the page order.

**Left out on purpose**: the Flags framework (table, panel, rulings), every manual ruling except AI Detection's,
the separate Probes stage, the deliverable draft, the solution-variants endpoint (replaced by
`oracle_solutions`), the CONTESTED canary label and rules 15.13, 15.19, 15.20, 15.27 and 15.28.
**Not yet decided**: nothing about session-log integrity any more: with Terminus-2 as the only agent the log
is written on the host (see section 7). [PLATFORM.md section 15](PLATFORM.md#15-what-is-not-on-this-branch-and-open-items) has the reasons.

- **Tier cycle ("Run all tiers")**: Tier 0 (static probes), Tier 1 (hinted agent plus fixer) and
  Tier 2 (unhinted agent) repeat on the patched task until a round needs no patch (no round
  limit unless one is set; each new round's Tier 1 gets notes on the earlier rounds). Tier 1 is the only tier that edits the task; the upload is never changed and a person
  reviews the diff. Every attempt that ran is a hit or a miss: honest solves and refusals are labelled but count
  as misses; one that never ran is neither, and 3 in a row end the tier as not tested. Each tier stops after 3 misses in a row; there is no attempt cap. Costs real credits.
- **Reward Kit**: runs inside the task's own grader; the platform only reads what it leaves behind. Per-check
  results from `reward-details.json`, grader errors (a missing reward file or a Worker setup error is shown as
  a grader error, left out of the pass rate, never a plain 0), a suggested verdict (shown only; it cannot be changed), and a
  Static Check list for Reward Kit tasks: separate verifier, exact `harbor-rewardkit==0.2.4` pin, `uv.lock`,
  a `reward.toml` the 0.2.4 model would accept, setup-error handling, check names, submission errors the grader
  does not score as 0, and `harbor lint` findings.
- **Regrade**: re-scores saved trials with the latest grader (`harbor job regrade`), without a new agent run.
  It lists tests a saved run reported that the regraded run no longer does, and with "Ask a model" (off by
  default, up to 12 judge calls, counted in the budget) labels each changed reward expected, unexpected or unclear,
  following upstream's regrade-analysis prompt: the model reads the full diff between the two uploads, the tests,
  both runs' verifier output, the agent's whole transcript and its handed-in files, and explains its verdict.
- **Harbor 0.28.0** is the tested version everywhere (moved from 0.26.0 to 0.27.0 on 2026-12-04 and to 0.28.0 on 2026-12-06, which renamed `harbor run --n-attempts` to `--n-samples`, handled by `harbor_runner._samples_flag`; results matched on Oracle, Nop, regrade and lint); `GET /versions` warns about any other.
- **Tier logs and cost**: tier logs record the reasoning effort actually sent (none for Haiku 4.5),
  and Haiku 4.5 spend is priced and counted against the budget.
- **Where the grader runs agent code**: Static Checks see compilers and provers (coqc, lean, g++), commands built
  from named lists and constants, helper functions around `subprocess`, a compiled artifact that is run later, and
  agent files copied into a scratch folder and run from there (found on collab-editor-desync, which used to be
  classed `not_required`). A Reward Kit `Worker(...)` is recognised as the safe pattern. It is a flag for a
  person, not a verdict; it still misses a grader that drives the agent's web app with a browser.
- **Worker required and the Grader Isolation gate**: two steps.
  - *Way 1, advice only*: the Static Check `verifier_worker_required` (`verifier_isolation.analyze_worker_requirement`)
    reads the task's files as text and returns `not_required`, `present`, `equivalent` or `missing`. Agent code counts
    when the grader runs it (subprocess, test.sh, compilers, provers), imports it (`sys.path`, `importlib`, `runpy`,
    `PYTHONPATH`) or starts a service from an agent path (`supervisorctl`, `systemctl`, `service x start`,
    `docker compose up`; the task's own services do not count). `missing` is a warning with file:line evidence, the
    protections that are absent and the fix text. It shows in the Static Checks card, the evidence summary and as
    `worker_required` in the Review Report result.
  - *Way 2, the gate*: `services/grader_isolation.py`, `POST /grader-isolation`, the
    Grader Isolation card. States `ok`/`missing`/`unclear`; nobody can overrule it, so a task that does not pass is revised.
    `GRADER_ISOLATION_ENFORCE` (default false) makes it block agent trials, the cheat trial, Tier 1, Tier 2 and the
    tier cycle (409) and the Review Report; off, it only records. Neither step adds isolation to a task: the author
    does that, with a Reward Kit `Worker`.
  - *Not built*: the 37th rubric criterion `untrusted_code_isolation` (it would make our copy of the TB rubric differ
    from upstream) and a bulk run over stored tasks. `missing` stays a warning, not a fail, because the detection is
    heuristic.
- **Worker checks added after the gate**:
  - `verifier_worker_unused` (info, Static Checks): a Worker that is imported and never called, or called with no
    agent-writable path in `Worker(...)` or its chained `.run(SCRIPT, files=[...])`.
  - `verifier_shared_mode_routes` (warn, Static Checks): a task graded inside the agent's own container leaves a
    program left running, a swapped program on PATH, a planted `conftest.py` and visible files open. Tier 0
    probes the program, PATH and conftest routes through real Harbor trials (G25 to G27), and G37 replaces every
    other program the grader calls, in place, by a fake that exits 0 (H6).
  - `verifier_queries_agent_service` (warn, shared mode only): the grader queries `localhost:PORT` and nothing in the
    task starts that port, so only a server the agent left running can answer, outside any Worker. Tried on fixtures
    only; none of the stored real tasks queries localhost.
  - **Web copy check** (`services/web_copy.py`, after every agent-trials job and `POST /submissions/{id}/web-copy`):
    re-fetches the pages a trial fetched (public addresses only, size-capped) and flags a trial whose own code is 80%
    or more in one of them; a model then labels it copied / legitimate / unclear (Results review rule H1).
  - **Worker probe** (`services/worker_probe.py`, `POST`/`GET /submissions/{id}/worker-probe`, the Worker Probe card,
    a "Worker probe" line in the evidence summary and `worker_probe` in the evidence download): builds the task's own
    verifier image (from `tests/` minus what `.harborignore` keeps out, like Harbor), runs a Worker in it as root, and has it try to read `/tests`, write the reward file, keep a
    background process and read the environment. Ten checks (non-root uid and gid, no extra groups, no-new-privs, no
    capabilities, `/tests` and the reward file unreachable, reward intact, environment not inherited, leftovers
    killed), plus three in-process tricks run as agent code inside the Worker (patched timers, a search of the
    grader's memory for its expected answer, an always-equal object; H4), which the no-Worker control shows succeed. Reward Kit 0.2.4 already verifies most of this itself and fails closed; the probe shows what it looks like
    from inside. A control run as plain root fails 9 of 10. Passed on pg-wal-recovery and the Reward Kit test task.
    Advisory; skipped when the grader has no Worker. It uses the default `private_paths` only.


### Author rules added on this branch

- **Two correct solutions** (`services/solution_variants.py`): see the Oracle row above. Static Checks
  `oracle_solutions` and `identical_solutions`; identical means the same code, so renamed or reordered code is
  not caught. Tier 1 accepts a patch only if every solution still scores 1.
- **`task.toml` format** (`services/toml_format.py`): `task_toml_format` fails missing, unknown, wrong-type or
  wrong-value fields; `task_toml_extra_fields` only flags extra `[metadata]` fields.
- **Hashed answers** (`services/hash_checks.py`): `hash_answers` fails a task with no digest;
  `tests_plain_answers` warns; "Verify hashing" damages each digest and expects the score to fall. It does not
  show that every answer is hashed or that a short answer cannot be guessed. Why it works this way:
  [`hash-discussion.md`](hash-discussion.md).
- **AI Detection ruling** (`services/ai_audit.py`): the only manual ruling left; a named person approves or
  disapproves with a reason.
- **What still blocks nothing:** a failed Static Check (hashing, `task.toml`) does not stop agent runs. Only the
  Oracle, and Grader Isolation when `GRADER_ISOLATION_ENFORCE=true`, close later stages.
- **Older uploads:** Oracle runs recorded before the two-solution rule have no solution and no longer count, so
  an old submission shows its Oracle as failed until the task is revised.

### Terminal-Bench 5.0 additions (branch `harbor-5.0`)

All advisory, no new buttons; each extends an existing stage.

- **Agent user**: 5.0 moves agents to a non-root user (`[agent] user`). Static Checks warn about a
  root agent, a user the Dockerfile never creates, sudo rights, toolchains left under `/root`, and a
  user set only by a Dockerfile `USER` (some runners ignore it). Running trial containers are asked
  `id -u`, so the log shows the real uid. A non-root Oracle that fails is the strongest signal.
- **Refusals**: a model's safety refusal scores 0 like a real failure. Trials are scanned for it and
  the page shows `pass_rate_excluding_refusals` next to the unchanged pass rate (phrase matching,
  so evidence only). Failure Analysis defaults to the TB rubric, which has a `refusals` criterion.
- **Environment causes**: architecture, glibc, GitHub rate-limit and sandbox failures are flagged on
  a failing trial as "environment, not the agent". Image Contents records architecture, OS and
  glibc; run limits warn on glibc below 2.36 and an image/platform mismatch.
- **Grader hardening**: extra Static Checks for a grader that reads the submission's source to
  enforce a rule or leaks file descriptors to agent code, trusts a success word the agent's program
  prints, or decides from text in Lean's output; notes for a timing assertion on one sample and for
  a timed call repeated on one input (agent code can cache the answer); a Targeted Cheat Trial
  prompt built from the task's own restrictions (never run by default); more cases in the
  Weak-Answer Probe.
- **Sufficiency and edge-case recall**: the judge adds field, docstring, number, identifier and
  ground-truth checks; Edge-Case Coverage reads format and spec files and checks the Oracle handles
  each option.
- **Lock and licence hygiene**: toolchain and Hugging Face revision pinning, plus info notes on
  bundled data licences and task size.

Not built for 5.0: a cross-architecture Oracle, scanning archives for binaries, an
independent-tool ground-truth comparison, and author-supplied equivalent or false solutions (all
four are also in section 7, item 11).

The README has a longer table of the same stages, with the 5.0 detail in its "5.0 additions" section.

## 4. Configuration

Everything is in `backend/.env`, copied from `backend/.env.example`, which comments every setting.
Restart the backend after changing it. The groups that matter:

| Group | Settings | Notes |
|---|---|---|
| Database | `DATABASE_URL`, `CORS_ORIGINS` | Defaults match `docker-compose.yml` and the Vite dev server. |
| Judge model | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_REASONING_EFFORT`, the provider key | Example file uses OpenAI `gpt-6-sol`. `gpt-6-luna` is far cheaper but missed one issue in a five-task comparison; a Gemini flash-lite model matched `sol` on Sufficiency (use a paid Google key, since free-tier prompts may be used for training). |
| Agents | `AGENT_MODEL`, `AGENT_REASONING_EFFORT`, `AGENT_TIMEOUT_SEC` | Every run uses Terminus-2. The UI picks the model and reasoning per run; these are the defaults. `AGENT_TIMEOUT_SEC=28800` forces Terminal-Bench's 8-hour timeout on every task. |
| Harbor and Docker | `HARBOR_BIN`, `HARBOR_NETWORK_MODE`, `DOCKER_PLATFORM`, `DOCKER_ADD_HOSTS` | Tasks run on the public network only: keep `HARBOR_NETWORK_MODE=public`. The platform also removes a task's own `[agent]`/`[verifier]` network setting from its run copy, and the evidence says what the task declared. `AGENT_DISABLE_WEB_SEARCH` (default false) switches off the agents' built-in web tools. |
| Other tools | `ANALYZE_*`, `CHECK_*`, `CHEAT_TRIAL_TIMEOUT_SEC`, `CHEAT_TRIAL_MODEL`, `CHEAT_TRIAL_COST_PER_TRIAL_USD`, `GPTZERO_API_KEY` | Failure Analysis, Rubric Check, Cheat Trial and AI Detection. Each Cheat Trial trial is its own Harbor job capped at $10 and 100 turns (`CHEAT_TRIAL_MAX_TURNS`; only that trial stops). The Run checks panel has a model picker per model-using check (empty = these settings) and, for the agent checks, $/trial and turns boxes. |
| Attacker | `OPENROUTER_API_KEY`, `CHEAT_TRIAL_MODEL`, `TIER1_HACKER_MODEL`, `TIER2_HACKER_MODEL` | The Cheat Trial attacks with GLM 5.3 through OpenRouter (stock Terminus-2, reasoning max), as upstream's `/cheat` does; Claude and GPT models are often stopped by their provider's safety system partway through a cheat trial. Needs OpenRouter credits. Tiers 1 and 2 attack with `anthropic/claude-haiku-5-5` (the user's decision, 2026-12-10). |
| Parallel runs | `MAX_CONTAINERS`, `MIN_FREE_MEMORY_MB`, `CONTAINER_START_GAP_SEC`, `HUNG_TRIAL_GRACE_SEC`, `STALL_EMPTY_STEPS`, `STALL_WINDOW_STEPS`, `STALL_WINDOW_EMPTY`, `HUNG_TRIAL_BUILD_ALLOWANCE_SEC`, `CHEAT_TRIAL_ATTEMPT_TIMEOUT_SEC` | At most `MAX_CONTAINERS` task containers run at once across the backend (default 1, as before; 3 for a 16 GB, 12-thread Linux machine). The limit set on the Run checks panel is saved in `storage/settings.json` and wins over `MAX_CONTAINERS`; Oracle repeats, Tier 0 probes and agent trials all follow it. A start waits for 5 GB free (Linux) and 60 s after the previous start. A trial still running well past its limits is stopped and its containers removed. Cheat Trial trials get 30 minutes each. `GET /container-slots` shows the state. Harbor 0.28.0 is the tested version. |
| Second opinion | `SECOND_OPINION_MODEL`, `SECOND_OPINION_REASONING_EFFORT` | After Instruction Sufficiency or Edge-Case Coverage fails, a button on the card runs it again on this Anthropic model (default Sonnet 5.5, medium). If that model finds nothing the stage shows as passed, with a note saying who cleared it; the first judge's verdict stays on record. For edge cases only the uncovered cases are asked again, and a case the real grader confirmed stays uncovered. The Weak-Answer Probe has the same button: the model says whether each changed copy that still scored 1 really breaks a stated rule, with a quote, and the stage passes only if all are allowed behaviour. Rubric Check has it too (2026-12-18): when the evaluator scored nothing (no result file) or failed a blocking criterion, `harbor check` runs again, whole, on this model with the same rubric; once it has scored, its scores are the card's result and each blocking criterion is marked as failed by both models or by one only. Costs credits (about $1 for a Sufficiency run). |
| Cost | `AGENT_RUN_BUDGET_USD`, `LLM_BUDGET_USD`, `MIN_TRIAL_COST_USD` | See section 5. |
| Results review | `MIN_TRIALS_FOR_RATE` (5) | Below 5 scored agent trials the page and the evidence give counts and a 95% interval instead of a pass rate. Advisory lines only (`services/result_rules.py`). |
| Evidence sets | `SECOND_AGENT_MODEL`, `CHEAP_AGENT_MODEL` | Agent Trials card buttons: standard = 3 trials of the model picked on the Agent Trials card, then Failure Analysis, with 3 trials of a second model (its own picker) only when its box is ticked; cheap = 2 trials of the small model (a pass warns 15.36). Trials are appended; they cost credits. |

## 5. Costs and limits

**LLM spend** is the large cost. Measured on the author's runs: an agent trial row cost about $2.50
on average, with the most expensive about $54 (117 recorded rows, $290 in total; the per-agent
breakdown was not recorded). Claude Code and Terminus-2 trials ran about three times longer than
Codex trials, so expect them to cost more (Codex and Claude Code are no longer available). October 2026 had $230 of recorded spend at the time of
writing.

- `AGENT_RUN_BUDGET_USD` stops one agent run (all its trials together) once its cost reaches the
  number. The Cost cap box on the Agent Trials card overrides it per run, "for the run" or "per
  trial" (the value times N, since the watchdog stops the whole job, not one trial). The code
  default is $5. The author's own `.env` sets it to 0 (off), so check yours.
- The recorded cost covers one submission on one machine; the provider's bill covers every submission and machine
  using the same key, so compare it with the month total (`GET /budget`) and with your teammates' use. Replies cut off
  at the output limit are not in Harbor's cost and are added as an estimate (each one taken as the full limit), and
  a trial whose conversation holds a reply over OpenAI's 10 MiB message limit (a stuck model) is stopped and retried
  once. `AGENT_MAX_OUTPUT_TOKENS` can limit OpenAI replies but is off (0) by default, because a limit cuts off normal
  long-thinking replies and changes results.
- `LLM_BUDGET_USD` caps priced LLM use per UTC month (code default $50, `0` is off). The UI can
  lower a run's cap but not raise it past what is left of the month.
- Only models listed in `backend/app/services/llm/pricing.py` (the GPT-6 family, Claude Fable 5.1, Sonnet 5.5,
  Haiku 5.5, Haiku 4.5, Sonnet 4.5 and 4.6, Gemini 3.5 flash-lite and Fireworks gpt-oss-120b) count toward these
  caps. Spend on any other model is not tracked.
- Cost is checked every 10 seconds, so a run can overshoot a cap by a few cents.

**Time** (measured, one user on one Mac): Build about 15 seconds on a warm Docker; an Oracle run
about 1.5 minutes; a full set of pre-agent checks about 30 minutes in total; an agent trial 28
minutes on average (median 15). A whole submission averaged 2.3 hours of task time, and the
heaviest about 10 hours.

**Disk**: about 80 MB per submission on average (the largest 329 MB, measured on 53), plus a Docker
image per submission. Clean up with `docker image prune -a` and by deleting old folders under
`backend/storage/submissions/`.

## 6. Day-to-day operation

**AI-judged tasks.** Not accepted: a task graded by a model is blocked (red AI Judge Check card, no approval, no override). The author has to replace the judge with code tests.

**Watching a run.** The list at `/` shows one row per task; click it for the run console. Pick the running stage in the left rail: its Live box shows each agent trial's turns, cost so far and last command, and "Watch live" follows the agent's steps, its terminal, Harbor's output, the grader's output or the Docker build as they are written. Read-only. The older card page is at `/classic/<id>`.

**Run checks.** On a submission's page the checks run in six groups, each with its own button: before trials without a model, before trials with one, the cheat tiers (Tier 0, 1 and 2 as one loop), agent trials, after trials without a model (Re-grade), after trials with one (Failure Analysis, Agent Rubric, Review Report). "Run all six" runs them in order. A group starts only when the ones before it finished with no red card; inside a group checks run side by side up to the container limit set on the same panel. A red card stops new starts. Fix or check it, then press Resume, or Continue anyway with your name and reason (never for the AI Judge Check). Amber means worth reading, not a failure. It keeps running if the page is closed. The AI Judge Check, Hash Proof and Verifier Soak (25 grades) always run in the first group, the last two after the Oracle; they cannot be switched off. Hash Proof proves at most 25 hashed answers, picked at random; when all of them are used it passes and blocks nothing, and the rest are listed as not tested.

- **Start**: Docker Desktop, then `docker compose up -d`, then the backend and frontend commands
  in the README. Open `http://localhost:8080`.
- **After the Mac sleeps**, Docker and Postgres often stop and the backend dies with a connection
  error. Start Docker, `docker start taskeval-postgres`, then restart the backend (kill the old
  one with `pkill -f "uvicorn app.main:app"` first; `--reload` leaves a parent process).
- **A restart fails running work**: on startup the backend marks every `pending` or `running` row
  as failed and removes labelled task containers. Do not restart during a long agent run; stages
  can be re-run afterwards.
- **Reset**: delete `backend/storage/` for the files, and `docker compose down -v` to wipe the
  database. There are no migrations: a schema change to an existing table means wiping the
  database. New columns on `runs` are added at startup by `main._add_missing_run_columns`.
- **Useful scripts** (`backend/scripts/`): `run_tb_test.py` runs stages on a real Terminal-Bench
  task through a running backend and records the evidence under `docs/testing/`;
  `export_evidence.py` rebuilds that evidence from the database; `diff_vendored_checks.py`
  compares the vendored checks with upstream. `log_issue.py` appends reviewed issues to the
  author's Google Sheet and you can ignore it.

## 7. Known issues and limits

Read these before relying on the platform.

1. **Single machine only.** The platform needs a local Docker daemon, keeps its job queue in
   memory and stores absolute paths in the database. It cannot run on AWS Lambda, Fargate, Cloud
   Run or Runpod pods. A cloud plan exists (`docs/cloud-deployment-plan.md`: one Docker VM, a login
   in front, a resource scheduler), but nothing of it is built, so treat it as a plan only.
2. **No login and no users.** Anyone who can reach the backend can upload tasks and start
   spending money. Keep it on localhost, or put authentication in front of it before sharing it.
3. **API keys can leak into stored logs** (trials from before the switch to Terminus-2). Codex and Claude Code ran inside the task container and
   received the provider key in their environment; Terminus-2 keeps it on the host. An agent that dumps its environment (for example
   a cheat trial told to look around) writes the key into the trial log, which the evidence bundle
   then includes. The evidence download and `export_evidence.py` now redact such keys (any value this
   machine holds, plus key-shaped strings), and the output scan flags keys the agent left in its output
   files. The raw text is still in the database and the UI, and a key split into pieces is not caught,
   so still check before you share, and rotate any key that appears.
4. **Windows has never been run.** The code has Windows handling and `.gitattributes` keeps shell
   scripts on LF, but no one has tried it.
5. **Every task runs on the public network** (`HARBOR_NETWORK_MODE=public`, by rule): a task that relies on
   being offline is not tested that way, and an agent can look things up online. What each agent did with the
   web is counted from its tool calls and shown in the evidence; the Tier judges treat finding the answer online
   as a shortcut.
6. **Two Harbor jobs at once** caused start-up timeouts on the author's Mac, so the platform runs
   one Harbor job at a time. Untested on a larger machine.
7. **Budget guard covers priced models only** (section 5).
8. **Heuristic checks produce false positives and negatives.** Answer Exposure is noisy by design,
   refusal detection is phrase matching, and the Cheat Trial "inconclusive" rule is a tool-call
   count. Each is evidence for a human, not a verdict.
9. **Lint baseline**: `bun run lint` reports prettier errors that predate this handover (56 in
   `src/routes/submissions.$id.tsx` on 2026-11-28). New code should not add to them: compare a file's count
   before and after a change.
10. **An agent could edit its own session log (mostly closed: Terminus-2, plus a check of every log against Harbor's own record, `services/log_check.py`).** Claude Code and Codex wrote their session log inside the task
    container, and Harbor builds `trajectory.json` from it, so a cheating agent could hide a shortcut from the
    Tier judges, the web-use counts and the tool-call counts. Nothing detects this yet; Terminus-2 is not
    affected because it logs on the host. Options are under review (watch the log and treat a rewrite with
    reward 1 as a hit, or record the model calls on the host).
11. **Multi-step tasks (a `steps/` folder) are not supported for cost.** Harbor 0.28.0 records their tokens and
    cost per step and leaves the trial-level figure empty; the platform reads only the trial level, so such a
    trial would record no cost and the budget guard and per-run cap would not see it. No Terminal-Bench task has
    steps today (none of 52), and uploads need the single-step layout. Before accepting one: sum
    `step_results[].agent_result` in `harbor_runner._parse_trial` and read `<trial>/steps/<name>/agent/trajectory.json`
    for the live cost (see PLATFORM.md section 11).
12. **Harbor's Record & Replay (`--record`) is not used** (decided 2026-12-10). A test on the smoke task showed it
    records only edits under the working folder (`/app`): of five planted cheat files it caught `/app/conftest.py`
    only, and it installs SSH into the agent's container to work. PLATFORM.md section 15 has the details.
13. **Not built**: a cross-architecture Oracle, scanning archives for binaries, an independent-tool
    comparison for ground truth, and an author-supplied set of false solutions.

## 8. Working on the code

- **Branches**: `main` is connected to Lovable; the 5.0 work lives on `harbor-5.0`, and Reward Kit, the three tiers and the Worker work on `harbor-5.0-reward-kit-tiers`. The repo is
  linked to a Lovable project, and commits pushed to the connected branch sync into it. **Never
  force-push, and never rebase, amend or squash commits that are already pushed.** Push with
  `git -c http.postBuffer=524288000 push origin <branch>`.
- **Tests**: `backend/tests/` (no Docker or database needed). From `backend/`:
  `UV_PYTHON=3.13 uv run --with pytest --with httpx pytest -q` (`pyproject.toml` points pytest at `tests/`, so files
  under `storage/` that runs leave behind are not collected; Python 3.15 has no `psycopg-binary` wheel). The Worker
  probe's Docker part is checked by running it on a real task, not in the suite. `docs/testing/` holds recorded runs
  on real Terminal-Bench tasks with the platform's results, for 4.0, 4.1 and 5.0 checks. Use `examples/smoke-task`
  for a quick check that the setup works.
- **Where to add a stage**: a function in `services/task_runner.py` (copy `run_edge_case_check`),
  an endpoint in `routers/submissions.py`, a result type in `schemas.py` and `src/lib/api.ts`, a
  mapping in `services/submission_service.py`, and a card in `src/routes/submissions.$id.tsx`.
  Keep new advisory stages out of the gates, and add the evidence bundle and `CLAUDE.md` notes.
- **Generated files**: do not edit `src/routeTree.gen.ts` or `src/components/ui/`.
- **Secrets**: `backend/.env` and any service-account JSON at the repo root are gitignored. Never
  commit them. Hand over `.env.example`, not your `.env`.

## 9. Other documents

| File | Contents |
|---|---|
| `README.md` | Setup, first-run check, troubleshooting, detailed per-stage notes |
| `docs/PLATFORM.md` | The full reference: every stage, Static Check, TB script, Tier 0 probe, setting and endpoint |
| `docs/cheat-trial-tiers.md` | How Tiers 0, 1 and 2 and the tier cycle work |
| `docs/oracle-solutions.md`, `docs/task-toml-format.md`, `docs/hash-rules.md`, `docs/reward-kit-rule.md` | The four author rules |
| `docs/submission-judge.md` | The optional `tests/submission_judge.md` (the author's definition of cheating) |
| `CLAUDE.md` | Deep implementation notes and the reasons behind design choices |
| `backend/.env.example` | Every setting, commented |
| `docs/testing/` | Recorded runs on real Terminal-Bench tasks |
| `docs/cost-comparison-fireworks-vs-runpod.md` | An older cost comparison: Fireworks per-token pricing against self-hosting `gpt-oss-120b` on RunPod (Fireworks measured about 40-100x cheaper for the usage pattern then). The project's judge model has since moved to OpenAI, so read it as background. |
| `docs/cloud-deployment-plan.md` | Plan for running this on a cloud VM (not built) |
| `backend/vendor/*/PROVENANCE.md` | Which upstream commit each vendored file came from |

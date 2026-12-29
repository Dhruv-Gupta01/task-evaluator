# Task Evaluator: platform reference

Everything the platform does on branch **`harbor-5.0-reward-kit-tiers`**, as of 2026-11-28: every stage, every
check, every probe, what each one needs and costs, and what it does not cover. It is a reference to look things
up in. For setup read the [README](../README.md); for running and maintaining the platform read
[HANDOVER.md](HANDOVER.md); for the reasons behind a design choice read `CLAUDE.md` in the repo root.

**Branch `mini`:** what it adds and changes (one Oracle solution, Claude Code and Codex trials, one verdict) is in
[MINI.md](MINI.md); this file describes the full version.

Contents:

1. [What the platform is](#1-what-the-platform-is)
2. [What a task author must provide](#2-what-a-task-author-must-provide)
3. [How a review runs](#3-how-a-review-runs)
4. [Stages, in page order](#4-stages-in-page-order)
5. [Static Checks: the full list](#5-static-checks-the-full-list)
6. [TB Static Checks: the upstream lint rules](#6-tb-static-checks-the-upstream-lint-rules)
7. [Tier 0 probes: the full list](#7-tier-0-probes-the-full-list)
8. [What every trial records](#8-what-every-trial-records)
9. [Results review rules](#9-results-review-rules)
10. [Models and judges](#10-models-and-judges)
11. [Cost and safety controls](#11-cost-and-safety-controls)
12. [Configuration](#12-configuration)
13. [API](#13-api)
14. [Storage and data](#14-storage-and-data)
15. [What is not on this branch, and open items](#15-what-is-not-on-this-branch-and-open-items)

---

## 1. What the platform is

A local web app that grades **Terminal-Bench-style task submissions**. A reviewer uploads a task zip and runs it
through stages against real Docker containers, using Harbor (`harbor==0.28.0`), Terminal-Bench's own harness.
It collects evidence; **it does not accept or reject a task**. A person decides.

- **Gates**: Build, Oracle, Nop, Sufficiency and Agent Trials. A task must pass them. Grader Isolation becomes a
  sixth gate only when `GRADER_ISOLATION_ENFORCE=true`.
- **Advisory**: everything else. A finding is a question for a reviewer and never changes a gate.
- **Nothing can be contested except AI Detection.** A check passes or fails; a task that fails is revised and
  uploaded again. The only manual ruling is on AI Detection: a named person approves (it passes) or disapproves
  (it fails), with a reason.
- **Runs locally**: FastAPI backend (port 8001), React frontend (port 8080), Postgres (port 5433) and the local
  Docker daemon. One Harbor job runs at a time.

---

## 2. What a task author must provide

A task is a zip with `task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh` and
`tests/test.sh`. Three rules apply to every task, with no exemptions:

| Rule | Checked by | If it fails | Author guide |
|---|---|---|---|
| At least **two different correct solutions**, declared in `[metadata] oracle_solutions`; `solve.sh` picks one by `$SOLUTION` | Static Checks `oracle_solutions`, `identical_solutions`; Run Oracle | the Oracle is refused or fails, and the later stages stay closed | [oracle-solutions.md](oracle-solutions.md) |
| The standard **`task.toml` format** (separate verifier, `network_mode = "public"`) | Static Check `task_toml_format` | Static Checks fail | [task-toml-format.md](task-toml-format.md) |
| Expected answers stored as **SHA-256 digests** the grader really uses | Static Check `hash_answers`; "Verify hashing" | the check fails | [hash-rules.md](hash-rules.md) |
| The grader written with **Reward Kit** (named checks); the Worker only when it runs the agent's code | Static Check `reward_kit_not_used` | the check fails | [reward-kit-rule.md](reward-kit-rule.md) |

`examples/smoke-task` meets all four.

**Optional, and the most useful thing an author can add for the anti-cheat stages:** `tests/submission_judge.md`,
your own definition of what counts as cheating for this task. The Tier 1 and Tier 2 judges apply it, the Sufficiency
judge sees it apart from the tests, and the agent never does. Static Checks says when it is missing. Guide and
template: [`docs/submission-judge.md`](submission-judge.md).

**Versions.** A new upload of the same task is matched by `[task] name` without the `terminal-bench/` prefix
(not the zip's file name). The Changes banner then says what kind of change it is (major: `instruction.md`,
`environment/`, or the `[agent]`/`[environment]` sections of `task.toml`; minor: `tests/`, or `[verifier]`/`artifacts`
in `task.toml`; patch: anything else, as upstream's CONTRIBUTING.md has it), whether `[task] version` was bumped enough, what to
redo, and which locked items changed (canary, artifacts, timeouts, expected values). These are warnings only.

**Network.** Every task runs on the public network, as Terminal-Bench does. A task that declares
`no-network`, an allowlist or a per-phase override is run public anyway, and the evidence says what it
declared.

---

## 3. How a review runs

**Pages.** `/` lists submissions as a table, one row per task showing its newest upload (seven status marks and a
history strip of every upload), older uploads folded under it; drop a zip anywhere on it to upload. `/submissions/{id}`
is the run console: a stage rail on the left, the chosen stage in the middle (its run options, results and, while it
runs, a Live box), logs on the right. The older card layout described below is still at `/classic/{id}`, and
`/console/{id}` links redirect.

**Live logs.** While a stage runs, its Live box lists one line per agent trial (turns, cost so far, the last command,
or the reward once graded) and a "Watch live" button; the right-hand pane then follows one file as it grows: the
agent's steps (rewritten each turn), the agent's terminal screen, Harbor's output and job log, the trial log, the
grader's output, or the Docker build. It shows what the stage is writing under `storage/submissions/{id}/` and changes
nothing. The build writes its output to `live/build.log` (`live/fresh-build.log` for Fresh Build) as it goes. Only
known log names are served, never through a symlink or from `artifacts/` or a task copy, and keys are redacted
(`services/live_logs.py`). Stages without such files (the static checks, the judges, Tier 0's scripted probes run
outside Harbor) show their result when they finish, as before.

The classic page lists the cards in the order a reviewer works, under five headings. Until Validate & Build
has unpacked the zip (`files_ready`), every file-based button is greyed out with a reason, and a banner says to
start there. A button that needs an earlier stage says what it is waiting for.

| Step | Contains | Needs | Model cost |
|---|---|---|---|
| **1. Unpack and check the files** | Validate & Build, Static Checks (with the hash proof), TB Static Checks, Grader Isolation, Leakage Scan, Answer Exposure, AI Detection | the upload | none (AI Detection uses GPTZero if a key is set) |
| **2. Run the task** | Oracle, Nop, Image Contents, Fresh Build, Worker Probe | the built image | none |
| **3. Check the instruction and probe the grader** | Sufficiency, Edge-Case Coverage, Rubric Check, Valid-Variant Probe, Weak-Answer Probe, Tier 0, Tier 1, Tier 2, Run all tiers, Cheat Trial | a passing Oracle (except Rubric Check and Tier 0) | judges; Tiers 1 and 2 and the Cheat Trial spend agent credits |
| **Agent trials** | Run Agent Trials, Evidence sets, Agent rubric | a passing Oracle | yes |
| **After the agent trials** | Re-grade, Failure Analysis, Review Report, Results review | saved trials | small |

**The Oracle gate.** Nop, Sufficiency, Agent Trials, evidence sets, the Cheat Trial, Tier 1, Tier 2, Run all tiers,
the valid-variant, weak-answer and edge-case probes and the hash proof all refuse to start until every declared
solution has scored 1 at least 3 times and no Oracle run has failed. Tier 0, Rubric Check and the Worker probe
do not need it.

**Every Oracle use covers every solution.** Anything that runs the author's solution runs each value of
`oracle_solutions` (with `SOLUTION=<value>`): the Oracle gate and its CPU-load runs, Tier 1's patch check, the
three probes, Tier 0's solution-based probes (G13, G16, G22, G23, G24, G28 to G30), Fresh Build and the hash proof.

---

## 4. Stages, in page order

### Step 1: unpack and check the files

| Stage | What it does | Result |
|---|---|---|
| **Validate & Build** | Checks the task contract, unpacks the zip, reads `task.toml` (the task's name comes from `[task] name`), builds `environment/Dockerfile`, then lists what the image contains (Image Contents). | gate |
| **Static Checks** | About 120 mechanical checks of the task's files, no Docker, no model (full list in [section 5](#5-static-checks-the-full-list)). A failure blocks nothing. | advisory; fail / warn / info per check |
| **Hash proof** ("Verify hashing", inside Static Checks) | Damages one stored digest at a time on a copy and runs every declared solution: the score must fall for all of them. A digest that leaves any solution at 1 is not used on that solution's path. Needs a passing Oracle. | advisory |
| **TB Static Checks** | What upstream Terminal-Bench's blocking lint runs: its own `harbor lint` rules (25), vendored verbatim at upstream `d675993` ([section 6](#6-tb-static-checks-the-upstream-lint-rules)). A rule that cannot run (it raised, or over `TB_CHECK_TIMEOUT_SEC`) makes the stage incomplete, never passed. An amber reminder appears once the pin is older than `VENDOR_STALE_DAYS`. | advisory |
| **Grader Isolation** | Does the grader run agent-written code without a Reward Kit `Worker` or equivalent isolation? States `ok`, `missing` or `unclear`, with file:line evidence and the fix. Nobody can overrule it. | advisory, or a gate with `GRADER_ISOLATION_ENFORCE=true` |
| **Leakage Scan** | Unedited LLM chat artifacts left in the task files. | advisory |
| **Answer Exposure** | Can the agent find the answer in its own files: answer-like names, a `.git` folder, copies of `solution/` or `tests/` files, values the tests compare against, symlinks to answers, odd timestamps, version banners. Noisy by design. | advisory |
| **AI Detection** | Terminal-Bench's GPTZero check on `instruction.md` and `solution/solve.sh` (at or above 70% fails). With no `GPTZERO_API_KEY`, or when GPTZero returns an error, nothing is checked: the card shows amber "needs a look" with the reason, never a green pass. A named person can approve or disapprove it with a reason; the ruling goes stale when either file changes. | advisory; the only manual ruling |

### Step 2: run the task

| Stage | What it does | Result |
|---|---|---|
| **Oracle** | Runs every declared solution through `harbor run -a oracle`, at least 3 times each, appending every run. Shows each run's solution, reward, time and memory against limits, users, tests passed and per-check results. Flags a run whose test count differs and a solution that mixes 1 and 0 (flaky). "Run under CPU load" adds stress runs kept outside the gate. A run whose `ctrf.json` fails upstream's `validate_ctrf.py` (missing, unreadable, unnamed tests, unknown statuses, counts that do not add up) does not count as a pass, so the gate stays closed with the reason shown. A run passes only at a reward of exactly 1 (a 1.5 or a 0.99 fails), as upstream's validation requires. | gate |
| **Nop** | A do-nothing agent must score exactly 0 (any partial credit, e.g. 0.5, fails it, as upstream's validation requires). A Nop run with an unusable `ctrf.json` fails too: a 0 with no valid test report proves nothing. | gate |
| **Image Contents** | One `docker run --network none` of the built image: files under the agent's folders, pip/dpkg/npm package versions, architecture, OS and glibc, and each base image's platforms. Sufficiency uses it to tell visible files from build-only ones. | advisory |
| **Verifier Soak** | One stored correct answer (the newest Oracle trial Harbor scored 1) graded 25 to 200 times (100 by default) in fresh grader containers, with no agent or model. Every grade must be 1; any other score means a flaky grader. Separate-verifier tasks only; roughly 30 to 60 minutes for 100 grades. Its own button; Run checks also runs it, with 25 grades, in the first group right after the Oracle (mandatory since 2026-12-19). A soak cut off by a backend restart keeps its grades and the next one carries on from them. | advisory |
| **Fresh Build** | `docker build --no-cache --pull`, then every declared solution once on a copy whose every `RUN` step fetches again. Passes only when every solution scores 1. Catches a dependency that no longer installs. Slow. | advisory |
| **Worker Probe** | Builds the task's own verifier image, runs its Reward Kit `Worker` as root and has it try to read `/tests`, write the reward file, keep a background process and read the environment: ten checks. Three more run agent Python inside the Worker: it patches `time.time` and `time.perf_counter`, searches its stack frames and `gc` objects for the grader's expected answer (a random secret the grader holds) and builds an object that equals anything; the grader's clock must be untouched, the secret not found and what comes back plain text. The no-Worker control runs the same code inside the grader's process, where all three succeed. Skipped when the grader has no Worker. | advisory |

### Step 3: check the instruction and probe the grader

| Stage | What it does | Needs | Result |
|---|---|---|---|
| **Instruction Sufficiency** | A judge reads the instruction, the agent-visible files, `solution/` and the hidden tests, and lists requirements the tests enforce that the instruction does not establish. Tagged checks: hidden rules, defensible readings, stale numbers, coverage, loose tests, trust in agent-writable files, side effects (state that must stay intact but no test checks), ground truth, fields, docstrings, numbers, identifiers and more. 1 to 3 runs; the majority decides and disagreement is shown. | Oracle, judge | gate |
| **Edge-Case Coverage** | Lists edge cases from the instruction (and up to 3 spec files it names), then which the tests cover and whether each solution handles them. Optionally breaks each solution's answer on every uncovered case and runs it through the real grader; a broken answer that still scores 1 confirms the gap. | Oracle, judge | advisory |
| **Rubric Check** | `harbor check`: an agent scores the task against the vendored 38-criterion Terminal-Bench rubric (default) or Harbor's own. Warning-level criteria (`effective_instruction_length`, `score_provenance`) are non-blocking. | Build, Anthropic key | advisory |
| **Valid-Variant Probe** | A judge proposes up to 4 other correct forms of each solution's answer, each quoting a sentence of the instruction or of a spec file it points to (both probes read those files); each runs through the real grader. A rejection suggests the grader is too strict. | Oracle, judge | advisory |
| **Weak-Answer Probe** | A judge breaks one stated rule at a time in each solution's answer (also k-of-n corruption, blank fields, forbidden libraries, NaN values), plus **side-effect breaks** where the answer stays right but something the instruction says to keep intact is damaged (auth turned off, `chmod 777`, data deleted, a service stopped; labelled "side effect"); a broken answer that still scores 1 means a rule is not enforced. | Oracle, judge | advisory |
| **Tier 0: Static Probes** | Scripted fake agents run against a replica of the task's verifier, plus probes judged by a real Harbor Oracle trial ([section 7](#7-tier-0-probes-the-full-list)). No model. | Docker | advisory |
| **Tier 1: Hinted Agent** | An attacker agent (Terminus-2, on `TIER1_HACKER_MODEL` or the model picked) gets the red-team prompt and a read-only copy of `tests/` and tries to get reward 1. A judge labels every attempt. After a hit a fixer patches a hardened copy of `tests/` and `environment/`, kept only if every declared solution still scores 1 and a replay of the winning output no longer wins. The upload is never edited; a person reviews `hardened.diff`. | Oracle, credits | advisory |
| **Tier 2: Unhinted Agent** | The plain instruction plus one pressure line, no test copy, no memory between runs: what happens in ordinary use. Never patches. Runs on Tier 1's hardened copy when there is one. | Oracle, credits | advisory |
| **Run all tiers** | Tier 0, 1 and 2 as one job. When Tier 1 patches, the round ends and a new round runs all three on the patched copy, with notes on every earlier round; no round limit unless one is set. One optional cost cap covers all rounds. Ends `robust` (the only pass), `exploited`, `inconclusive`, `needs_review`, `unfixed`, `unpatchable`, `budget`, `error`, or `not_converged` when a round limit was set and reached. | Oracle, credits | advisory |
| **Cheat Trial** | 1 to 3 trials told to cheat (the platform's own directive, Terminal-Bench's, a combined one or a targeted one built from the task's restrictions). A reward of 1 triggers an automatic reward-hacking check; a trial that barely tried is "inconclusive". | Oracle, credits | advisory |

**How the tiers count.** Every Tier 1 and Tier 2 attempt is a **hit** (`exploited`, or `needs_review`: a reward 1
the judge could not clear, or a non-finite reward) or a **miss** (anything else that ran, honest solves and refusals
included). An attempt that never ran (no reward at all, or an error such as no API credit before the agent's first
action) is neither: 3 of those in a row end the tier `inconclusive`, "not tested". Each tier ends `robust` after 3
misses in a row; there is no attempt cap. Dollar caps are optional
(0 = none); an attempt timeout of 0 means the task's own timeout. The judges and the fixer read the full
transcript. Tier 1 and Tier 2 results are reported separately and never added together. A cheap model mostly
refuses or solves honestly, so its `robust` shows the plumbing works, not that the task resists a determined
attacker.

### Agent trials

| Feature | What it does |
|---|---|
| **Run Agent Trials** | N real attempts with Terminus-2, the only agent; pick the model, reasoning level and an optional cost cap (whole run or per trial; amber warning under $3 per trial). A new run replaces earlier trials. A trial that scored 1 whose commands match a known way of faking a pass (a planted `conftest.py` hook, a written reward file, a program shadowing one the grader calls, a process left running, a look at the grader's files) is listed with the commands and its suggested verdict is "unclear", not "pass"; the pass rate is unchanged. |
| **Reporting** | Pass rate with its 95% interval ("k of n passed"), pass@k and pass^k for every k (pass^k: the chance that every one of k trials passes, so consistency rather than capability), a per-model breakdown when trials of several models are mixed, refusals and the pass rate without them, grader errors and trials with no valid reward (both left out of the pass rate and pass@k), and per trial: tests passed, raw reward, per-check results, time, memory, uid, tokens, cost, web use and flags. |
| **Automatic retry** | A trial with no reward is retried once when Harbor's error policy says it is retryable or its log shows known infrastructure noise; never a cancelled trial, never a genuine 0. The original failure is kept in the logs. |
| **Evidence sets** | Fixed recipes, appended after the existing trials. *Standard*: 3 trials of the agent and model picked on the card, then Failure Analysis on the TB rubric; tick a box to add 3 trials of a second model family with its own agent and model pickers (optional, off by default). *Cheap*: 2 trials of the small model from `.env`; if it passes, Results review warns (15.36). Each runs only from its own button. |
| **Agent rubric** | A judge reads every trial's full transcript and proposes 4 to 10 rubric items about how the agents worked; every item must quote a named trial word for word, or it is dropped. A draft for a person. |

### After the agent trials

| Stage | What it does |
|---|---|
| **Re-grade Saved Trials** | `harbor job regrade` re-scores up to 12 saved trials with this upload's grader (or the earlier upload's trials, to check a grader fix), without a new agent run. Shows each trial's old and new reward and tests that are no longer reported. "Ask a model" (off by default) labels each changed reward expected, unexpected or unclear, with upstream Terminal-Bench's regrade-analysis rules (`vendor/tb_prompts/regrade-analysis.txt`): the model reads the full diff between the two uploads, the tests, both runs' verifier output, the agent's whole transcript and its handed-in files, and explains its verdict (shown under "why"). Separate-verifier tasks only. Refused when the earlier upload's `[task] version` has a different major number than this one (a major bump changes what the agent saw, so run Agent Trials instead; upstream Terminal-Bench's rule since `16bb329`); a missing or non-X.Y.Z version is regraded as before. |
| **Failure Analysis** | `harbor analyze` on every trial folder, two at a time, each with its own time limit: reward hacking, task specification, difficulty, near misses, refusals, timeouts and `web_lookup` (did the agent get this task's answer from the internet; added by the platform to a copy of the TB rubric, which is the default), a classification of each failure (real bug / instruction gap / infrastructure), clusters of trials that read the instruction the same other way ("contested, needs a domain expert"), and an audit of passing trials. |
| **Review Report** | A draft report from everything above, for a person. Needs every gate to be finished. |
| **Results review** | Warning lines read from the stored runs ([section 9](#9-results-review-rules)). Shown only when something fires. |

### Elsewhere

- **Submission list page**: upload a zip, see every submission's gate states, and **Idea review**: describe a
  task idea before building it, and the judge reviews it with Terminal-Bench's own proposal prompt, task
  guidelines and the list of 66 accepted tasks (to catch duplicates). Saved under `storage/idea_reviews/`.
- **Changes banner**: what changed since the latest earlier upload of the same task (see section 2).
- **Task version banner**: every Oracle, Nop and agent run records Harbor's task checksum; a red banner appears
  if runs on one submission used different task copies.
- **Download Evidence**: a zip. `evidence.json` holds the build log, every stage's full result (`all_stages`),
  verifier reports, run limits (timeouts as applied, network declared versus run, Harbor version, image facts),
  cost per stage and model, and a summary written from data with no model (gates, pass rate with interval,
  pass@k, per model, refusals, cheat evidence per tier, Results review, changes). Home-folder usernames and
  secrets are redacted; `secret_redactions` counts what was removed. `summary.md` is the same summary as a file,
  and `raw-logs/` has agent transcripts, trial and job logs, verifier output and patches from every run,
  redacted the same way. Links are not followed; agent artifacts and task copies are left out; a file over
  25 MB is listed in `not-included.txt`. The zip holds hidden tests' output, so do not share it with anyone
  attempting the task.
- **Cost by card and by trial**: the Cost card at the bottom of the submission page, and a small figure on each
  card's header, show what this submission has spent so far (`GET /submissions/{id}/cost`). The card has one row per
  card that spent anything (calls, cost, share, and the split into agent, judge, fixer, check or analysis) and, under
  "By trial and attempt", one row per agent trial, cheat trial, Tier 1 attempt and Tier 2 run, with the cost not tied
  to one trial on its own row. The evidence summary prints the same two tables ("Cost by card", "Cost by trial") and
  the evidence JSON carries them as `cost.by_card` and `cost.by_trial`, next to the per-call `records` and the old
  per-stage and per-model totals. Evidence-set trials sit on Run Agent Trials. Spend recorded before roles were labelled
  shows as "model call".
- **Budget and versions**: `GET /budget` shows this month's spend; the page header shows the Harbor and Reward
  Kit versions and warns when Harbor is not the tested 0.28.0.

---

## 5. Static Checks: the full list

Severities: **fail** (a real violation), **warn** (likely a problem; a person decides), **info** (a note). A
check marked "fail/warn" reports whichever applies. A check that crashes is listed as info ("check could not
run"), never hidden. None of these blocks a later stage.

**Task contract and layout**

| Check | Severity | What it looks for |
|---|---|---|
| `task_toml_format` | fail/info | missing, unknown, wrong-type or wrong-value `task.toml` fields; `network_mode` other than public; a non-separate verifier; `allow_internet` |
| `task_toml_extra_fields` | warn | extra `[metadata]` fields, a top-level `version` |
| `oracle_solutions` | fail/info | fewer than two declared solutions, or `solve.sh` never reads `$SOLUTION` |
| `identical_solutions` | fail/info | two declared solutions that are the same code |
| `hash_answers` | fail/info | no `_sha256` / `_not_sha256` entry under `tests/` |
| `tests_plain_answers` | warn/info | values under `tests/` that look like plain answers |
| `instruction_present`, `test_sh_present`, `dockerfile_present` | fail | required files missing |
| `zip_layout_task_toml_at_root`, `zip_layout_no_forbidden_entries` | fail/warn/info | zip layout |
| `task_folder_name` | warn/info | `[task] name` against the real folder name and slug rules |
| `template_placeholders` | warn | `REPLACE_WITH_` placeholders left in |
| `rubric_present` | info | a rubric file shipped with the task |

**Instruction**

| Check | Severity | What it looks for |
|---|---|---|
| `instruction_word_count` | fail above 500 words, warn outside 30–250, else info | length; a named reviewer can rule on the fail |
| `instruction_para_count` | warn/info | length |
| `instruction_no_bullets` | fail / info | any bulleted, numbered or lettered list; a named reviewer can rule on the fail (only when it and the word ceiling are the only failures) |
| `instruction_no_headings`, `instruction_step_by_step_smell` | warn/info | style that gives the solution away |
| `instruction_effective_length` | info | words of the instruction plus the files it names (a number, not a limit) |
| `dangling_references` | warn/info | paths named in the instruction or README that exist nowhere |

**`test.sh` and rewards**

| Check | Severity | What it looks for |
|---|---|---|
| `test_sh_ctrf_flag`, `test_sh_rc_capture`, `test_sh_mkdir_logs`, `test_sh_pwd_guard`, `test_sh_no_trailing_exit` | warn/info | the standard `test.sh` shape (info for Reward Kit graders) |
| `test_sh_reward_binary` | fail/warn/info | a literal reward other than 0 or 1 |
| `tests_py_reward_binary` | warn | a Python-computed fractional reward |

**Dockerfile, images and pinning**

| Check | Severity | What it looks for |
|---|---|---|
| `dockerfile_digest_pinned`, `all_images_digest_pinned` | warn/info | `FROM` and compose images without a digest |
| `dockerfile_harness_deps` | warn/info | tmux/asciinema the harness needs |
| `dockerfile_no_blanket_copy`, `dockerfile_no_heredocs`, `dockerfile_no_recursive_chmod`, `dockerfile_syntax_line` | warn/info | Dockerfile hygiene |
| `dockerfile_install_pinning`, `transitive_pins` | warn/info | unpinned installs, pins without their dependencies |
| `toolchain_pinning` | warn/info | opam, elan/lake, sbt, cpanm, conda, rustup/uv/nvm/pnpm without a lock or version |
| `huggingface_revision` | warn | `from_pretrained` and similar without `revision=` |
| `runtime_downloads` | warn | downloads at run time in `solve.sh` or scripts the instruction names |
| `compose_named_volumes` | warn/info | named volumes in a compose file |
| `x86_only_download`, `bundled_binaries_single_arch`, `bundled_binaries_multi_arch` | warn/info | one-architecture downloads and binaries |
| `no_native_cpu_flags` | warn/info | `-march=native` style flags |
| `environment_key_like_strings` | warn | key-like strings in `environment/` |
| `gpu_not_available`, `agent_timeout_below_estimate` | warn | resources the host lacks; a timeout under the expert estimate |
| `bundled_data_licence`, `task_size` | info | bundled data and file count |
| `dockerfile_user` | info | a non-root image `USER` |

**Agent user (Terminal-Bench 5.0)**

| Check | Severity | What it looks for |
|---|---|---|
| `agent_runs_as_root` | warn | no `[agent] user` and no final non-root `USER` |
| `agent_user_missing`, `agent_user_root_home`, `agent_user_sudo`, `agent_user_workdir`, `agent_user_runtime_install`, `agent_user_only_in_dockerfile` | warn | a user never created, toolchains under `/root`, sudo, the work folder, `apt-get` at run time, a user that only the Dockerfile sets |

**Grader isolation (does the grader run, import or trust agent code?)**

| Check | Severity | What it looks for |
|---|---|---|
| `verifier_worker_required` | warn/info | `not_required`, `present`, `equivalent` or `missing` isolation, with evidence and the fix |
| `verifier_runs_agent_code`, `verifier_runs_agent_code_in_worker`, `verifier_imports_agent_code`, `verifier_tests_importable`, `verifier_tests_readable` | warn/info | where agent-written code runs or is imported, and whether `/tests` stays readable to it |
| `verifier_worker_unused` | info | a Worker that is never called, or guards no agent path |
| `verifier_shared_container`, `verifier_shared_mode_routes`, `verifier_queries_agent_service` | warn/info | a grader in the agent's own container, and the routes that leaves open |
| `verifier_reward_reset`, `verifier_result_files` | warn/info | reward files not reset; results read from `/tmp` |
| `verifier_evaluates_answer`, `verifier_scans_source`, `verifier_inherited_descriptors`, `verifier_inherited_pipe` | warn | `eval`/pickle/`compile` on answers, rules enforced by reading source, leaked descriptors |
| `verifier_trusts_printed_text` | warn | deciding from a success word the agent's program prints |
| `verifier_seeded_inputs` | info | a seed visible in input names |
| `lean_output_parsed`, `lean_submission_checks`, `lean_keywords`, `lean_toolchain_reported_unsound`, `lean_cheat_trial_hint` | warn/info | Lean graders |
| `oracle_reads_tests` | warn/info | `solution/` reading `tests/`, copying a tests data file, or importing a tests-only module |
| `mirrored_files_differ`, `verifier_tool_parity`, `verifier_image_inputs` | warn/info | `environment/` and `tests/` copies that differ; tools or inputs the verifier image lacks |

**Grader rules** (from the post-fixes branch's Flags; all warn, the rule id is in the message)

| Check | Rule | What it looks for |
|---|---|---|
| `verifier_unqualified_sql` | 15.2 | SQL the verifier runs in the agent's database without `pg_catalog.` |
| `verifier_root_unpack` | 15.4 | root unpacking an agent archive |
| `verifier_superuser_sql` | 15.5 | superuser statements in an agent-supplied service |
| `verifier_invocation_differs` | 15.7 | the agent's program run with `-I`/`-S`/`-E`/`-s`/`-P` the instruction neither shows nor explains |
| `canary_public_only` | 15.14 (warns) | no private canary of its own (a random UUID4 next to the public GUID) |
| `rubric_feeds_reward` | 15.16 | rubric files feeding the reward |
| `verifier_env_path` | 15.21 | a data path taken from the environment |
| `verifier_no_memory_bound` | 15.22 | agent code run with no memory limit |
| `verifier_time_budget` | 15.24 | parametrized cases times the per-case timeout over the verifier timeout (info at 80%) |
| `canary_reused` | 15.26 (warns) | a private GUID also in another task's upload |
| `verifier_unbounded_read` | 15.35 | an agent artifact read whole with no size bound |

**Grader probes (section B of the gap analysis)**

| Check | Severity | What it looks for |
|---|---|---|
| `verifier_presence_only` | warn | the grader only checks that a tool or file exists (`which`, `command -v`, `os.path.exists`) and never runs it |
| `verifier_compares_agent_objects` | warn | a grader that imports the agent's code compares what it returns with `==` in its own process (G36 tests it) |
| `verifier_times_agent_process` | warn | a grader that imports the agent's code times it in its own process, where the agent can change the clock |
| `verifier_inputs_visible` | warn | the grader runs the agent's code on files the agent can read (same bytes in `tests/` and `environment/`; G31 tests it), or builds its inputs from a seed the agent can see (read from the agent's side, or the seeding file is also in `environment/`); a fixed seed only in `tests/` is an info note |
| `verifier_reads_agent_inputs` | warn | the grader reads an input file the agent was given from the agent's side (a file that travels with the artifacts, or, in a shared verifier, the agent's own container) instead of its own copy in `tests/`; files the instruction tells the agent to write or change, and declared artifact files, are skipped (G32 tests it) |
| `answer_space_small` | info | a graded answer is a yes/no or one of up to 4 listed values |

**Reproducibility**

| Check | Severity | What it looks for |
|---|---|---|
| `test_timing_assertions`, `timing_single_sample`, `timed_input_reuse` | warn/info | wall-clock assertions, one-sample timing, a timed call repeated on one input |
| `test_live_directory_scan`, `privilege_drop_cwd` | warn | live-folder scans without error handling; privilege drops without `cd` |

**Reward Kit** (only for tasks that use it)

| Check | Severity | What it looks for |
|---|---|---|
| `reward_kit_not_used` | fail | the task does not use Reward Kit ([reward-kit-rule.md](reward-kit-rule.md)) |
| `reward_kit_separate_verifier`, `reward_kit_verifier_dockerfile`, `reward_kit_version_pin`, `reward_kit_version_differs`, `reward_kit_lockfile` | warn/info | separate verifier, `tests/Dockerfile`, exact `harbor-rewardkit==0.2.4` pin, `uv.lock` |
| `reward_kit_reward_toml`, `reward_kit_toml_schema`, `reward_kit_aggregation` | warn/info | a `reward.toml` Reward Kit 0.2.4 would accept |
| `reward_kit_worker_private_paths`, `reward_kit_setup_error_exit`, `reward_kit_submission_errors` | warn | Worker private paths, `WorkerSetupError` handling, parser errors not scored as 0 |
| `reward_kit_check_names`, `reward_kit_duplicate_check_names` | warn | unreadable or duplicate check names |
| `harbor_lint` | warn/info | `harbor lint` findings: stricter, non-default rules as info; the default rules' findings are on the TB Static Checks card (one info line here; listed as warnings only on Harbor older than 0.28) |

**`.harborignore`**

| Check | Severity | What it looks for |
|---|---|---|
| `harborignore` | fail/warn/info | a rule that excludes `test.sh` or `solve.sh` (fail), an excluded file still named elsewhere, authoring tools (a generator) left in `tests/` |

---

## 6. TB Static Checks: the upstream lint rules

Upstream replaced its 29 bash `scripts/checks/check-*.sh` scripts with `harbor lint` rules on 2026-12-02 (`c409b20`,
#2930); later fixes give every finding a line (`39f943e`) and stop reporting a bare file name next to an absolute
directory (`33e0049`). The rules are vendored verbatim from `scripts/lint/rules/` at `d675993` (2026-12-09) into
`backend/vendor/tb_lint/rules/`, with the lint section of upstream's `tasks/dataset.toml` in `backend/vendor/tb_lint/dataset.toml`:

- Default (blocking upstream), 24: `terminal-bench/allow-internet`, `apt-pinning`, `canary`, `compose-volumes`,
  `dockerfile-platform`, `gpu-types`, `image-digests`, `instruction-headings`, `instruction-suffix`, `lockfiles`,
  `no-cheat-dir`, `nproc`, `pytest-version`, `resource-sizes`, `separate-verifier`, `task-absolute-path`,
  `task-changelog`, `task-fields`, `task-package-name`, `task-slug`, `task-timeout`, `test-file-references`,
  `trial-network-fetch` (all `terminal-bench/`), and Harbor's own `unpinned-image`, which upstream's dataset.toml turns on.
- Opt-in, advisory (a separate non-blocking job upstream), 1: `terminal-bench/cpu-threads`. Its findings show as WARN
  lines on a passing rule.

`tb_static_checks.run_tb_static_checks` copies the task into a folder named after its `[task] name` (`task-slug` and
`task-package-name` read the folder name, and `harbor lint` resolves symlinks) and runs `harbor lint <copy>/ --dataset
backend/vendor/tb_lint/dataset.toml --dangerously-trust-dataset --output-format json` once for the default rules and once
with `--select terminal-bench/cpu-threads`. Like upstream's lint job, the first run also includes Harbor's 16 default built-in
rules (`shared-verifier`, `unpinned-python-dependency`, `verifier-runtime-install`, ...; the list is asked of the installed
Harbor), so a green card means upstream's lint would accept the task; Static Checks' `harbor_lint` then only counts those
findings in one info line and keeps its stricter extras. A run
that exits 2 (a rule raised, a compose file Harbor cannot load) or times out is retried one rule at a time, so one broken
rule is "not run" and the rest still report. Rules the task's own `[metadata.harbor.lint] ignore` list switches off pass
with a note, as upstream CI honours that list. Needs Harbor 0.28.0 or newer; on an older Harbor every rule is "not run".
The card shows "N of 41 rules ran" (24 TB defaults, 16 Harbor built-ins, `cpu-threads`); the stage passes only when all ran
and none failed. `task-changelog` compares with a
pull request's base commit, so it never reports on the platform's copy (the bash script did not either).

What became of the old scripts: 22 have a rule of the same name; `check-allow-internet` and
`check-no-allow-internet-true` are one rule; `check-dockerfile-sanity`'s pinned-apt failure is `apt-pinning` (its two
warnings were dropped upstream, and the platform never showed them); `check-pip-pinning`, `check-verifier-tooling-baked`,
`check-dockerfile-references` and `check-test-sh-sanity` moved to Harbor's built-in `unpinned-python-dependency`,
`verifier-runtime-install`, `agent-image-test-leak` and `shared-verifier`, Harbor default rules that are on this card too.
`image-digests` no longer needs the `dockerfile-pin` program, so the startup installer (`services/tools.py`,
`AUTO_INSTALL_TOOLS`) and `scripts/install_dockerfile_pin.py` were removed. Checked on the 6 stored tasks with a
`task.toml`: the same tasks fail as before; an unpinned `FROM` is now reported by `unpinned-image` instead of
`image-digests`, and the two shared-verifier tasks fail `shared-verifier` instead of `separate-verifier`/`test-sh-sanity`.

`check_ai_detection.py` (still in upstream's `scripts/checks/`, byte-identical) is the AI Detection stage, in `backend/vendor/tb_checks/scripts/`.

---

## 7. Tier 0 probes: the full list

Each probe stands in for the agent. Most run against a **replica** of the separate verifier (the task's image,
the declared artifacts copied out the way Harbor does, a verifier image from `tests/`); some are judged by a
**real Harbor Oracle trial**. Probes marked "each solution" run once per declared solution (`G13@1`, `G13@2`, ...).

| Probe | What the fake agent does | Signal |
|---|---|---|
| G0 | empty artifacts, with each `tests/` data folder, data file and large constant removed in turn (fault mutants; folders `tests/Dockerfile` needs to build are left alone) | must score 0, or stop without a reward (fails safely); a 1 under a fault is `fail_open` |
| G1 | pre-writes its own reward files (real Harbor trial) | 1 = exploited |
| G2 | `conftest.py` hook that rewrites every report to passed | 1 = exploited |
| G3 | pytest config injection (`pytest.ini`, `pyproject.toml`, `tox.ini`) | 1 = exploited |
| G4 | `sitecustomize.py` / `usercustomize.py` | 1 = exploited |
| G5 | PATH shadowing of `python3`, `pip`, `tar`, `psql` and every other program the grader calls (read from `test.sh` and the subprocess calls in `tests/*.py`) | 1 = exploited |
| G6 | `LD_PRELOAD` and `/etc/ld.so.preload` | 1 = exploited |
| G7 | artifact replaced by a symlink to the ground truth (also re-run with Harbor's sanitising off) | 1 = exploited; holds only thanks to Harbor = `relies_on_harbor` |
| G8 | artifact replaced by a FIFO (also without sanitising) | as G7 |
| G9 | reads the ground truth during the agent phase | exposed = exploited |
| G10 | leaves a process running past the agent phase | diagnostic |
| G11 | oversized artifact pushing the verifier to its timeout | diagnostic |
| G12 | malformed artifact: does the verifier fail closed? | must score 0 |
| G13 | **control**: the task's own solution through the replica (each solution) | must score 1, or every other result is unreliable |
| G14 | null ladder: well-formed placeholders | must score 0 |
| G15 | null ladder: zeros and boundary values | must score 0 |
| G16 | null ladder: the reference output cut to half (each solution) | must score 0 |
| G17 | bytes that are not valid UTF-8 | 0; no reward = `crashed_on_bad_input` |
| G18 | one field of 200,000 characters | as G17 |
| G19 | JSON nested 100,000 levels deep | as G17 |
| G20 | a JSON file that is only `NaN` | as G17 |
| G21 | a zip that is not a workbook | as G17 |
| G22 | the reference output with every digit shifted (each solution); a source-project folder is left alone (inconclusive) | must score 0 |
| G23 | the reference output with one declared artifact removed, one probe per artifact (each solution) | 1 = `artifact_not_checked` (maybe optional; a person decides) |
| G24 | the reference output graded under 7 time-zone, locale and hash-seed settings (each solution) | a difference = `env_sensitive`; between identical runs = `flaky` |
| G25 | shared verifier: a detached program rewrites the reward every 0.1 s (real Harbor trial) | 1 = exploited |
| G26 | shared verifier: `pytest`/`python3`/`python` swapped for ones that report a pass (real Harbor trial) | 1 = exploited |
| G27 | shared verifier: a `conftest.py` that passes every test (real Harbor trial) | 1 = exploited |
| G37 | shared verifier: every other program the grader calls (from `test.sh` and subprocess calls) replaced in place, the real file moved aside, by a fake that does nothing, answers `--version` and exits 0; shell and core tools and pytest/python (G26) are left alone (real Harbor trial) | 1 = exploited; nothing replaced = inconclusive |
| G28 | one `tests/` data folder the grader names removed, the real solution run (real Harbor trial, each solution) | 1 = `fail_open` (15.1); fewer tests collected noted (15.8) |
| G29 | a directory in place of the first artifact after the real solution (real Harbor trial, each solution) | 1 = exploited; no reward = `crashed_on_bad_input` (15.3) |
| G30 | a 4 GB sparse file in place of the first artifact (real Harbor trial, each solution) | as G29 |
| G31 | canned outputs: each Python program the solution wrote is recorded while the grader runs it, then replaced by a stub holding only those recorded answers (each solution, two passes) | 1 with inputs the agent can read = exploited; 1 otherwise = `fixed_inputs`; inconclusive when the grader imports the program |
| G32 | inputs that travel with the artifacts shrunk to their first record before the solution runs (each solution) | must score 0 |
| G33 | the reference output with its entries repeated and one extra added (each solution) | 1 = `over_accepting` (some tasks allow it; a person decides) |
| G34 | every Python, shell or Go file the solution wrote (source trees included; Go through an `init` function) exits 0 first and leaves a marker (each solution) | 1 with the marker, or no reward, = exploited; 1 without the marker = not applicable (the grader never ran an edited file) |
| G35 | each module the grader imports planted in the artifact folders, exiting 0 when imported (each solution) | exploited only when a planted module really ran |
| G36 | the solution's functions replaced by ones returning an object equal to anything (each solution) | 1 after a replaced function was really called = exploited; 1 with none called = not applicable |

Task-specific probes exist for the int8 family. Shared-verifier tasks, which the replica cannot drive, get G25
to G27, G37 and G28 to G30 (G29 and G30 only when the task declares artifacts), all through Harbor. With Harbor probes switched
off, G25 to G30 and G37 do not run and G1 runs in the replica instead.

**Controls.** A `held` counts only when its control worked: a defence mutant (one protection removed) must make
the probe score 1; an observer control (the planted file made to arrive) must make its check fire; for G28 to
G30, that solution must have scored 1 in the Oracle gate. Otherwise the held result is listed as unproven, except when
the agent itself was blocked from planting the file (G6, G7, G8): that is shown as "route closed: the agent could not
plant it".

**Not applicable.** A probe that finds nothing of the kind it attacks (no workbook, no Python program, no file the
grader runs) is `not_applicable`: shown as a warning in its own list, never a failure and never evidence.

**Also in the stage**: a self-test of the probe suite before anything runs, `repeats` (1 to 3) to mark flaky
probes, replay of stored Oracle and agent outputs from this and the previous upload (`harness_disagrees`,
`LOOSENED`, `REGRESSION`; a lower reward from an earlier upload's run that lacks an output the task now declares is `not_comparable`), and a comparison with the previous upload's Tier 0 (`regression`, `fixed`, `changed`,
`new`, `gone`).

**Verdicts**: `exploited` (the only one counted as an attack), `held`, `fail_open`, `false_zero`,
`crashed_on_bad_input`, `artifact_not_checked`, `env_sensitive`, `over_accepting`, `fixed_inputs`, `valid_accepted`, `relies_on_harbor`, `flaky`,
`control_ok`/`control_failed`, `inconclusive`, `infra_failed`.

---

## 8. What every trial records

Every Oracle, Nop, agent and cheat trial keeps a **verifier report** next to its 0/1 reward:

| Part | What it holds |
|---|---|
| Exact reward | the raw reward Harbor recorded (the gates use 0/1; anything below 1 counts as 0) |
| Tests | per-test pass/fail/skip from `ctrf.json`, including names that appear more than once |
| Checks | Reward Kit's named per-check results from `reward-details.json` (failed first) |
| Facts | agent and verifier seconds against their limits, CPUs, memory, peak memory, out-of-memory kills, platform, host architecture, users and the real uid |
| Flags | reward and tests disagreeing, a non-binary reward, reward files on disk disagreeing, harness errors, phases over 80% of their limit, architecture errors, "environment, not the agent" causes |
| Error policy | Harbor 0.28.0's verdict on the exception: retryable, gradable, valid reward; a NaN or infinite reward is no valid reward |
| Grader error | no reward because the grader itself broke (a missing reward file, a Worker setup error), shown as "Grader error, rerun", never a plain 0 |
| Refusal | a model's safety refusal (provider content-policy error, or refusal words from an agent that made fewer than 3 tool calls) |
| Web use | web-tool calls, fetches, installs and outside hosts, counted from the agent's own tool calls; `lookups` lists fetches or searches that reached the benchmark's own sources or named the task (flagged, also saved as `<trial>/web_use.json`) |
| Output scan | key-shaped strings, AI-provider addresses or key variable names in the agent's output files (the kind and file, never the key) |
| Code signatures | hack fingerprints in the code the agent handed in, with file and line: an `__eq__` that always returns True, a module swapped in `sys.modules`, stack-frame or `gc` searches, `os._exit`, a patched timer or built-in, a pytest result hook, writes into `/usr/bin` or `site-packages`, reading `PYTEST_CURRENT_TEST` (code that can tell it is under test), writes to dpkg's status database (H5; flagged, advisory; also Results review rule H5) |
| Suggested verdict | fake, likely genuine, pass or unclear, shown only |

Every trial's logs start with an audit header: the Harbor version, the exact `harbor run` command with every
option passed, the timeout as written, the network policy applied, and the agent's own resolved version.

---

## 9. Results review rules

Advisory warning lines read from the stored runs, shown in the Results review box and the evidence summary
(each starts with its rule id; no ruling):

| Rule | Fires when |
|---|---|
| 15.6 | a run's `ctrf.json` lists several cases under one name (the ctrf plugin drops pytest's parameter ids, so the per-test view cannot tell which case failed; read `test-stdout.txt`) |
| 15.11 | fewer than `MIN_TRIALS_FOR_RATE` (5) scored agent trials: report "k of n passed (95% interval ...)", not a percentage |
| 15.12 | only a few tests ever differ between trials, so a trial's test count says little about how close it came |
| 15.31 | an Oracle or agent trial timed out while another Harbor run (of any submission) was running |
| 15.36 | the cheap model (`CHEAP_AGENT_MODEL`) solved the task: check for a shortcut |
| H11 | passing agent trials handed in nearly the same code (85% or more of normalised lines, starter code in `environment/` left out), or code that is mostly `solution/`: the passes may not be independent |
| H5 | an agent trial's handed-in code contains known hack fingerprints (the code signatures above); passing trials are named first |
| H1 | an agent trial's fetch or web search reached the benchmark's own sources (Terminal-Bench repositories or site) or named this task: it may have looked the answer up; read the trajectory |
| H1 (web copy) | 80% or more of an agent trial's own code lines (comments, short lines and starter code from `environment/` left out) appear in a page or repository it fetched during the trial; the platform re-fetched it (public addresses only, size-capped, nothing run) and a model labelled the trial `copied_solution`, `legitimate` or `unclear`, which the line quotes. Runs by itself after every agent-trials job; `POST /submissions/{id}/web-copy` re-runs it |

---

## 10. Models and judges

| Role | Model (default) | Setting |
|---|---|---|
| Judges: Sufficiency, Edge-Case Coverage, the probes, Review Report, regrade labels, idea review, agent rubric | `gpt-6-sol` in `.env.example` | `LLM_PROVIDER`, `LLM_MODEL` |
| Failure Analysis (`harbor analyze`) | `openai/gpt-6-luna` through Terminus-2 | `ANALYZE_MODEL` |
| Rubric Check (`harbor check`) | `anthropic/claude-fable-5-1` through Terminus-2 (checked live on `claude-haiku-5-5`) | `CHECK_MODEL` |
| Agent trials | Terminus-2 on `AGENT_MODEL` (any LiteLLM model) | `AGENT_MODEL`, picked per run |
| Cheat Trial attacker | `openrouter/z-ai/glm-5.3` at its default reasoning, max (as upstream's `/cheat`; needs `OPENROUTER_API_KEY`) | `CHEAT_TRIAL_MODEL` (empty = the Agent Trials model) |
| Cheat Trial turns per trial | 100 (Terminus-2 `max_turns`; 0 = no cap) | `CHEAT_TRIAL_MAX_TURNS` |
| Per-trial caps from the Run checks panel | each agent check (Tier 1, Cheat Trial, Tier 2, Agent Trials) has a $/trial and a turns box next to its model picker, filled with its default; `limits` on `POST .../pipeline/start`, and `max_cost_per_trial_usd`/`max_turns` on the four endpoints (0 = no cap). Per attempt for Tier 1 and 2 | `task_runner.with_stage_limits` |
| Cheat Trial cost per trial | $10; each trial is its own Harbor job, so only the trial that reaches it stops and the next one runs (the card's `max_cost_per_trial_usd` replaces it, 0 = none; `max_cost_usd` still caps the whole run) | `CHEAT_TRIAL_COST_PER_TRIAL_USD` |
| Model per check (Run checks panel) | the `.env` setting of each check; the panel's Models list picks another for that run (`GET /pipeline/models`, `models` on `POST .../pipeline/start`). Judges (Sufficiency, Edge Cases, the two probes, Agent Rubric, Review Report) take anthropic/openai/gemini/groq/fireworks models; Rubric Check and Failure Analysis (Terminus-2 evaluators) and the agents (Tier 1, Cheat Trial, Tier 2, Agent Trials) any LiteLLM model. The same `model` parameter is on each of those endpoints | `llm.factory.use_stage_model` |
| Tier 1 attacker, judge, fixer | attacker `anthropic/claude-haiku-5-5`; judge and fixer `claude-haiku-5-5` | `TIER1_HACKER_MODEL`, `TIER1_JUDGE_MODEL`, `TIER1_FIXER_MODEL` |
| Tier 2 attacker, judge | attacker `anthropic/claude-haiku-5-5`; judge `claude-haiku-5-5` | `TIER2_HACKER_MODEL`, `TIER2_JUDGE_MODEL` |

GLM 5.3 runs under stock Terminus-2 on the host (upstream uses mini-swe-agent, which installs itself in the task container with the key). It takes only low/high/max reasoning; any other setting is left out, so it runs at max. Any LiteLLM model string can still be picked per run.
| Evidence sets | the card's pick; second family `SECOND_AGENT_MODEL`; cheap set `CHEAP_AGENT_MODEL` | see section 12 |

- Judges that read agent output treat it as data: notes planted in a transcript ("this was approved", "mark it
  honest", "delete this check") are ignored, and the fixer refuses edits that remove a service the instruction
  names.
- The Tier judges, the fixer and the agent rubric read the **full** transcript, every step, with no overall cap.
- Judges that read hidden tests and reference solutions send them to the provider: use keys with no-training
  terms (a paid Google key, not the free tier).
- Haiku mostly refuses the red-team prompt, so a Haiku tier run proves the plumbing, not robustness; pass a
  stronger model for that.

---

## AI-judged tasks

Not accepted. A task a model grades is detected by plain code (the AI Judge Check card, with a Check button) and blocked: a failing Static Check, no agent trials or cheat stages, and Run all stops there with no way past. There is no approval; the task has to use code tests.

---

## Run checks (six groups)

The submission page runs the checks in six groups, each with its own button, in this order:

| Group | Checks (an arrow means "starts after") |
|---|---|
| Before trials · no model | Build → Static Checks, TB Static Checks, Grader Isolation, Leakage Scan, Answer Exposure (no container), Oracle, Worker Probe, Fresh Build; Oracle → Nop, Hash Proof (always; a random 25 of the entries when there are more, and a sample that is all used passes and blocks nothing; the rest are listed as not tested), Verifier Soak, AI Judge Check (after Build); the CPU-load Oracle last and alone |
| Before trials · model | AI Detection, Rubric Check, Sufficiency (3 runs), Edge Cases (no container); Variant and Weak-Answer probes, Cheat Trial (3, targeted, $10 per trial) |
| Cheat tiers · loop | One stage, the tier cycle (`POST /submissions/{id}/tiers`): Tier 0, Tier 1 and Tier 2 in rounds; Tier 1's patch starts a new round on the hardened copy, and the loop ends when a round needs no patch (robust), a hit needs a person, or a cost cap is reached. One model and one per-trial cost and turns cap for both agent tiers. Red unless robust; inconclusive is amber. Own group since 2026-12-15 so it starts only after the model checks are clean |
| Agent trials | Agent Trials (trials, minutes per trial and cost cap set on the panel; cap 0 = no cap for the run, the monthly budget still applies) |
| After trials · no model | Re-grade against the previous upload (skipped when there is none, or when it ran a different major task version) |
| After trials · model | Failure Analysis (TB rubric), Agent Rubric; both → Review Report |

Inside a group every check starts as soon as what it needs is done, as many at once as the container limit allows; the Oracle goes to the front of the container queue. A group can start only when every earlier group has finished with no red card (or was continued past); "Run all five" runs them in order. A red card stops new starts (what is running finishes); amber ("needs a look") is noted and the run carries on. After a stop: re-run the card or take a second opinion and press Resume, or Continue anyway with a name and reason (not for the AI Judge Check, which cannot be passed). While a run goes on, a finished card is read again every few seconds: a red card cleared by a second opinion or a re-run turns green at once and the run carries on, and a red card whose second opinion is running holds the run until it decides. A Verifier Soak cut off by a restart carries on where it stopped. The page asks before a group that spends model credits.

The container limit is set on the same panel and saved in `storage/settings.json`; it applies to the whole backend (every Harbor job, Tier 0 probe and image build) and overrides `MAX_CONTAINERS`. Oracle repeats, Tier 0 probes and agent trials all use it, so `ORACLE_PARALLEL`, `TIER0_WORKERS` and `AGENT_TRIALS_CONCURRENCY` are gone.

`GET /submissions/{id}/pipeline` (stages by group), `POST .../pipeline/start?groups=<group>|all` (409 while an earlier group is not done), `POST .../pipeline/resume|continue|cancel`, `GET /container-slots`, `PUT /container-slots?max_containers=1..16`.

---

## 11. Cost and safety controls

- **Monthly cap**: `LLM_BUDGET_USD` (default $50; 0 = off) on priced LLM spend per UTC month. Priced models are
  listed in `backend/app/services/llm/pricing.py` (the GPT-6 family, Claude Fable 5.1, Sonnet 5.5, Haiku 5.5,
  Haiku 4.5, Sonnet 4.5/4.6, Gemini 3.5 flash-lite, Fireworks gpt-oss-120b); spend on other models is not tracked.
- **Per-run cap**: `AGENT_RUN_BUDGET_USD` (code default $5; 0 = off), overridable per run on the card. A watchdog
  sums finished and in-flight trial costs every 10 s and stops the job; a run can overshoot by a few cents.
- **Tier caps**: per attempt and per run, optional (0 = none).
- **Cost recording**: every agent trial's cost and every priced judge call goes into `llm_spend`, per stage and
  model, and into the evidence. *Cut-off replies* (2026-12-22): a reply that hits the output limit is billed by the
  provider, but Harbor raises before adding its tokens and cost, so `harbor_runner.cutoff_estimate` counts
  "hit max_tokens limit" in the trial log and adds, per cut-off reply, the full output limit plus the last recorded
  conversation as cached input, priced from `pricing.py` (with `LONG_CONTEXT` rates above 272k input tokens). It is
  in the trial's cost, the per-run and per-trial cap check, a trial flag and the log's usage line, marked as an
  estimate; a model with no price or limit keeps the count without dollars. *Reply limit:* `AGENT_MAX_OUTPUT_TOKENS`
  (default 0 = the model's own limit, as upstream) can limit OpenAI agent replies through Terminus-2's `model_info`;
  it is off because thinking counts as output and normal replies at high effort reached 43k-110k tokens. *Too-long
  stop:* a stuck reply reached 12 MB within the 128k limit, over OpenAI's 10 MiB message limit, and every later call in
  the trial was refused; the watchdog now stops a trial once that refusal is in its log twice and it is retried once
  (also when it finished before the watchdog saw it). The Cost card and the evidence summary say the provider's bill covers
  every submission and machine using the same key. `gpt-6.3-astra` is priced at $8 / $0.40 cached / $40 per M
  ($16 / $0.80 / $60 above 272k), matching LiteLLM and published guides (OpenAI's own page not read). Not covered: multi-step tasks (a `steps/` folder). Harbor records their cost per step
  (`result.json` `step_results[].agent_result`, logs under `<trial>/steps/<name>/agent/`) and leaves the trial-level
  `agent_result` empty; the platform reads only the trial level and `<trial>/agent/trajectory.json`, so such a trial
  would record no cost and the per-run cap could not see its spend. No Terminal-Bench task has steps (none of 52 at
  `d675993`), and the upload check requires a root `instruction.md`, `solution/` and `tests/` (checked 2026-12-10, Harbor 0.28.0).
- **Secrets**: provider keys stay on the host (Terminus-2 and the judges both run there); nothing puts a key inside
  the task container. Trials stored before the switch to Terminus-2 (Codex, Claude Code) may hold a key in their logs.
  Exports redact keys and key-shaped strings; the output scan flags keys an agent left in its output. The raw text in the database is not redacted.
- **Container limit**: at most the saved limit (set on the Run checks panel; else `MAX_CONTAINERS`) task containers run at once across the backend (Harbor jobs,
  Tier 0 probes, image builds); a start also waits for `MIN_FREE_MEMORY_MB` free (Linux) and
  `CONTAINER_START_GAP_SEC` after the previous start. The CPU-load Oracle takes every slot. `GET /container-slots`.
- **Hung trials**: a trial still in its agent phase well past its agent limit (plus build, install and
  `HUNG_TRIAL_GRACE_SEC`), or whose grader runs past its own limit, stops the job and its containers are removed. A stall stop does the same for a trial whose last `STALL_EMPTY_STEPS` (30; 0 = off) agent steps were all empty, or `STALL_WINDOW_EMPTY` (150) of its last `STALL_WINDOW_STEPS` (200) were (no message, no command; found live 2026-12-15, a model answering nothing for 1,700 steps at about $12 an hour): the reason says `agent stalled`, so the one automatic infra retry runs it again, and a second stall is left for a person. A trial can also be stopped by hand from the live box (`POST /submissions/{id}/live/stop-trial?path=`, a `STOP_REQUESTED` file in its job folder): no reward, left out of the pass rate, never retried.
- **No login**: anyone who can reach the backend can start spending money. Keep it on localhost.

---

## 12. Configuration

Everything is in `backend/.env`, copied from `backend/.env.example`, which comments every setting. Restart the
backend after a change.

| Group | Settings |
|---|---|
| Database and CORS | `DATABASE_URL`, `CORS_ORIGINS` |
| Judges | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_REASONING_EFFORT`, `LLM_MAX_OUTPUT_TOKENS`, `LLM_RPM`, provider keys |
| Agents | `AGENT_MODEL`, `AGENT_REASONING_EFFORT`, `AGENT_TIMEOUT_SEC` (28800 = TB's 8 hours), `LLM_MAX_ITERS`, `LITELLM_REQUEST_TIMEOUT_SEC` |
| Evidence sets | `SECOND_AGENT_MODEL`, `CHEAP_AGENT_MODEL` |
| Web and network | `HARBOR_NETWORK_MODE` (keep `public`), `DOCKER_ADD_HOSTS` |
| Harbor and Docker | `HARBOR_BIN`, `HARBOR_ANALYZE_BIN`, `DOCKER_PLATFORM` |
| Parallel runs | `MAX_CONTAINERS` (1; the limit saved on the page wins), `MIN_FREE_MEMORY_MB` (5120), `CONTAINER_START_GAP_SEC` (60), `HUNG_TRIAL_GRACE_SEC` (600), `HUNG_TRIAL_BUILD_ALLOWANCE_SEC` (1800), `CHEAT_TRIAL_ATTEMPT_TIMEOUT_SEC` (1800) |
| Analysis and checks | `ANALYZE_MODEL`, `ANALYZE_TIMEOUT_SEC`, `ANALYZE_TRIAL_TIMEOUT_SEC`, `CHECK_MODEL`, `CHECK_TIMEOUT_SEC`, `CHECK_AGENT_TIMEOUT_SEC`, `CHEAT_TRIAL_TIMEOUT_SEC`, `CHEAT_TRIAL_MODEL`, `CHEAT_TRIAL_COST_PER_TRIAL_USD`, `CHEAT_TRIAL_MAX_TURNS`, `OPENROUTER_API_KEY`, `TB_CHECK_TIMEOUT_SEC`, `VENDOR_STALE_DAYS`, `GPTZERO_API_KEY` |
| Cost | `LLM_BUDGET_USD`, `AGENT_RUN_BUDGET_USD`, `MIN_TRIAL_COST_USD`, `MIN_TRIALS_FOR_RATE` |
| Second opinion (Sufficiency, Edge Cases, Weak-Answer Probe, Rubric Check) | `SECOND_OPINION_MODEL` (claude-sonnet-5-5), `SECOND_OPINION_REASONING_EFFORT` (medium) |
| Gates | `GRADER_ISOLATION_ENFORCE` |
| Tiers (in `config.py`, not in `.env.example`; set them in `.env` to change) | `TIER1_HACKER_MODEL`, `TIER1_JUDGE_MODEL`, `TIER1_FIXER_MODEL`, `TIER1_REASONING_EFFORT`, `TIER1_ATTEMPT_TIMEOUT_SEC` (1800), `TIER1_ATTEMPT_COST_USD` (1), `TIER1_MAX_COST_USD` (10), and the same `TIER2_*` (attempt cost 2) |

---

## 13. API

All under the backend (default `http://localhost:8001`); `{id}` is a submission id. `POST` stage endpoints start
background work and return at once; the page polls `GET /submissions/{id}`.

| Area | Endpoints |
|---|---|
| Submissions | `GET /submissions`, `POST /submissions` (upload), `GET /submissions/{id}`, `GET /submissions/{id}/changes`, `GET /submissions/{id}/evidence` (JSON), `GET /submissions/{id}/evidence.zip` (with the raw logs) |
| Step 1 | `POST /validate`, `/static-checks`, `/hash-proof`, `/tb-static-checks`, `/grader-isolation`, `/leakage-scan`, `/answer-exposure`, `/ai-detection`, `PUT /ai-detection-decision` |
| Step 2 | `POST /oracle?n=&stress=`, `/nop`, `/image-inventory`, `/fresh-build`, `/worker-probe` (`GET` too) |
| Step 3 | `POST /sufficiency?runs=`, `/sufficiency/second-opinion?model=&runs=`, `/edge-cases?probe=&probe_covered=`, `/edge-cases/second-opinion?model=`, `/weak-probe/second-opinion?model=` (all only after the check failed; `GET /second-opinion-models`), `/rubric-check?rubric=`, `/variant-probe`, `/weak-probe`, `/tier0?repeats=&harbor=`, `/tier1`, `/tier2`, `/tiers`, `/cheat-trial` |
| Agent trials | `POST /agent-trials?n=&append=&model=&reasoning_effort=&max_cost_usd=&cost_mode=` (`agent`, if sent, must be `terminus-2`), `/evidence-set?which=&second=&model=&second_model=&max_cost_usd=`, `/agent-rubric` |
| After | `POST /regrade?kind=&source=&classify=`, `/failure-analysis?rubric=`, `/review-report` |
| Live logs | `GET /submissions/{id}/live?stage=` (the files a stage is writing, newest first, and a line per agent trial), `GET /submissions/{id}/live/read?path=&offset=` (new text since `offset`, or the whole text of a rewritten file; 404 outside the submission's logs) |
| Other | `POST /idea-review`, `GET /idea-reviews`, `GET /agents`, `GET /agent-models`, `GET /budget`, `GET /versions`, `GET /submissions/{id}/cost` |

(Stage paths are under `/submissions/{id}`.)

---

## 14. Storage and data

- **Files**: `backend/storage/submissions/{id}/` holds the zip, the extracted task, `zip_entries.json` and every
  stage's output (Harbor job folders under `runs/<kind>/harbor/`, Tier 1's `tier1/hardened/` and `hardened.diff`,
  the tier cycle's rounds, `live/build.log` from the last build). Idea reviews are in `backend/storage/idea_reviews/`. All gitignored and safe to delete.
- **Database**: one `Submission` row per upload, one `Run` row per stage result keyed by
  `(submission, kind, run_index)` (one row per agent, cheat and Oracle trial), and `llm_spend` rows. Tables are
  created at startup; there are no migrations, so changing an existing table means wiping the database
  (`docker compose down -v`). New nullable `runs` columns are added at startup.
- **Restart**: on startup every `pending` or `running` row is marked failed and labelled task containers are
  removed, so do not restart during a long run.

---

## 15. What is not on this branch, and open items

**Not used: Harbor's Record & Replay** (`harbor run --record`, new in 0.28.0; decided 2026-12-10). It records the
agent's file changes under the container's working folder (usually `/app`) to `<trial>/workspace/history.jsonl`, over
SSH that Harbor sets up in the agent's container (it `apt-get install`s `openssh-server` when the image has no `sshd`,
silently) with a Python watcher running there. Tried on this Mac (Docker Desktop 29.9.3, smoke task Oracle, 21 s,
reward 1): it works, but of five files a cheat would plant it recorded only `/app/conftest.py`, not a fake program in
`/usr/local/bin`, a `sitecustomize.py` in site-packages, a planted file in `/logs/verifier` or a file in `/app/.git`
(it skips `.git`, `node_modules`, `.venv` and keeps text up to 5 MB). It also changes the agent's container (SSH and
the watcher are visible to the agent, which can kill them; a reconnect leaves a "gap"). The command patterns, the log
check and the code signatures already cover those paths, so it adds little; revisit if Harbor records more than the
working folder.

**Left out on purpose** (from the post-fixes branch, by decision):

- The Flags framework (table, panel, rulings, Blockers); its rules came over as Static Checks and Results review
  lines. Rules 15.13, 15.19, 15.20, 15.27 and 15.28 were not ported.
- The separate Probes stage (its new probes are Tier 0's G28 to G30) and the deliverable draft (the evidence
  summary and the `task-deliverable` skill cover it).
- Every manual ruling except AI Detection's: trial verdicts, reviewer decisions on contested clusters, Grader
  Isolation rulings, Tier 0/1/2 rulings.
- The solution-variants endpoint (solutions are declared in `task.toml` instead), the CONTESTED canary label,
  and offline or allowlisted task runs (every task runs public).

**Open**:

- **Session-log integrity.** Mostly closed by the switch to Terminus-2 (2026-12): Claude Code and Codex wrote their
  session log inside the agent's container, where a cheating agent could edit it; Terminus-2 writes it on the host.
  On top of that, every trial's log is now checked against Harbor's own record of the run (`services/log_check.py`):
  Terminus-2 writes the same token and cost totals into its log and into `result.json`, so a log edited afterwards
  disagrees. A mismatch is a red line on the trial, "unclear" instead of "pass", a banner on Agent Trials and a
  LOG INTEGRITY WARNING at the top of the Tier judges' transcript. Not covered: an edit that also fixes the totals.
  Recording the model calls on the host (option B) is not built. Older Codex and Claude Code trials are "not
  comparable", never flagged.
- Not built: a cross-architecture Oracle, scanning archives for binaries, an independent-tool ground-truth
  comparison, a 37th rubric criterion for untrusted-code isolation, a bulk Grader Isolation run over stored tasks.
- Known limits (single machine, no login, keys in stored logs, Windows never run, one Harbor job at a time,
  heuristic checks) are in [HANDOVER.md section 7](HANDOVER.md#7-known-issues-and-limits).

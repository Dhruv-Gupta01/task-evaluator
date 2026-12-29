# Mini version (branch `mini`)

One page that answers one question: is this task idea worth submitting? Everything from the full platform is still
there under **All checks**; the mini page runs only this:

| Step | Passes when |
|---|---|
| Build | the image builds |
| Oracle | one correct solution scores 1 in three runs |
| Nop | an agent that does nothing scores 0 |
| Instruction Sufficiency | the judge finds no rule that only the tests know. If it finds one, a second, stronger model is asked by itself, and its answer decides |
| Agent Trials | two agent runs, Claude Code and Codex unless you pick others, see below |

A red gate stops the run before any agent is paid for.

| Agent 1 | Agent 2 | Verdict |
|---|---|---|
| fails | fails | **Submit** |
| solves it | solves it | **Too easy** |
| one solves it, one fails | | **Split**: add a trial to decide |

Only these two run by themselves. Once both have a result, **Add trials** on the page runs more, up to 10 at a time, each
with its own harness, model and reasoning. After a split the majority of all runs decides, so the first added trial
settles it; a tie is a split again. Two first runs that agree keep their verdict whatever is added, and the page shows
how many runs solved the task. An added trial that crashed does not count.

A run that crashed, or whose grader broke, is neither a pass nor a fail. The page says "No verdict yet", and Run again
repeats only that run. Passed gates are kept too. An Oracle run that scored 0 is not repeated: fix the task and upload again.

## Models

Everything is picked on the page, under **Models**: the harness (Claude Code, Codex or Terminus-2), model and reasoning of
each agent run, and the model and reasoning of the Sufficiency judge and of its second opinion ("Nobody" switches it
off). "Other model..." takes any `provider/model` name. What is selected at first:

| Picker | Selected at first | Setting that changes the first selection (`backend/.env`) |
|---|---|---|
| Sufficiency judge (3 runs, majority) | Haiku 5.5, medium | `MINI_JUDGE_MODEL`, `MINI_JUDGE_EFFORT` |
| If it fails, ask (1 run) | Sonnet 5.6, medium | `MINI_SECOND_MODEL`, `MINI_SECOND_EFFORT` |
| Agent 1 | Claude Code, Fable 5.2, max | `MINI_CLAUDE_MODEL`, `MINI_CLAUDE_EFFORT` |
| Agent 2 | Codex, gpt-6.3-astra, max | `MINI_CODEX_MODEL`, `MINI_CODEX_EFFORT` |

`LLM_PROVIDER` / `LLM_MODEL` no longer choose the mini run's judge; they still do for the stages under **All checks**.

- A submission that was run before opens with its last picks; "Reset to defaults" goes back to the table above.
- Results are reused only for the same picks: change one agent and only that one runs again; change the judge and only
  Sufficiency is asked again.
- Claude Code runs only `anthropic/` models and Codex only `openai/` ones; Terminus-2 takes any. An astra model cannot
  judge at `max`. A pick that cannot run is refused before anything is spent.

The defaults need both `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`. **There is no cost cap unless you type one** ("Cap per agent
run $"); `AGENT_RUN_BUDGET_USD` and `LLM_BUDGET_USD` still apply when set. A capped run that is stopped gives no verdict.

Both agents live inside the task container and share its memory limit (Claude Code alone can use about 1 GB). On a task
with a 1 GB limit an agent can be killed for memory and look like a fail; the page prints a memory note under such a run.
Give the task at least 2 GB before trusting "Submit".

## Different from the full version

- The Oracle runs one solution: `solve.sh` as it is, or the first value of `[metadata] oracle_solutions`. Declaring
  several is allowed but only the first is run, and identical solutions are a warning.
- Claude Code and Codex are installed inside the task container for the trial, so **that provider's API key is inside the
  container while the agent runs**. Only the mini run uses them;
  every other stage still takes Terminus-2 only. Picking Terminus-2 keeps the key outside.
- The submissions list shows four gates and the verdict.

## Running it beside the full version

It needs its own database, ports and checkout (`storage/` is per checkout):

```sh
git worktree add ../task-evaluator-mini mini
docker exec taskeval-postgres createdb -U taskeval taskeval_mini
# backend/.env: your keys, and
#   DATABASE_URL=postgresql+psycopg://taskeval:taskeval@localhost:5433/taskeval_mini
cd ../task-evaluator-mini/backend && uv sync --python 3.13 && uv run uvicorn app.main:app --port 8002
cd ../task-evaluator-mini && bun install && VITE_API_BASE_URL=http://localhost:8002 bunx vite dev --port 8081
```

Each backend has its own container limit (`MAX_CONTAINERS`), so running both at once can start twice as many containers.

## Code

`backend/app/services/mini.py` (the rule, no I/O), `backend/app/routers/mini.py` (the run and its endpoints: `GET
/submissions/{id}/mini`, `POST .../mini/start?max_cost_per_trial_usd&fresh_trials` with the picks as JSON, `POST .../mini/trials` with a list of picks, `POST .../mini/cancel`),
`src/routes/mini.$id.tsx` (the page). Tests: `backend/tests/test_mini.py`.

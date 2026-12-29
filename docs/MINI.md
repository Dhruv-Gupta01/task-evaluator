# Mini version (branch `mini`)

One page that answers one question: is this task idea worth submitting? Everything from the full platform is still
there under **All checks**; the mini page runs only this:

| Step | Passes when |
|---|---|
| Build | the image builds |
| Oracle | one correct solution scores 1 in three runs |
| Nop | an agent that does nothing scores 0 |
| Instruction Sufficiency | the judge finds no rule that only the tests know |
| Agent Trials | one Claude Code run and one Codex run, see below |

A red gate stops the run before any agent is paid for.

| Claude Code | Codex | Verdict |
|---|---|---|
| fails | fails | **Submit** |
| solves it | solves it | **Too easy** |
| one solves it, one fails | | the agent that solved it runs once more: fails = **Submit**, solves it again = **Too easy** |

A run that crashed, or whose grader broke, is neither a pass nor a fail. The page says "No verdict yet", and Run again
repeats only that run. Passed gates are kept too. An Oracle run that scored 0 is not repeated: fix the task and upload again.

## Models

| Setting (`backend/.env`) | Default |
|---|---|
| `MINI_CLAUDE_MODEL` / `MINI_CLAUDE_EFFORT` | `anthropic/claude-fable-5-2` / `max` |
| `MINI_CODEX_MODEL` / `MINI_CODEX_EFFORT` | `openai/gpt-6.3-astra` / `max` |

Both `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` are needed. **There is no cost cap unless you type one** ("Cap per agent
run $"); `AGENT_RUN_BUDGET_USD` and `LLM_BUDGET_USD` still apply when set. A capped run that is stopped gives no verdict.

Both agents live inside the task container and share its memory limit (Claude Code alone can use about 1 GB). On a task
with a 1 GB limit an agent can be killed for memory and look like a fail; the page prints a memory note under such a run.
Give the task at least 2 GB before trusting "Submit".

## Different from the full version

- The Oracle runs one solution: `solve.sh` as it is, or the first value of `[metadata] oracle_solutions`. Declaring
  several is allowed but only the first is run, and identical solutions are a warning.
- Claude Code and Codex are installed inside the task container for the trial, so **that provider's API key is inside the
  container while the agent runs**. Only the mini run uses them; every other stage still takes Terminus-2 only.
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
/submissions/{id}/mini`, `POST .../mini/start?max_cost_per_trial_usd&fresh_trials`, `POST .../mini/cancel`),
`src/routes/mini.$id.tsx` (the page). Tests: `backend/tests/test_mini.py`.

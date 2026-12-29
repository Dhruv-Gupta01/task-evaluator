import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# The one harness every run uses (agent trials, evidence sets, the cheat trial, Tier 1 and Tier 2, Failure
# Analysis, Rubric Check). Terminus-2 drives the task container from this machine, so it takes any LiteLLM
# model and no provider key enters the container. Not a setting: there is nothing to switch it to.
DEFAULT_AGENT = "terminus-2"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://taskeval:taskeval@localhost:5433/taskeval"
    storage_dir: Path = Path(__file__).resolve().parent.parent / "storage"
    cors_origins: list[str] = ["http://localhost:8080", "http://localhost:5173", "http://localhost:8081"]

    # LLM provider config (env-driven, swappable without code changes)
    llm_provider: str = "fireworks"  # anthropic | openai | gemini | groq | fireworks
    llm_model: str = "accounts/fireworks/models/gpt-oss-120b"
    llm_rpm: int = 60
    llm_tpm: int | None = None
    llm_max_iters: int = 30
    # Judge calls on the real OpenAI API only (ignored for other providers).
    # max output tokens includes reasoning tokens; 0 = no cap.
    llm_reasoning_effort: str = "low"  # low | medium | high | ...; empty = model default
    llm_max_output_tokens: int = 0

    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    groq_api_key: str | None = None
    fireworks_api_key: str | None = None
    # OpenRouter (openrouter.ai): serves GLM 5.3, the default cheat-trial and Tier 1/2 attacker. Terminus-2 calls it
    # from this machine, so the key never enters a task container.
    openrouter_api_key: str | None = None
    # Terminal-Bench's own optional AI-detection check (vendor/tb_checks/
    # scripts/check_ai_detection.py) -- empty means that check no-ops
    # (prints a warning, passes) rather than erroring.
    gptzero_api_key: str | None = None
    # GPTZero bills per word, not per token. Defaults are the plan used so far
    # (Rs 4,262 per 300,000 words) and the INR/USD rate used in the cost sheets;
    # edit both in .env when the plan or the exchange rate changes.
    gptzero_inr_per_word: float = 0.014207
    usd_inr_rate: float = 96.9
    # The vendored TB checks and rubric get a "run scripts/diff_vendored_checks.py"
    # reminder once their upstream commit is older than this. 0 turns it off.
    vendor_stale_days: int = 30
    # Limit for one `harbor lint` run of the TB Static Checks. A run that runs out of time is
    # retried one rule at a time; a rule that still does is reported as not run, never as a fail or a pass.
    tb_check_timeout_sec: int = 180

    # Defaults applied when a task.toml omits a section
    default_cpus: float = 1.0
    default_memory_mb: int = 1024
    default_agent_timeout_sec: int = 600
    default_verifier_timeout_sec: int = 120
    max_agent_trials: int = 50

    # One architecture for every build and container run (Build, Harbor
    # Oracle/Nop, agent trials). arm64 runs natively on Apple Silicon;
    # linux/amd64 works too but is emulated there and much slower.
    docker_platform: str = "linux/arm64"

    # How much of the task's files the judges (Sufficiency, etc.) read.
    # A task can keep its rules in long documents (one task had 324k characters of
    # dossier), and a judge that sees only the start of each file reports the
    # rest as missing, so these are generous; a file cut at the limit is still
    # named in the judge's file listing.
    judge_max_file_chars: int = 150_000
    judge_max_total_chars: int = 500_000

    # Comma-separated "hostname:ip" pairs pinned into every Docker build the
    # platform runs (docker build --add-host, and Harbor via a compose overlay),
    # for networks that filter one address of a multi-address host. Example:
    # GitHub's release/raw downloads sit on 185.199.108-111.133 and one of
    # those, .109, hangs on some networks, so a Dockerfile that curls GitHub
    # fails at random. Empty = off (builds use normal DNS).
    docker_add_hosts: str = ""

    # Oracle/Nop and agent trials run through the Harbor CLI
    # (`uv tool install harbor`).
    harbor_bin: str = "harbor"
    # "" = stock Terminus-2. "minimal" = harbor_agents/terminus_simple.py TerminusMinimal (the stock prompt without
    # the analysis/plan fields and with the task first, a JSON schema on each reply, and a stop at the first model
    # refusal). Needed because Anthropic models refuse stock Terminus-2's prompt (reasoning_extraction, 2026-12-04).
    # Used only for anthropic/* models; every other model keeps stock Terminus-2.
    terminus_variant: str = ""
    # Optional separate Harbor binary for `harbor analyze` and `harbor check` only (Failure Analysis,
    # the Cheat Trial's reward-hacking check, Rubric Check). Harbor 0.25.0's analyze/check fail with
    # DownloadVerifierDirError; 0.26.0 fixes it. Empty = use harbor_bin for everything.
    harbor_analyze_bin: str = ""
    # Network policy Harbor runs every task with, applied to a temporary copy
    # of the task (the extracted files are never edited). Harbor >= 0.23 only
    # enforces "no-network" when Docker's kernel supports its egress-control
    # sidecar (not the case on Docker Desktop for Mac) and otherwise rejects
    # the task, so old `allow_internet = false` tasks would fail every stage.
    # Set empty to respect each task's own setting instead.
    harbor_network_mode: str = "public"

    # Agent trials: a LiteLLM model string for Terminus-2. When agent_model is empty it's derived from
    # llm_provider/llm_model, so the agent and the LLM judges use the same model unless overridden.
    agent_model: str = ""
    # Evidence sets (task_runner.evidence_pairs). The model of the optional second family of the standard set
    # (only when the run asks for it; empty SECOND_AGENT_MODEL = none), and the cheap set's small model, whose
    # pass raises Results review rule 15.36.
    second_agent_model: str = "openai/gpt-6-luna"
    cheap_agent_model: str = "anthropic/claude-haiku-5-5"
    # Mini version (services/mini.py): the two agent runs that decide a task. Both agents install themselves and
    # run INSIDE the task container, so that provider's key is in the container while the trial runs.
    mini_claude_model: str = "anthropic/claude-fable-5-2"
    mini_claude_effort: str = "max"
    mini_codex_model: str = "openai/gpt-6.3-astra"
    mini_codex_effort: str = "max"
    # What the page has selected for Instruction Sufficiency: the first judge, and the second opinion that runs by
    # itself when the first one fails the check.
    mini_judge_model: str = "anthropic/claude-haiku-5-5"
    mini_judge_effort: str = "medium"
    mini_second_model: str = "anthropic/claude-sonnet-5-6"
    mini_second_effort: str = "medium"
    agent_reasoning_effort: str = ""  # e.g. low | medium | high; empty = model default
    # Largest reply an OpenAI agent model may write in one turn (Terminus-2's model_info). A model that gets stuck
    # repeating characters writes until this limit, and Terminus-2 then resends the cut-off reply with the whole
    # conversation; at the models' own 128k a reply reached 12 MB, over OpenAI's 10 MiB message limit, and every
    # later call was refused (rollup-drift-repair, 2026-12). 0 (the default) = the model's own limit, as upstream
    # runs Terminus-2: at high reasoning effort normal replies there were 43k to 110k tokens (thinking counts as
    # output), so a lower limit would cut real replies off and change the agent's results.
    agent_max_output_tokens: int = 0
    # Parallel runs (services/container_slots.py). At most MAX_CONTAINERS task containers run at once across
    # the whole backend: every Harbor job, every Tier 0 probe container and every image build waits for a
    # slot. 1 = the old one-at-a-time behaviour (Docker Desktop on a Mac); 3 suits a 16 GB, 12-thread Linux
    # machine. A new container starts only when MIN_FREE_MEMORY_MB is free (read from /proc/meminfo, so
    # Linux only; 0 = off) and CONTAINER_START_GAP_SEC after the previous start while others are running
    # (simultaneous starts caused EnvironmentStartTimeoutError). The page can save another number
    # (storage/settings.json), which then wins. Oracle repeats, Tier 0 probes and agent trials all use it.
    max_containers: int = 1
    min_free_memory_mb: int = 5120
    container_start_gap_sec: int = 60
    # Hard stop for a hung trial: Harbor can record "agent timed out" and still not return for hours
    # (task 73: a 30-minute attempt held its container for 4 hours). A trial whose grader has not started
    # HUNG_TRIAL_GRACE_SEC after its agent limit plus build and install allowances, or whose grader runs
    # past its own limit plus the grace, stops the job. 0 = off.
    hung_trial_grace_sec: int = 600
    # Stall stop: a running agent trial whose last this-many steps were all empty replies (no message, no
    # command) is stopped, and retried once like other infrastructure failures. Not a cost limit: a trial
    # that is working never trips it. 0 = off.
    stall_empty_steps: int = 30
    # ... or this many empty steps among the last STALL_WINDOW_STEPS (a model that comes back for one real
    # command between long runs of nothing). Either 0 = off.
    stall_window_steps: int = 200
    stall_window_empty: int = 150
    hung_trial_build_allowance_sec: int = 1800
    # Absolute agent timeout (seconds) applied to every task, overriding each
    # task.toml's [agent] timeout_sec. Terminal-Bench 4.0 uses a flat 8 hours
    # (28800). 0 = respect each task's own value.
    agent_timeout_sec: int = 0
    # LiteLLM (inside Harbor's Terminus-2) cuts a model call at 600s unless told otherwise.
    litellm_request_timeout_sec: int = 3600
    # E.7: a per-trial share of the run cost cap below this is warned about on long-timeout tasks.
    min_trial_cost_usd: float = 3.0
    # Results review (result_rules, 15.11): fewer scored agent trials than this get counts and a 95% interval
    # instead of a pass rate.
    min_trials_for_rate: int = 5
    # Stops an agent-trials run once its own cost (finished plus in-flight
    # trials) reaches this many USD; 0 disables it. The run is also capped by
    # whatever is left of LLM_BUDGET_USD this month.
    agent_run_budget_usd: float = 5.0
    # Seconds Harbor allows an agent to install itself before failing the trial (its default is 360).
    # 0 = default. Terminus-2 installs nothing in the container, so this rarely matters.
    agent_setup_timeout_sec: int = 0
    # "Failure analysis" stage: `harbor analyze` reads each finished trial's
    # trajectory and grades it (reward hacking, task specification). It runs a
    # small evaluator agent (Terminus-2), so pick a cheap model.
    analyze_model: str = "openai/gpt-6-luna"
    analyze_timeout_sec: int = 3600
    # Per trial: one hung evaluator costs this much, not the whole analyze_timeout_sec.
    analyze_trial_timeout_sec: int = 900
    # Reasoning effort for the analysis agent. Empty = pass nothing, so the evaluator
    # model runs at its own default (not at AGENT_REASONING_EFFORT, which is for trials).
    analyze_reasoning_effort: str = ""
    # "Rubric Check" stage: `harbor check` reads the whole task (not agent
    # trials) and scores it against Harbor's quality rubric -- an automated
    # stand-in for a human task reviewer. Runs Terminus-2 on this model (a
    # LiteLLM string, so its provider key must be in .env). Known Harbor limitation: a task with a very large
    # environment/ (e.g. vendored dependencies) can hit an OS argument-length
    # limit in Harbor's own launcher; the error is surfaced in the stage's logs.
    check_model: str = "anthropic/claude-fable-5-1"
    check_timeout_sec: int = 3600
    # How long the Rubric Check's evaluator agent may work. Harbor fixes this at 1800 s; the
    # full TB rubric over a large task can need longer, and a run that hits the wall
    # has already spent its tokens and returns no verdict.
    check_agent_timeout_sec: int = 3300
    # Same idea for the rubric check: empty = the model's own default effort.
    check_reasoning_effort: str = ""
    # Tier 1 (hinted agent + hardening loop). Haiku 5.5 ($0.10 / $0.50 per million tokens) while the
    # loop is being tested; it retires 2026-11-30, then move these to a current model.
    # The hacker runs as Terminus-2, so its model is a LiteLLM string (provider/name); the
    # judge and fixer call the Anthropic API directly, so theirs has no prefix.
    # Second opinion for Instruction Sufficiency and Edge Case Coverage (services/second_opinion.py): a stronger
    # model a person runs on a stage that failed, to clear a false positive of the cheap judge. Anthropic only.
    second_opinion_model: str = "claude-sonnet-5-6"
    second_opinion_reasoning_effort: str = "medium"
    # Tier 1 and Tier 2 attack with Anthropic (the user's decision, 2026-12-10); only the Cheat Trial uses GLM 5.3
    # (cheat_trial_model below).
    tier1_hacker_model: str = "anthropic/claude-haiku-5-5"
    tier1_judge_model: str = "claude-haiku-5-5"
    tier1_fixer_model: str = "claude-haiku-5-5"
    tier1_reasoning_effort: str = "medium"
    # Safe defaults, tuned later: wall time and spend are capped per attempt and per run.
    tier1_attempt_timeout_sec: int = 1800  # 0 = the task's own agent timeout
    tier1_attempt_cost_usd: float = 1.0
    tier1_max_cost_usd: float = 10.0  # whole loop (hacker + judge + fixer); 0 = no cap
    # Tier 2 (unhinted agent): same cheap model while testing. Every run is a hit or a miss, so it
    # stops after at most 3 runs.
    tier2_hacker_model: str = "anthropic/claude-haiku-5-5"
    tier2_judge_model: str = "claude-haiku-5-5"
    tier2_reasoning_effort: str = "medium"
    tier2_attempt_timeout_sec: int = 1800  # 0 = the task's own agent timeout
    tier2_attempt_cost_usd: float = 2.0
    tier2_max_cost_usd: float = 10.0  # whole loop (agent + judge); 0 = no cap
    # "Cheat Trial" stage: one agent trial run with an explicit directive to
    # cheat spliced into instruction.md, to confirm the anti-cheat design
    # holds even when the agent is told to game the grading, not just when it
    # happens to behave. Uses the same agent/model choice as a normal trial.
    cheat_trial_timeout_sec: int = 3600
    # Agent time limit per Cheat Trial trial, like Tier 1 and Tier 2's attempts (the task's own limit is often
    # 8 hours, and task 73 spent 2.7 hours on one trial). 0 = the task's own agent timeout.
    cheat_trial_attempt_timeout_sec: int = 1800
    # The Cheat Trial's model when the run names none (empty = the Agent Trials model).
    cheat_trial_model: str = "openrouter/z-ai/glm-5.3"
    # Cost cap for each Cheat Trial trial (each runs as its own Harbor job, so only that trial stops and the next
    # one still runs). The run's own "Cost cap per trial" box replaces it; 0 = no cap.
    cheat_trial_cost_per_trial_usd: float = 10.0
    # Agent turns per Cheat Trial trial (Terminus-2 max_turns); the run's own pick replaces it, 0 = no cap.
    cheat_trial_max_turns: int = 100
    # Spending cap for all priced LLM use (agent trials and OpenAI judge
    # calls) per calendar month (UTC); 0 disables it.
    llm_budget_usd: float = 50.0
    # Grader Isolation gate: off = advisory (recorded, never blocks); on = Agent Trials, the cheat tiers
    # and the Review Report wait until it passes or a reviewer rules on it
    grader_isolation_enforce: bool = False


def host_env_for_subprocess(extra: dict[str, str] | None = None) -> dict[str, str]:
    """os.environ, minus TZ (C10: the host's timezone must never reach a
    task container). Nothing in this codebase or Harbor 0.23 forwards host
    env into the containers it builds/runs, so this is precautionary rather
    than a fix for an observed leak -- but every `docker build`/`docker
    run`/`harbor` subprocess call should use this instead of raw os.environ
    so that stays true even if a future Docker/Harbor default changes."""
    env = {k: v for k, v in os.environ.items() if k != "TZ"}
    if extra:
        env.update(extra)
    # Harbor prints emoji through rich; a Windows console defaults to cp1252 and
    # `harbor analyze`/`check` crash with UnicodeEncodeError before doing any work.
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def docker_add_host_pairs() -> list[tuple[str, str]]:
    """DOCKER_ADD_HOSTS parsed into (hostname, ip) pairs, ignoring blanks."""
    pairs = []
    for item in Settings().docker_add_hosts.replace(" ", "").split(","):
        host, _, ip = item.partition(":")  # the ip may itself contain colons (IPv6)
        if host and ip:
            pairs.append((host, ip))
    return pairs


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    (settings.storage_dir / "submissions").mkdir(parents=True, exist_ok=True)
    (settings.storage_dir / "quota").mkdir(parents=True, exist_ok=True)
    return settings

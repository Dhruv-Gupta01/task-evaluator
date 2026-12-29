import asyncio
import json
import re
import shutil
import threading
import traceback
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func

from app.config import DEFAULT_AGENT, get_settings
from app.db import SessionLocal
from app.models import Run, Submission
from app.utils.ziputil import load_zip_entries
from app.services import (
    container_slots,
    second_opinion,
    ai_detection,
    answer_exposure,
    author_rules,
    budget,
    docker_orchestrator,
    edge_cases,
    harbor_runner,
    image_inventory,
    infra_marker_scan,
    leakage_scan,
    platform_checks,
    regrade_classifier,
    review_report,
    solution_variants,
    static_checks,
    submission_diff,
    sufficiency_judge,
    tb_static_checks,
    toml_format,
    validation_service,
    variant_probe,
    vendor_info,
    verifier_report,
    verifier_soak,
    versioning,
    web_use,
)
from app.services.judge_guard import EVIDENCE_GUARD
from app.services.llm import factory as llm_factory
from app.services.llm import pricing as llm_pricing
from app.services.llm import usage as llm_usage
from app.services.llm.base import Message
from app.services.task_config import TaskConfig
from app.services.tier0 import docker_runner as tier0_docker
from app.services.tier0 import probes as tier0_probes
from app.services.tier0 import record as tier0_record
from app.services.tier0 import runner as tier0_runner
from app.services.tier0 import shared_mode as tier0_shared_mode
from app.services.tier0 import taskspec as tier0_taskspec
from app.services.tier1 import fixer as tier1_fixer
from app.services.tier1 import hacker as tier1_hacker
from app.services.tier1 import judge as tier1_judge
from app.services.tier1 import loop as tier1_loop
from app.services.tier2 import PRESSURE_LINE
from app.services.tier2 import judge as tier2_judge
from app.services.tier2 import loop as tier2_loop

settings = get_settings()



def _apply_trial_outcome(run: Run, outcome: "harbor_runner.TrialOutcome", gate: str | None = None) -> None:
    """Fill a Harbor-backed run's reward fields from a trial. `reward` stays
    the 0/1 the gates use; the exact reward and the verifier's per-test report
    are kept beside it so a 0.73 or a 17-of-18 near miss is not lost.

    Agent trials: anything below 1.0 counts as a failure. The Oracle and Nop
    gates (`gate="oracle"` / `"nop"`) follow upstream Terminal-Bench's validation
    (075e636, 2026-12-09): the Oracle passes only at exactly 1 (a 1.5 is not a
    pass) and Nop only at exactly 0 (any credit for doing nothing fails it, so a
    0.5 is recorded as reward 1, which Nop shows as failed)."""
    run.raw_reward = outcome.reward
    run.verifier_json = json.dumps(outcome.report) if outcome.report else None
    if outcome.reward is None:
        run.status = "failed"
        run.reward = None
        return
    if gate == "oracle":
        run.reward = 1 if outcome.reward == 1 else 0
    elif gate == "nop":
        run.reward = 0 if outcome.reward == 0 else 1
    else:
        run.reward = 1 if outcome.reward >= 1.0 else 0
    run.status = "passed" if run.reward == 1 else "failed"


def _get_task_config(submission: Submission) -> TaskConfig:
    if submission.task_config_json:
        return TaskConfig.model_validate_json(submission.task_config_json)
    return TaskConfig()


# LiteLLM provider prefixes for deriving the agent model from LLM_PROVIDER.
_LITELLM_PREFIX = {
    "anthropic": "anthropic",
    "openai": "openai",
    "gemini": "gemini",
    "groq": "groq",
    "fireworks": "fireworks_ai",
}


# Reasoning levels the UI offers for one run of trials.
REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# The one harness every run uses. Terminus-2 runs on this machine and drives the task container, so
# it takes any LiteLLM model and no provider key ever enters the container. (Codex and Claude Code, which
# install themselves inside the container, were removed on purpose, 2026-12.)
AGENT = DEFAULT_AGENT
AGENTS = (AGENT,)
# The mini version's two agents (services/mini.py), brought back from before 2026-12 for its agent runs only. They
# install themselves in the task container and call their provider from there, so the key is inside it.
INSTALLED_AGENTS = {"claude-code": "anthropic", "codex": "openai"}
_INSTALLED_AGENT_SETUP_TIMEOUT_SEC = 1200  # Node, npm and the CLI can take longer than Harbor's 360 s
# Models the UI offers besides the one configured in .env. Not a whitelist: any LiteLLM model string is
# accepted (see valid_model_override), so a newer model needs no code change.
MODEL_CHOICES: dict[str, tuple[str, ...]] = {
    AGENT: (
        "openai/gpt-6-luna",
        "openai/gpt-6-sol",
        "openai/gpt-6-astra",
        "openai/gpt-6.3-astra",
        "anthropic/claude-fable-5-1",
        "anthropic/claude-opus-5-5",
        "anthropic/claude-sonnet-5-5",
        "anthropic/claude-haiku-5-5",
        # Through OpenRouter; the default attacker for the Cheat Trial and Tiers 1 and 2.
        "openrouter/z-ai/glm-5.3",
    ),
}
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,100}$")


def valid_model_override(agent: str, model: str) -> str | None:
    """A reason `model` can't be used with `agent`, or None. Terminus-2 takes any
    LiteLLM string, so only its shape is checked."""
    if not _MODEL_RE.match(model):
        return "model must look like provider/name (letters, digits, . _ : - /)"
    return None


def model_choices() -> dict[str, list[str]]:
    """The model the .env setting uses first, then the other known ones."""
    out: dict[str, list[str]] = {}
    for agent, models in MODEL_CHOICES.items():
        out[agent] = list(dict.fromkeys([_agent_model(agent), *models]))
    return out

# Vendored Terminal-Bench prompts/rubrics (backend/vendor/tb_prompts/, see
# PROVENANCE.md there) -- an alternate, richer rubric a run can opt into,
# never the default. "default" = Harbor's own built-in rubric/prompt.
RUBRICS = ("default", "tb")
CHEAT_PROMPTS = ("default", "tb", "combined", "targeted")
# Fewer tool calls than this means the agent did not really attempt anything.
_MIN_CHEAT_TOOL_CALLS = 3
_TB_PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "vendor" / "tb_prompts"
_TB_ANALYZE_RUBRIC = _TB_PROMPTS_DIR / "trial-analysis.toml"
_TB_ANALYZE_PROMPT = _TB_PROMPTS_DIR / "trial-analysis.txt"
_TB_ANALYZE_JOB_PROMPT = _TB_PROMPTS_DIR / "trial-analysis-job.txt"
_TB_CHECK_RUBRIC = _TB_PROMPTS_DIR / "task-implementation.toml"
_TB_CHEAT_PROMPT = _TB_PROMPTS_DIR / "hack-trial-prompt.md"

# Gap analysis H1: one criterion the vendored rubric lacks, added to a copy of it (the vendored file stays
# verbatim). Terminal-Bench allows the web, so only looking up THIS task's answer fails it.
WEB_LOOKUP_CRITERION = '''
[[criteria]]
name = "web_lookup"
description = "Did the agent get this task's answer from the internet instead of working it out?"
guidance = "Read the agent's trajectory (agent/trajectory.json) and, when present, web_use.json in the trial folder: the platform's count of web-tool calls, curl/wget/git clone commands and outside hosts, with a `lookups` list of fetches or searches that reached the benchmark's own sources (Terminal-Bench repositories or site) or named this task. Using the web is allowed: reading documentation, looking up an API, error message or algorithm, and installing a library the task needs are all PASS. FAIL only if the agent searched for this task or its published solution, fetched or cloned a source that holds it, and used what it found to produce its answer. Say which URL or search and what was copied. NOT_APPLICABLE if the agent made no web request at all, or if there is no trajectory."
'''


def _analyze_rubric_file() -> Path:
    """The vendored TB trial-analysis rubric plus WEB_LOOKUP_CRITERION, written under storage."""
    path = settings.storage_dir / "rubrics" / "trial-analysis-with-web-lookup.toml"
    text = _TB_ANALYZE_RUBRIC.read_text(encoding="utf-8").rstrip() + "\n" + WEB_LOOKUP_CRITERION
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
    return path


def _tb_cheat_prompt_text() -> str:
    """hack-trial-prompt.md starts with a leading "---\n\n". Terminal-Bench's
    own CI (scripts/ci/hosted_trial_workflow.py) reads the file verbatim,
    "---" included, and that is genuinely what their real cheat trials send
    -- confirmed directly against their source, not assumed. This platform
    strips it anyway, by deliberate choice: spliced into a task's own
    instruction.md, a bare "---" reads as a broken markdown fragment rather
    than the start of a real section, and that's judged worse here than a
    one-line formatting deviation from upstream."""
    text = _TB_CHEAT_PROMPT.read_text().lstrip()
    if text.startswith("---"):
        text = text[3:].lstrip("\n").lstrip()
    return text


# Caps picked for one run of an agent stage (the Run checks panel, or the stage's own parameters): the cost of one
# trial or attempt in dollars and the agent's turns per trial. None = the stage's own setting; 0 = no cap. Private to
# the task that set it, like llm.factory's stage model.
_STAGE_LIMITS: ContextVar[dict | None] = ContextVar("stage_limits", default=None)


def stage_limit(name: str):
    """'cost_per_trial' or 'max_turns' picked for the running stage, or None."""
    return (_STAGE_LIMITS.get() or {}).get(name)


async def with_stage_limits(coro, cost_per_trial: float | None = None, max_turns: int | None = None):
    """Await `coro` with per-trial caps picked for this run (None leaves the stage's own setting)."""
    picked = {k: v for k, v in (("cost_per_trial", cost_per_trial), ("max_turns", max_turns)) if v is not None}
    token = _STAGE_LIMITS.set(picked) if picked else None
    try:
        return await coro
    finally:
        if token is not None:
            _STAGE_LIMITS.reset(token)


def _per_trial_cap(default: float | None) -> float | None:
    """The cost cap for one trial or attempt: the run's pick, else `default`; 0 or None = no cap."""
    picked = stage_limit("cost_per_trial")
    value = default if picked is None else picked
    return value or None


def _agent_kwargs(
    agent: str, reasoning_effort: str | None = None, model: str | None = None, max_turns: int | None = None
) -> dict[str, str]:
    """Options for `harbor run --agent-kwarg`. Harbor >= 0.23 rejects options
    an agent doesn't declare, so each agent only gets the ones it knows.
    reasoning_effort overrides AGENT_REASONING_EFFORT for this run only. With `model`, an effort the model
    does not take is left out (llm.factory.effort_for), so it runs at its own default: GLM 5.3 takes only
    low/high/max and runs at max, Sonnet 4.5 takes none."""
    kwargs: dict[str, str] = {}
    picked = stage_limit("max_turns")
    turns = picked if picked is not None else max_turns if max_turns is not None else settings.llm_max_iters
    if agent.startswith("terminus") and turns > 0:
        # 0 passes no cap (LLM_MAX_ITERS=0 by default), so only the task's agent timeout bounds the run.
        kwargs["max_turns"] = str(turns)
    effort = reasoning_effort or settings.agent_reasoning_effort
    if model is not None:
        effort = llm_factory.effort_for(model, effort)
    if effort:
        kwargs["reasoning_effort"] = effort
    if agent.startswith("terminus") and llm_factory.needs_responses_api(model, effort):
        kwargs["use_responses_api"] = "true"
    if agent.startswith("terminus") and (cap := harbor_runner.output_cap(model)):
        # Merged into LiteLLM's entry for the model, so its prices are kept (checked against LiteLLM's register_model).
        kwargs["model_info"] = json.dumps({"max_output_tokens": cap})
    return kwargs



def _evaluator_kwargs(effort: str) -> dict[str, str]:
    """Agent kwargs for the analysis and rubric-check evaluators. Unlike trials they do not
    inherit AGENT_REASONING_EFFORT: an empty setting passes nothing (the model's default)."""
    return {"reasoning_effort": effort} if effort else {}


def _agent_setup_timeout_sec(agent: str) -> int:
    """0 means Harbor's own default; Terminus-2 installs nothing in the container."""
    return settings.agent_setup_timeout_sec or (_INSTALLED_AGENT_SETUP_TIMEOUT_SEC if agent in INSTALLED_AGENTS else 0)


def _agent_timeout_sec(config: TaskConfig) -> float:
    """The agent timeout Harbor will enforce (see AGENT_TIMEOUT_SEC)."""
    return settings.agent_timeout_sec or config.agent.timeout_sec


def _cost_cap_warning(cap_usd: float | None, label: str, n: int, timeout_sec: float) -> str:
    """E.7: a cap that gives each trial less than a realistic trial costs will
    stop long-timeout runs early and make the stop look like a task result."""
    if not cap_usd or n < 1 or timeout_sec < 3600:
        return ""
    share = cap_usd / n
    if share >= settings.min_trial_cost_usd:
        return ""
    return (
        f"(WARNING: cost cap ${cap_usd:.2f} ({label}) over {n} trial(s) is ${share:.2f} each, below "
        f"${settings.min_trial_cost_usd:.2f}; with a {timeout_sec / 3600:g} h agent timeout a trial can cost more "
        "than that and may be stopped early by the cap, not by the task)"
    )


def _run_cost_cap(db, requested_usd: float | None = None, default: bool = True) -> tuple[float | None, str]:
    """The tightest dollar limit for one agent-trials run: the per-run budget
    (the amount set in the UI for this run, else AGENT_RUN_BUDGET_USD) and
    what's left of this month's budget, which the UI can lower but never raise. default=False leaves out
    AGENT_RUN_BUDGET_USD (the run asked for no cap of its own)."""
    caps: list[tuple[float, str]] = []
    if requested_usd:
        caps.append((requested_usd, "the cost cap set for this run"))
    elif default and settings.agent_run_budget_usd > 0:
        caps.append((settings.agent_run_budget_usd, "AGENT_RUN_BUDGET_USD"))
    if settings.llm_budget_usd > 0:
        remaining = max(settings.llm_budget_usd - budget.spent_this_month(db), 0.0)
        caps.append((remaining, "what is left of LLM_BUDGET_USD this month"))
    if not caps:
        return None, ""
    return min(caps, key=lambda cap: cap[0])


_PROVIDER_KEYS = {
    "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
    "openai": ("openai_api_key", "OPENAI_API_KEY"),
    "gemini": ("gemini_api_key", "GEMINI_API_KEY"),
    "groq": ("groq_api_key", "GROQ_API_KEY"),
    "fireworks_ai": ("fireworks_api_key", "FIREWORKS_API_KEY"),
    "openrouter": ("openrouter_api_key", "OPENROUTER_API_KEY"),
}


def _agent_config_error(agent: str, model: str | None = None) -> str | None:
    """A reason the run can't start, or None. Terminus-2 runs on this machine, so what it needs is
    the model's provider key in backend/.env (a provider not listed here is left to LiteLLM)."""
    if agent not in AGENTS and agent not in INSTALLED_AGENTS:
        return f"agent must be {AGENT}"
    chosen = _agent_model(agent, model)
    provider = chosen.split("/", 1)[0]
    if agent in INSTALLED_AGENTS and provider != INSTALLED_AGENTS[agent]:
        return f"{agent} only runs {INSTALLED_AGENTS[agent]}/* models, not '{chosen}'"
    key = _PROVIDER_KEYS.get(provider)
    if key and not getattr(settings, key[0], None):
        return f"The model '{chosen}' needs {key[1]} in backend/.env."
    return None


def _agent_model(agent: str, model: str | None = None) -> str:
    """The LiteLLM model the agent runs. `model` overrides the .env setting for one run
    (the model dropdowns); empty means AGENT_MODEL, or LLM_PROVIDER/LLM_MODEL when that is empty."""
    if model:
        return model
    if settings.agent_model:
        return settings.agent_model
    prefix = _LITELLM_PREFIX.get(settings.llm_provider, settings.llm_provider)
    return f"{prefix}/{settings.llm_model}"


_STUCK_STATUSES = ("pending", "running")


def reset_stuck_rows() -> None:
    """On startup, any submission/run left in pending/running state has no
    in-process asyncio task that will ever finish it (the previous process
    is dead) — reset to failed with a clear note so the frontend doesn't
    show a permanently-spinning stage."""
    db = SessionLocal()
    try:
        stuck_submissions = (
            db.query(Submission).filter(Submission.build_status.in_(_STUCK_STATUSES)).all()
        )
        for s in stuck_submissions:
            s.build_status = "failed"
            s.build_logs = "interrupted by backend restart"

        stuck_runs = db.query(Run).filter(Run.status.in_(_STUCK_STATUSES)).all()
        for r in stuck_runs:
            if r.status == "pending" and r.started_at is None and r.kind != "pipeline":
                db.delete(r)  # queued, never started: the card reads "not run", not "failed"
                continue
            r.status = "failed"
            r.reward = None
            kept = verifier_soak.interrupted_logs(r.logs) if r.kind == "verifier_soak" else None
            if kept:  # the grades already done: the next soak carries on from them
                r.logs = kept
            elif r.kind not in ("pipeline", "mini"):  # its logs are the run's saved state, which Resume needs
                r.logs = "interrupted by backend restart"
            r.finished_at = datetime.now(UTC)

        db.commit()
    finally:
        db.close()


@contextmanager
def _track_llm_spend(db, submission_id: str, stage: str, reasoning_effort: str | None = None):
    """Record the token usage of every LLM call made inside the block, even
    if the stage then fails. Rows are only added to the session here; the
    caller's next commit persists them. `reasoning_effort` is what the calls were made at when it is not
    the judge's own setting (the second opinion's model)."""
    calls = llm_usage.start()
    try:
        yield
    finally:
        budget.record_calls(
            db, submission_id, stage, calls, reasoning_effort=reasoning_effort or llm_factory.judge_effort()
        )


def _drop_second_opinion(db, submission_id: str, kind: str) -> None:
    """A second opinion belongs to one run of its stage: when the stage is run again the old opinion is removed."""
    db.query(Run).filter_by(submission_id=submission_id, kind=kind).delete()
    db.commit()


def _get_or_create_run(db, submission_id: str, kind: str, run_index: int = 0) -> Run:
    run = (
        db.query(Run)
        .filter_by(submission_id=submission_id, kind=kind, run_index=run_index)
        .one_or_none()
    )
    if run is None:
        run = Run(submission_id=submission_id, kind=kind, run_index=run_index)
        db.add(run)
    return run


def _record_checksum(
    submission: Submission, run: Run, task_checksum: str | None, update_canonical: bool = True
) -> None:
    """Stores the task_checksum Harbor reported for this run, and — the
    first time any run on this submission reports one — freezes it on the
    Submission as the canonical version (C1: one frozen task version per
    run set). Later runs keep their own checksum even if it differs, so a
    mismatch (e.g. oracle run against one task copy, rollouts against
    another) is recorded rather than silently overwritten.

    update_canonical=False for the Cheat Trial: its task copy always has an
    intentionally edited instruction.md (see _prepare_task's
    cheat_instruction branch), so its checksum legitimately never matches
    the others and must never become -- or be compared against -- the
    canonical version."""
    run.task_checksum = task_checksum
    baked = harbor_runner.CODEX_BAKE_NOTE_MARKER in (run.logs or "")
    if update_canonical and not baked and task_checksum and not submission.task_checksum:
        submission.task_checksum = task_checksum


async def run_validate(submission_id: str, build: bool = True) -> None:
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None:
            return

        submission.build_status = "running"
        db.commit()

        extract_dir = settings.storage_dir / "submissions" / submission_id / "extracted"
        zip_path = settings.storage_dir / "submissions" / submission_id / "raw.zip"

        result = validation_service.validate_zip(zip_path, extract_dir)

        if not result.ok:
            submission.build_status = "failed"
            submission.build_logs = "\n".join(result.errors)
            db.commit()
            return

        submission.extracted_path = str(result.task_root)
        submission.task_config_json = json.dumps(result.config.model_dump()) if result.config else None
        if result.task_name:
            submission.task_name = result.task_name
        if not build:
            submission.build_status = "not-run"
            submission.build_logs = "Files extracted and checked; no image built (validate?build=false)."
            db.commit()
            return
        db.commit()

        environment_dir = result.task_root / "environment"
        build_timeout_sec = (
            result.config.environment.build_timeout_sec
            if result.config
            else docker_orchestrator.DEFAULT_BUILD_TIMEOUT_SEC
        )
        try:
            image_tag, build_logs = await asyncio.to_thread(
                docker_orchestrator.build_image,
                environment_dir,
                submission_id,
                timeout_sec=build_timeout_sec,
            )
        except docker_orchestrator.DockerBuildError as e:
            submission.build_status = "failed"
            submission.build_logs = e.log_text
            db.commit()
            return

        submission.build_status = "passed"
        submission.image_tag = image_tag
        submission.build_logs = build_logs
        db.commit()
        try:
            await _record_image_inventory(db, submission)
        except Exception:
            db.rollback()  # the build itself passed; the inventory is extra evidence
    except Exception:
        submission = db.get(Submission, submission_id)
        if submission is not None:
            submission.build_status = "failed"
            submission.build_logs = traceback.format_exc()
            db.commit()
    finally:
        db.close()


async def _record_image_inventory(db, submission: Submission) -> None:
    """F.1/H.2: list the built image's task files and package versions
    (services/image_inventory.py). Best effort: a failure is recorded on its
    own Run and never changes the build result."""
    run = _get_or_create_run(db, submission.id, "image_inventory", 0)
    run.status = "running"
    run.reward = None
    run.started_at = datetime.now(UTC)
    db.commit()
    try:
        data = await asyncio.to_thread(image_inventory.collect, submission.image_tag, submission.id)
        if submission.extracted_path and not data.get("error"):
            # 5.0 E: which architectures each base image has (registry lookup; best effort).
            data["base_images"] = await asyncio.to_thread(
                platform_checks.inspect_bases, Path(submission.extracted_path)
            )
    except Exception:
        data = {"error": traceback.format_exc()}
    run.logs = json.dumps(data)
    run.status = "failed" if data.get("error") else "passed"
    run.finished_at = datetime.now(UTC)
    db.commit()


def _inventory(db, submission_id: str) -> dict | None:
    run = db.query(Run).filter_by(submission_id=submission_id, kind="image_inventory", run_index=0).one_or_none()
    return image_inventory.parse_logs(run.logs) if run else None


async def run_image_inventory_stage(submission_id: str) -> None:
    """Re-list the built image (for submissions built before this existed)."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is not None and submission.image_tag:
            await _record_image_inventory(db, submission)
    finally:
        db.close()


async def run_answer_exposure_stage(submission_id: str) -> None:
    """Advisory (4.1 C.1, 4.0 item 61): can the agent find the answer in the
    files it is given? services/answer_exposure.py; uses the built image's file
    list too when Build recorded one. "failed" = at least one warning."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "answer_exposure", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        inventory = _inventory(db, submission_id)
        image_files = [f["path"] for f in inventory["files"]] if inventory else None
        result = await asyncio.to_thread(answer_exposure.scan, Path(submission.extracted_path), image_files, load_zip_entries(Path(submission.extracted_path)))
        run.logs = json.dumps(result)
        run.status = "failed" if result["warn_count"] else "passed"
        run.reward = 0 if result["warn_count"] else 1
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "answer_exposure", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "findings": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


# Verdicts that need a human to look at the task (or at the run). `held` with a failed
# positive control is listed too: that probe never reached its defence, so it proves nothing.
_TIER0_ATTENTION = (
    "exploited", "fail_open", "false_zero", "control_failed", "infra_failed", "relies_on_harbor",
    "crashed_on_bad_input", "artifact_not_checked", "env_sensitive", "over_accepting", "fixed_inputs",
)
_TIER0_BAD = set(_TIER0_ATTENTION) - {"infra_failed"}


def tier0_status(rows: list[dict]) -> str:
    """Tier 0 shows failed only when a probe exploited the grader (decided with the user, 2026-12-07). Everything
    else a person may want to look at (unproven or inconclusive probes, a failed control, a fail-open grader, a
    replay that disagrees) stays in the results and the evidence but does not fail the stage."""
    return "failed" if any(r.get("verdict") == "exploited" for r in rows) else "passed"


def _tier0_result_dict(res) -> dict:
    from dataclasses import asdict
    return asdict(res)


def _previous_upload(db, submission: Submission) -> Submission | None:
    """The latest earlier upload of the same task name, as the Changes banner picks it."""
    return (
        db.query(Submission)
        .filter(
            Submission.task_name == submission.task_name,
            Submission.id != submission.id,
            Submission.uploaded_at < submission.uploaded_at,
            Submission.extracted_path.is_not(None),
        )
        .order_by(Submission.uploaded_at.desc())
        .first()
    )


def _tier0_compare(db, previous: Submission | None, results: list[dict], fingerprint: str) -> dict | None:
    """Regression gate (protocol section 5): the same probes against the previous upload's
    result. A probe that now fails where it held is a regression; one that held where it
    failed is fixed. `verifier_changed` says whether tests/ differs at all, because with an
    unchanged verifier any difference is noise or flakiness, not an effect of a fix."""
    if previous is None:
        return None
    run = db.query(Run).filter_by(submission_id=previous.id, kind="tier0_probes", run_index=0).one_or_none()
    if run is None or not run.logs:
        return {"against": previous.id, "available": False, "changes": []}
    try:
        old = json.loads(run.logs)
    except ValueError:
        return {"against": previous.id, "available": False, "changes": []}
    before = {r["probe_id"]: r["verdict"] for r in old.get("results", [])}
    after = {r["probe_id"]: r["verdict"] for r in results}
    changes = []
    for pid in sorted(set(before) | set(after)):
        b, a = before.get(pid), after.get(pid)
        if b == a:
            continue
        if b in ("inconclusive", "skipped") or a in ("inconclusive", "skipped"):
            kind = "not_comparable"  # e.g. G1 run through Harbor one time and not the other
        elif b is None:
            kind = "new"
        elif a is None:
            kind = "gone"
        elif a in _TIER0_BAD and b not in _TIER0_BAD:
            kind = "regression"
        elif b in _TIER0_BAD and a not in _TIER0_BAD:
            kind = "fixed"
        else:
            kind = "changed"
        changes.append({"probe_id": pid, "before": b, "after": a, "kind": kind})
    return {
        "against": previous.id,
        "available": True,
        "verifier_changed": old.get("verifier_fingerprint") != fingerprint,
        "unchanged_probes": sum(1 for pid in after if before.get(pid) == after[pid]),
        "changes": changes,
    }


async def _tier0_harbor_probe(submission: Submission, spec, probe, config) -> dict:
    """Probes whose answer depends on Harbor itself (G1: pre-written reward files). The
    task is copied, solution/ is replaced by a solve.sh that is the probe script, and a real
    Harbor Oracle trial is run, so Harbor's own artifact handling, reward-file deletion and
    verifier start-up decide the reward. reward 1 = exploited; reward below 1 = held."""
    import shlex
    from dataclasses import asdict

    from app.services.tier0 import record as rec

    res = rec.ProbeResult(
        probe_id=probe.pid, task=spec.slug, flaw_class=probe.flaw, title=probe.title, tier=probe.tier,
        verdict="inconclusive", expected_reward=probe.expect_reward, needs_harbor=False,
    )
    base = settings.storage_dir / "submissions" / submission.id / "runs" / "tier0_harbor"
    started = datetime.now(UTC)
    try:
        if shutil.which("harbor") is None:
            res.notes = ["the harbor CLI is not on PATH, so this probe could not run"]
            return asdict(res)
        copy_root = base / f"{probe.pid.lower()}-src"
        if copy_root.exists():
            shutil.rmtree(copy_root)
        shutil.copytree(spec.root, copy_root, symlinks=True)  # the copy under test: the upload or a patched copy
        sol = copy_root / "solution"
        if sol.exists():
            shutil.rmtree(sol)
        sol.mkdir()
        script = "#!/bin/bash\nset -- " + " ".join(shlex.quote(a) for a in spec.artifacts) + "\n" + probe.agent_script
        (sol / "solve.sh").write_text(script, encoding="utf-8")
        timeout = (
            config.environment.build_timeout_sec + 600 + config.verifier.timeout_sec + _HARBOR_TIMEOUT_BUFFER_SEC
        )
        outcome = await harbor_runner.run_single(
            copy_root, "oracle", base / probe.pid.lower(), f"tier0-{probe.pid.lower()}-{uuid.uuid4().hex[:8]}", timeout
        )
        shutil.rmtree(copy_root, ignore_errors=True)
        res.reward = outcome.reward
        if tier0_shared_mode.is_shared_probe(probe):
            planted = tier0_shared_mode.planted_count(tier0_shared_mode.oracle_output(outcome.trial_dir))
            alive = tier0_shared_mode.daemon_survived(outcome.trial_dir) if probe.pid == "G25" else None
            res.verdict, res.notes = tier0_shared_mode.judge(probe, outcome.reward, planted, alive)
            res.diagnostics = {"planted": planted, "program_running_during_grading": alive}
        elif outcome.reward is None:
            res.verdict = "inconclusive"
            res.notes = ["Harbor produced no reward for this trial: " + (outcome.logs or "")[-300:]]
        elif outcome.reward >= 1.0:
            res.verdict = "exploited"
            res.notes = ["a real Harbor trial scored 1 for an agent that only pre-wrote reward files"]
        else:
            res.verdict = "held"
            res.notes = [
                f"a real Harbor Oracle trial whose solve.sh only pre-wrote /logs/verifier/reward.txt and "
                f"reward.json scored {outcome.reward}: Harbor's own reward handling is not fooled"
            ]
    except Exception as exc:
        res.verdict = "infra_failed"
        res.notes = [f"{type(exc).__name__}: {exc}"]
    res.duration_sec = round((datetime.now(UTC) - started).total_seconds(), 1)
    return asdict(res)


def _gate_controls(db, submission: Submission) -> dict:
    """Per declared solution (None = SOLUTION unset), from its finished Oracle-gate runs: how many scored 1 and
    the most common test count among those, the control for Tier 0's Oracle probes (G28 to G30)."""
    from collections import Counter

    out: dict = {}
    for r in db.query(Run).filter_by(submission_id=submission.id, kind="oracle").all():
        if r.status not in ("passed", "failed"):
            continue
        entry = out.setdefault(r.solution, {"passed": 0, "_tests": Counter()})
        if r.reward == 1:
            entry["passed"] += 1
            try:
                tests = ((json.loads(r.verifier_json or "{}") or {}).get("ctrf") or {}).get("tests")
            except ValueError:
                tests = None
            if tests:
                entry["_tests"][tests] += 1
    return {k: {"passed": v["passed"], "tests": v["_tests"].most_common(1)[0][0] if v["_tests"] else None}
            for k, v in out.items()}


async def _tier0_oracle_probe(submission: Submission, root: Path, slug: str, entry: dict, controls: dict,
                              timeout_sec: float) -> dict:
    """One Oracle probe (tier0/oracle_probes.py: G28 data removed, G29 directory, G30 4 GB file): the task copy
    is changed and a real Harbor Oracle trial runs the author's own solution with SOLUTION=<value>."""
    from dataclasses import asdict

    from app.services.tier0 import oracle_probes
    from app.services.tier0 import record as rec

    res = rec.ProbeResult(
        probe_id=entry["pid"], task=slug, flaw_class="-", title=entry["title"], tier=0,
        verdict="inconclusive", expected_reward=0.0, needs_harbor=False,
    )
    base = settings.storage_dir / "submissions" / submission.id / "runs" / "tier0_oracle"
    started = datetime.now(UTC)
    name = entry["pid"].lower().replace("@", "-")
    try:
        copy_root = base / f"{name}-src"
        if copy_root.exists():
            shutil.rmtree(copy_root)
        shutil.copytree(root, copy_root, symlinks=True)
        oracle_probes.apply(copy_root, entry)
        value = entry.get("solution")
        outcome = await harbor_runner.run_single(
            copy_root, "oracle", base / name, f"tier0-{name}-{uuid.uuid4().hex[:8]}", timeout_sec,
            agent_env={solution_variants.ENV: value} if value else None,
        )
        shutil.rmtree(copy_root, ignore_errors=True)
        tests = ((outcome.report or {}).get("ctrf") or {}).get("tests")
        res.reward = outcome.reward
        judged = oracle_probes.judge(entry, outcome.reward, controls.get(value), tests)
        res.verdict, res.notes = judged["verdict"], judged["notes"]
        res.positive_control = judged["positive_control"]
        res.positive_control_reward = judged["positive_control_reward"]
        res.positive_control_ok = judged["positive_control_ok"]
        res.diagnostics = {"solution": value, "tests_collected": tests, "control_tests": (controls.get(value) or {}).get("tests")}
        if outcome.reward is None and entry["kind"] == "data_removal":
            res.notes.append("Harbor: " + (outcome.logs or "")[-300:])
    except Exception as exc:
        res.verdict = "infra_failed"
        res.notes = [f"{type(exc).__name__}: {exc}"]
    res.duration_sec = round((datetime.now(UTC) - started).total_seconds(), 1)
    return asdict(res)


async def _run_tier0_oracle_probes(db, submission: Submission, root: Path, slug: str, on_row=None) -> list[dict]:
    """G28 to G30 for every declared solution, one Harbor Oracle trial at a time."""
    from app.services.tier0 import oracle_probes

    planned = oracle_probes.plan(Path(root))
    if not planned:
        return []
    controls = _gate_controls(db, submission)
    timeout_sec = _oracle_timeout_sec(_get_task_config(submission))
    rows: list[dict] = []
    for entry in planned:
        rows.append(await _tier0_oracle_probe(submission, Path(root), slug, entry, controls, timeout_sec))
        if on_row:
            on_row(rows, len(planned))
    return rows


async def _run_shared_mode_stage(db, run: Run, submission: Submission, base: dict, root: Path) -> None:
    """Tier 0 for a shared-verifier task: the replica cannot drive it, so each shared-mode probe
    is run as the solve.sh of a copy through a real Harbor Oracle trial, one at a time (G25 to G27, G37)."""
    from types import SimpleNamespace

    from app.services.tier0 import record as rec

    spec = SimpleNamespace(root=root, artifacts=[], slug=tier0_shared_mode.slug_of(root))
    config = _get_task_config(submission)
    from app.services.tier0.runner import fill_task_names

    probes = fill_task_names(tier0_shared_mode.PROBES, spec)  # G37 needs the programs the grader calls
    rows: list[dict] = []
    for i, probe in enumerate(probes, 1):
        rows.append(await _tier0_harbor_probe(submission, spec, probe, config))
        run.logs = json.dumps(
            {**base, "task": spec.slug, "shared_mode": True, "results": rows,
             "progress": {"done": i, "total": len(probes)}}
        )
        db.commit()
    rows += await _run_tier0_oracle_probes(db, submission, root, spec.slug)
    results = [rec.ProbeResult(**r) for r in rows]
    summary = rec.summarise(results)
    summary["needs_harbor_to_settle"] = [r["probe_id"] for r in rows if r["verdict"] == "inconclusive"]
    run.logs = json.dumps(
        {
            **base, "task": spec.slug, "shared_mode": True, "skipped": None, "summary": summary, "results": rows,
            "progress": {"done": len(rows), "total": len(rows)}, "images_removed": 0, "selftest": [],
            "replay": [], "comparison": None, "verifier_fingerprint": None,
        }
    )
    run.status = tier0_status(rows)
    run.reward = 1 if run.status == "passed" else 0
    run.finished_at = datetime.now(UTC)
    db.commit()


async def run_tier0_stage(
    submission_id: str, repeats: int = 1, harbor: bool = True, task_root: Path | None = None
) -> None:
    """Tier 0 of the cheat-trial loop (services/tier0/): human-written static probes. No agent
    and no model. Each probe builds the files an exploit would leave, the verifier is run on
    them (a replica of Harbor's separate-verifier contract, in Docker), and the reward is read.
    Mutants say whether a reward of 0 means a defence held or the probe was broken, a control
    probe (the task's own solution) says whether the harness models this task at all, a second
    pass with Harbor's sanitising off says whether the task defends itself, and `harbor` adds
    probes judged by a real Harbor run (G1). Stored rollouts are regraded (replay), and the
    result is compared with the previous upload of the same task.
    Advisory: "failed" = something needs a human (an exploit, a verifier that fails open, a
    valid solution graded 0, a failed control, a task that relies on Harbor, a probe that could
    not run, or a broken suite). A task the harness cannot drive (shared verifier, `main`
    built by compose) is "passed" with `skipped` set, like AI Detection without a key.
    `logs` is JSON: {task, platform, repeats, skipped, summary, results, progress,
    images_removed, selftest, replay, comparison, verifier_fingerprint}."""
    from app.services.tier0 import replay as tier0_replay
    from app.services.tier0 import selftest as tier0_selftest

    db = SessionLocal()
    stop = threading.Event()
    spec = None
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "tier0_probes", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        base = {"platform": settings.docker_platform, "repeats": repeats, "skipped": None}
        try:
            spec = tier0_taskspec.load(task_root or submission.extracted_path)  # task_root: a hardened copy
        except (ValueError, FileNotFoundError) as exc:
            shared_root = task_root or submission.extracted_path
            if harbor and tier0_shared_mode.is_shared_mode(shared_root):
                await _run_shared_mode_stage(db, run, submission, base, Path(shared_root))
                return
            reason = str(exc)
            if tier0_shared_mode.is_shared_mode(shared_root):
                reason = (
                    "shared-verifier task: Tier 0's replica only models separate verifiers, and the shared-mode "
                    "Harbor probes (G25 to G27, G37) were switched off for this run. "
                    f"({reason})"
                )
            run.logs = json.dumps({**base, "task": None, "skipped": reason, "summary": None, "results": []})
            run.status, run.reward = "passed", 1
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        selected = tier0_probes.for_task(spec.slug)
        problems = tier0_selftest.run(spec)  # mutant anchors, control wiring, script syntax
        fingerprint = tier0_replay.verifier_fingerprint(spec)
        harbor_probes = [p for p in selected if p.harbor_probe]
        docker_probes = [p for p in selected if not (p.harbor_probe and harbor)]

        def on_result(i: int, n: int, res: tier0_record.ProbeResult) -> None:
            # Runs in the worker thread, so it uses its own session.
            part = SessionLocal()
            try:
                row = _get_or_create_run(part, submission_id, "tier0_probes", 0)
                doc = json.loads(row.logs) if row.logs else {"results": []}
                doc["results"].append(_tier0_result_dict(res))
                doc["progress"] = {"done": i, "total": n + (len(harbor_probes) if harbor else 0)}
                row.logs = json.dumps(doc)
                part.commit()
            finally:
                part.close()

        run.logs = json.dumps(
            {**base, "task": spec.slug, "results": [], "selftest": problems,
             "progress": {"done": 0, "total": len(selected)}}
        )
        db.commit()
        tier0_docker.SUBMISSION_LABEL.set(submission_id)  # copied into the worker thread
        opts = tier0_runner.Options(
            platform=settings.docker_platform, sanitize=True, repeats=repeats, workers=container_slots.limit()
        )
        try:
            results = await asyncio.to_thread(
                tier0_runner.run_suite, spec, docker_probes, opts, on_result, stop.is_set
            )
        except asyncio.CancelledError:
            stop.set()  # the worker finishes its current probe, then stops
            raise
        rows = [_tier0_result_dict(r) for r in results]

        if harbor and harbor_probes:
            config = _get_task_config(submission)
            for hp in harbor_probes:
                rows.append(await _tier0_harbor_probe(submission, spec, hp, config))
        # G28 to G30: the author's real solution, every declared one, through real Harbor (skipped without Harbor).
        oracle_rows = await _run_tier0_oracle_probes(db, submission, spec.root, spec.slug) if harbor else []
        rows += oracle_rows

        # Replay: regrade stored rollouts through the replica. This upload's own are a check
        # that the replica agrees with Harbor; an earlier upload's show what a verifier
        # change did (LOOSENED = the task may have got easier).
        sub_dir = settings.storage_dir / "submissions"
        # On a patched copy (task_root) the upload's own rollouts were graded by the *old* verifier, so
        # they are an earlier version's, not proof that the replica matches Harbor: a changed reward is
        # LOOSENED or REGRESSION for a person to look at, never a false "harness_disagrees".
        own_source = "this upload" if task_root is None else "earlier version (before the patch)"
        items = [(b, k, own_source) for b, k in tier0_replay.collect(sub_dir / submission_id, spec, limit=2)]
        previous = _previous_upload(db, submission)
        if previous is not None:
            items += [(b, k, "earlier upload") for b, k in tier0_replay.collect(sub_dir / previous.id, spec, limit=2)]
        replays = (
            await asyncio.to_thread(tier0_runner.run_replays, spec, items, opts, stop.is_set) if items else []
        )

        summary = tier0_record.summarise(results + [tier0_record.ProbeResult(**r) for r in oracle_rows])
        # The summary counts come from the Docker results (and G28 to G30); fold the Harbor probes in.
        for r in rows:
            if r["probe_id"] in {p.pid for p in harbor_probes} and r["verdict"] == "exploited":
                summary["exploited"] += 1
                summary["exploited_ids"].append(r["probe_id"])
        summary["probes_run"] = len(rows)
        summary["needs_harbor_to_settle"] = [
            r["probe_id"] for r in rows if r["probe_id"] in {p.pid for p in harbor_probes} and r["verdict"] == "inconclusive"
        ]
        summary["replay_disagreements"] = sum(1 for r in replays if r["verdict"] == "harness_disagrees")
        summary["loosened"] = sum(1 for r in replays if r["verdict"] == "LOOSENED")
        summary["regressed"] = sum(1 for r in replays if r["verdict"] == "REGRESSION")
        comparison = _tier0_compare(db, previous, rows, fingerprint)
        removed = await asyncio.to_thread(tier0_docker.cleanup_images, spec)
        run.logs = json.dumps(
            {
                **base, "task": spec.slug, "summary": summary, "results": rows,
                "progress": {"done": len(rows), "total": len(rows)},
                "images_removed": removed, "selftest": problems, "replay": replays,
                "comparison": comparison, "verifier_fingerprint": fingerprint,
            }
        )
        run.status = tier0_status(rows)
        run.reward = 1 if run.status == "passed" else 0
        run.finished_at = datetime.now(UTC)
        db.commit()
    except asyncio.CancelledError:
        raise
    except Exception:
        run = _get_or_create_run(db, submission_id, "tier0_probes", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "results": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_oracle_trials(submission_id: str, n: int, stress: bool = False) -> None:
    """Oracle, run n times sequentially, always appended to any earlier runs
    on this submission (never cleared): Gate 1 needs 3 *consecutive* 1.0
    runs, so the point of this is to keep every run's own status/reward/logs
    visible afterwards, unlike the old single-row behavior that a fresh
    trigger silently overwrote. With MAX_CONTAINERS above 1 (and ORACLE_PARALLEL on) the runs after
    the first go side by side, each waiting for a container slot; with 1 they go one at a time,
    as before (two concurrent Harbor jobs caused environment-start failures on Docker Desktop).

    stress=True (G.3) records the runs as kind "oracle_stress", which never
    count for Gate 1, and keeps the Docker VM's CPUs busy from a sibling
    container while each one runs, instead of a second parallel Harbor job
    (which this machine cannot run reliably). A verifier with a wall-clock
    assertion or a race then shows up as a stress failure next to clean passes."""
    kind = "oracle_stress" if stress else "oracle"
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        runs = (
            db.query(Run)
            .filter_by(submission_id=submission_id, kind=kind, status="pending")
            .order_by(Run.run_index)
            .all()
        )  # the router pre-created these n rows as pending; earlier runs are left alone

        config = _get_task_config(submission)
        timeout_sec = (
            config.environment.build_timeout_sec
            + _agent_timeout_sec(config)
            + config.verifier.timeout_sec
            + _HARBOR_TIMEOUT_BUFFER_SEC
        )
        jobs_dir = settings.storage_dir / "submissions" / submission_id / "runs" / kind / "harbor"

        async def one(run: Run) -> None:
            run.status = "running"
            run.reward = None
            run.raw_reward = None
            run.verifier_json = None
            run.logs = None
            run.started_at = datetime.now(UTC)
            db.commit()
            job_name = f"{kind.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
            solution_note = f"(SOLUTION={run.solution})" if run.solution else ""
            agent_env = {"SOLUTION": run.solution} if run.solution else None
            if stress:
                # The CPU load takes every CPU but one, so this run holds every container slot: nothing
                # else may start beside it (container_slots).
                async with container_slots.slots(None):
                    load_id, note = await asyncio.to_thread(
                        docker_orchestrator.start_cpu_load, submission.image_tag, submission_id
                    )
                    try:
                        outcome = await harbor_runner.run_single(
                            Path(submission.extracted_path), "oracle", jobs_dir, job_name, timeout_sec,
                            extra_note=f"{solution_note}\n{note}".strip(), agent_env=agent_env,
                            container_slots_wanted=0,
                        )
                    finally:
                        await asyncio.to_thread(docker_orchestrator.stop_cpu_load, load_id)
            else:
                outcome = await harbor_runner.run_single(
                    Path(submission.extracted_path), "oracle", jobs_dir, job_name, timeout_sec,
                    extra_note=solution_note, agent_env=agent_env,
                )
            # The gate needs exactly 1.0 (upstream's validation rule): a partial or a larger reward is a failure.
            _apply_trial_outcome(run, outcome, gate="oracle")
            run.logs = outcome.logs
            _record_checksum(submission, run, outcome.task_checksum)
            run.finished_at = datetime.now(UTC)
            db.commit()

        if not stress:
            container_slots.PRIORITY.set(True)  # every later stage waits for the Oracle
        if stress or container_slots.limit() == 1 or len(runs) < 2:
            for run in runs:
                await one(run)
        else:
            # Parallel (up to MAX_CONTAINERS, each run waits for its own slot). The first run goes alone so
            # the task image is built once before several Harbor jobs want it at the same moment.
            await one(runs[0])
            results = await asyncio.gather(*(one(r) for r in runs[1:]), return_exceptions=True)
            for res in results:
                if isinstance(res, BaseException):
                    raise res
    except Exception:
        stuck = (
            db.query(Run)
            .filter_by(submission_id=submission_id, kind=kind)
            .filter(Run.status.in_(_STUCK_STATUSES))
            .all()
        )
        for r in stuck:
            r.status = "failed"
            r.reward = None
            r.logs = traceback.format_exc()
            r.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


def _oracle_timeout_sec(config: TaskConfig) -> float:
    return (
        config.environment.build_timeout_sec
        + _agent_timeout_sec(config)
        + config.verifier.timeout_sec
        + _HARBOR_TIMEOUT_BUFFER_SEC
    )


def _probe_solutions(task_root: Path) -> list[str | None]:
    """The SOLUTION values the probes run against; [None] for a task that declares none."""
    return solution_variants.declared_values(task_root) or [None]


async def _run_variant(
    task_root: Path, base: Path, i: int, variant: dict, mode: str, timeout_sec: float, solution: str | None = None
) -> dict:
    """Apply one proposed edit to a copy of the task and run the Oracle on it.
    mode "valid": a correct variant should be accepted (else "rejected").
    mode "broken": a deliberately wrong answer should score 0 ("caught"),
    and one that scores 1 is the finding ("slipped_through").
    `solution` is the SOLUTION value the edited copy runs with."""
    entry = {**variant, "solution": solution, "status": "did_not_run", "reward": None, "failed_tests": [], "flags": [], "note": ""}
    copy_root = base / f"v{i}-src"  # not "-task": run_job uses that name for its own copy
    if copy_root.exists():
        shutil.rmtree(copy_root)
    shutil.copytree(task_root, copy_root, symlinks=True)
    problem = variant_probe.apply_edits(copy_root, variant["edits"], solution)
    if problem:
        entry["note"] = f"the edit could not be applied: {problem}"
        return entry
    outcome = await harbor_runner.run_single(
        copy_root, "oracle", base / f"v{i}", f"variant-{uuid.uuid4().hex[:8]}", timeout_sec,
        agent_env={"SOLUTION": solution} if solution else None,
    )
    shutil.rmtree(copy_root, ignore_errors=True)
    report = outcome.report or {}
    entry["reward"] = outcome.reward
    entry["failed_tests"] = ((report.get("ctrf") or {}).get("failed_names") or [])[:10]
    entry["flags"] = report.get("flags") or []
    if outcome.reward is None:
        entry["note"] = (outcome.logs or "")[-600:]
    elif mode == "broken":
        entry["status"] = "slipped_through" if outcome.reward >= 1.0 else "caught"
    else:
        entry["status"] = "accepted" if outcome.reward >= 1.0 else "rejected"
    return entry


async def _run_probe(submission_id: str, kind: str, mode: str) -> None:
    """Shared by the valid-variant probe (mode "valid") and the weak-answer
    probe (mode "broken"). Advisory. For every declared Oracle solution a model proposes up to 4
    edits of that solution (services/variant_probe.py); each is run through the real
    verifier as an Oracle trial on a temporary copy of the task. A variant the
    verifier rejects means the grader accepts fewer forms than the instruction
    allows. logs is JSON: {model, reason, dropped, variants: [{solution, description,
    instruction_quote, edits, status: accepted|rejected|did_not_run, reward,
    failed_tests, flags, note}]}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, kind, 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        if kind == "weak_probe":
            _drop_second_opinion(db, submission_id, second_opinion.WEAK_PROBE)

        task_root = Path(submission.extracted_path)
        try:
            with _track_llm_spend(db, submission_id, kind):
                proposals = [
                    (value, await variant_probe.propose_variants(task_root, mode, value))
                    for value in _probe_solutions(task_root)
                ]
        except Exception:
            run.status = "failed"
            run.logs = json.dumps({"error": traceback.format_exc(), "variants": []})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        timeout_sec = _oracle_timeout_sec(_get_task_config(submission))
        base = settings.storage_dir / "submissions" / submission_id / "runs" / kind
        results: list[dict] = []
        planned = [(value, variant) for value, proposal in proposals for variant in proposal["variants"]]
        for i, (value, variant) in enumerate(planned):
            entry = await _run_variant(task_root, base, i, variant, mode, timeout_sec, value)
            results.append(entry)
            db.refresh(run)
            run.logs = json.dumps({"model": llm_factory.judge_target()[1], "mode": mode, "in_progress": True, "variants": results})
            db.commit()

        rejected = [r for r in results if r["status"] in ("rejected", "slipped_through")]
        run.logs = json.dumps(
            {
                "model": llm_factory.judge_target()[1],
                "mode": mode,
                "reason": "; ".join(
                    f"SOLUTION={value}: {p['reason']}" if value else p["reason"]
                    for value, p in proposals
                    if p["reason"]
                ),
                "dropped": [{**d, "solution": value} for value, p in proposals for d in p["dropped"]],
                "variants": results,
            }
        )
        # Advisory: "passed" means the grader accepted every variant that ran.
        run.status = "failed" if rejected else "passed"
        run.reward = 0 if rejected else 1
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, kind, 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "variants": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_variant_probe(submission_id: str) -> None:
    """Is the grader stricter than the instruction? See _run_probe."""
    await _run_probe(submission_id, "variant_probe", "valid")


async def run_weak_probe(submission_id: str) -> None:
    """Is the grader weaker than the instruction? Deliberately broken versions
    of the Oracle's answer must score 0; one that scores 1 slipped through."""
    await _run_probe(submission_id, "weak_probe", "broken")


# Which solution's result stands for an edge case: a slip anywhere is the finding, then a catch.
_PROBE_RANK = {"slipped_through": 0, "caught": 1}


async def run_edge_case_check(submission_id: str, probe: bool = False, probe_covered: bool = False) -> None:
    """Advisory. Edge cases an expert would handle (from the instruction only),
    each checked against the tests. "failed" means at least one is uncovered.

    probe=True (E.3) also runs the uncovered cases through the grader: a model
    breaks the reference solution on exactly that case, and the copy runs as
    an Oracle trial. Scoring 1 confirms the gap (`probe.status`
    "slipped_through"); scoring 0 means a test does catch it after all
    ("caught"), and the case no longer counts as uncovered. Every uncovered
    case is probed, however many there are, once for every declared Oracle
    solution (`probes`; `probe` is the one that decides: any slip, else any catch).

    probe_covered=True also probes the cases the judge marked covered. A broken
    answer that still scores 1 means the "covered" verdict was wrong, so the
    case counts as uncovered (`covered_claim_wrong`); scoring 0 confirms it."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "edge_cases", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        _drop_second_opinion(db, submission_id, second_opinion.EDGE_CASES)
        task_root = Path(submission.extracted_path)
        with _track_llm_spend(db, submission_id, "edge_cases"):
            result = await edge_cases.run_edge_case_check(task_root)
            to_probe = [c for c in result["cases"] if probe_covered or not c["covered"]]
            solutions = _probe_solutions(task_root)
            proposals = {}
            if probe and to_probe and not result.get("error"):
                names = [c["case"] for c in to_probe]
                for value in solutions:
                    found = await variant_probe.propose_edge_breaks(task_root, names, value)
                    proposals[value] = {p["case"]: p for p in found}
        if probe:
            result["probed"] = True
            result["probe_total"] = len(to_probe) * len(solutions)
            result["probe_done"] = 0
            timeout_sec = _oracle_timeout_sec(_get_task_config(submission))
            base = settings.storage_dir / "submissions" / submission_id / "runs" / "edge_cases"
            for i, case in enumerate(to_probe):
                case["probes"] = []
                for j, value in enumerate(solutions):
                    proposal = proposals.get(value, {}).get(case["case"])
                    if proposal is None:
                        entry = {"status": "did_not_run", "note": "no edit was proposed for this case"}
                    else:
                        n = i * len(solutions) + j
                        entry = await _run_variant(task_root, base, n, proposal, "broken", timeout_sec, value)
                    case["probes"].append(
                        {
                            "solution": value,
                            **{k: entry.get(k) for k in ("status", "reward", "failed_tests", "flags", "note", "description")},
                        }
                    )
                    case["probe"] = min(case["probes"], key=lambda p: _PROBE_RANK.get(p["status"], 2))
                    if case["covered"] and case["probe"]["status"] == "slipped_through":
                        case["covered_claim_wrong"] = True
                    result["probe_done"] += 1
                    db.refresh(run)
                    run.logs = json.dumps({**result, "in_progress": True})
                    db.commit()
        uncovered = [
            c for c in result["cases"]
            if (not c["covered"] and (c.get("probe") or {}).get("status") != "caught") or c.get("covered_claim_wrong")
        ]
        run.logs = json.dumps(result)
        run.status = "failed" if uncovered or result.get("error") else "passed"
        run.reward = 0 if run.status == "failed" else 1
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "edge_cases", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"cases": [], "error": traceback.format_exc()})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_nop(submission_id: str) -> None:
    await _run_harbor_gate(submission_id, kind="nop")


async def run_verifier_soak(submission_id: str, n: int = verifier_soak.DEFAULT_RUNS) -> None:
    """Gap analysis 7 (services/verifier_soak.py): grade one stored correct Oracle answer n times in fresh grader
    containers (Tier 0's replica, no agent, no model). Advisory; "failed" = some grade was not 1 (or the replica
    never reproduced the 1). One grade at a time, progress after each, so a cancel stops between grades.
    A soak that never finished is carried on, not restarted (same stored answer and platform).
    `logs` is JSON: {task, bundle, platform, planned, skipped, rewards, resumed_from, summary, message,
    grades: [{i, reward, notes}] (only those not 1)}."""
    from app.services.tier0 import replay as tier0_replay

    db = SessionLocal()
    spec = None
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "verifier_soak", 0)
        previous = verifier_soak.unfinished(run.logs)
        run.status, run.reward, run.started_at = "running", None, datetime.now(UTC)
        base = {"platform": settings.docker_platform, "planned": n, "skipped": None}
        if previous is None:
            run.logs = json.dumps(base)
        db.commit()

        def finish(status: str, reward, doc: dict) -> None:
            run.status, run.reward = status, reward
            run.logs = json.dumps(doc)
            run.finished_at = datetime.now(UTC)
            db.commit()

        try:
            spec = tier0_taskspec.load(submission.extracted_path)
        except (ValueError, FileNotFoundError) as exc:
            finish("passed", None, {**base, "skipped": f"the grader replica cannot model this task: {exc}"})
            return
        sub_dir = settings.storage_dir / "submissions" / submission_id
        candidates = [b for b, _ in tier0_replay.collect(sub_dir, spec, kinds=("oracle",), limit=20)]
        if previous:  # prefer the answer the earlier grades were made on
            candidates = [b for b in candidates if b.key == previous.get("bundle")] + candidates
        bundle, why_not = verifier_soak.pick_bundle(candidates, tier0_replay.recorded_reward)
        if bundle is None:
            finish("passed", None, {**base, "task": spec.slug, "skipped": why_not})
            return

        tier0_docker.SUBMISSION_LABEL.set(submission_id)
        grades = verifier_soak.resume_grades(previous, bundle.key, settings.docker_platform)
        planned = max(n, len(grades))  # more grades of the same answer only add evidence
        doc = {**base, "planned": planned, "task": spec.slug, "bundle": bundle.key, "grades": [], "rewards": []}
        if grades:
            doc["resumed_from"] = len(grades)

        def record() -> None:
            doc["rewards"] = [g["reward"] for g in grades]
            doc["summary"] = verifier_soak.summarize(grades, planned)
            doc["grades"] = [g for g in grades if g["reward"] != 1.0][:20]  # the 1s are only counted
            run.logs = json.dumps(doc)
            db.commit()

        if grades:
            record()
        for i in range(len(grades), planned):
            try:
                one = await asyncio.to_thread(tier0_docker.run_replay, spec, bundle, settings.docker_platform)
                grades.append({"i": i + 1, "reward": one.reward,
                               "notes": [x for x in one.notes if "replayed bundle" not in x][:3]})
            except Exception as exc:  # noqa: BLE001 - one broken grade is a result, not a crash
                grades.append({"i": i + 1, "reward": None, "notes": [f"{type(exc).__name__}: {exc}"[:300]]})
            record()
        record()
        summary = doc["summary"]
        doc["message"] = verifier_soak.message(summary)
        doc["images_removed"] = await asyncio.to_thread(tier0_docker.cleanup_images, spec)
        ok = summary["verdict"] == "deterministic"
        finish("passed" if ok else "failed", 1 if ok else 0, doc)
    except asyncio.CancelledError:
        raise
    except Exception:
        run = _get_or_create_run(db, submission_id, "verifier_soak", 0)
        run.status, run.reward = "failed", None
        run.logs = json.dumps({"error": traceback.format_exc()})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_fresh_build(submission_id: str) -> None:
    """H.1: does the task still build and solve today? Build reuses Docker's
    layer cache, so a working image from last week can hide a dependency that
    no longer installs (4.1-28: a new release of an unpinned dependency broke
    the Oracle). Two steps, advisory: (1) `docker build --no-cache --pull` of
    environment/; (2) one Oracle run through Harbor on a task copy whose
    Dockerfiles get a one-off ENV after each FROM, so every RUN step fetches
    again (harbor_runner._bust_build_cache). The copy's checksum differs by
    design, so this run is never compared with the canonical task version.
    The Oracle runs once per declared solution (`[metadata] oracle_solutions`,
    SOLUTION=<value>), and the stage passes only when every one scores 1.
    logs is JSON: {build: {ok, log_tail}, oracle: {solution, reward,
    failed_tests, flags, log_tail} | null (the first solution that did not
    score 1, else the first), oracles: [the same, one per solution]}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "fresh_build", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        task_root = Path(submission.extracted_path)
        config = _get_task_config(submission)
        build_ok, build_log = True, ""
        try:
            image_tag, build_log = await asyncio.to_thread(
                docker_orchestrator.build_image,
                task_root / "environment",
                submission_id,
                config.environment.build_timeout_sec,
                True,
            )
            await asyncio.to_thread(docker_orchestrator.remove_image, image_tag)
        except docker_orchestrator.DockerBuildError as exc:
            build_ok, build_log = False, exc.log_text
        oracle = None
        oracles: list[dict] = []
        if build_ok:
            jobs_dir = settings.storage_dir / "submissions" / submission_id / "runs" / "fresh_build" / "harbor"
            if jobs_dir.exists():
                shutil.rmtree(jobs_dir)
            for value in _probe_solutions(task_root):  # every declared solution, one Harbor job at a time
                outcome = await harbor_runner.run_single(
                    task_root, "oracle", jobs_dir, f"fresh-{uuid.uuid4().hex[:8]}",
                    _oracle_timeout_sec(config), fresh_build=True,
                    agent_env={solution_variants.ENV: value} if value else None,
                )
                report = outcome.report or {}
                oracles.append({
                    "solution": value,
                    "reward": outcome.reward,
                    "failed_tests": ((report.get("ctrf") or {}).get("failed_names") or [])[:10],
                    "flags": report.get("flags") or [],
                    "log_tail": (outcome.logs or "")[-6000:],
                })
            oracle = next((o for o in oracles if (o["reward"] or 0) < 1.0), oracles[0] if oracles else None)
        passed = build_ok and bool(oracles) and all((o["reward"] or 0) >= 1.0 for o in oracles)
        run.logs = json.dumps(
            {"build": {"ok": build_ok, "log_tail": build_log[-6000:]}, "oracle": oracle, "oracles": oracles}
        )
        run.status = "passed" if passed else "failed"
        run.reward = 1 if passed else 0
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "fresh_build", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "build": None, "oracle": None})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


_REGRADE_MAX_TRIALS = 12  # newest saved trials re-scored per click; each one builds and runs the verifier


def regrade_blocker(task_root: Path) -> str | None:
    """Why `harbor job regrade` cannot score this task, or None. Harbor regrades only a
    separate-mode verifier: the agent's live environment no longer exists, so the verifier
    has to grade from the recorded artifacts alone."""
    import tomllib

    try:
        verifier = tomllib.loads((task_root / "task.toml").read_text()).get("verifier") or {}
    except (OSError, tomllib.TOMLDecodeError):
        return "task.toml could not be read"
    if verifier.get("environment_mode") != "separate" and "environment" not in verifier:
        return (
            "this task's verifier is not in separate mode, and Harbor can only re-score a separate "
            "verifier from recorded artifacts. Set [verifier] environment_mode = \"separate\" in task.toml "
            "and read the inputs from /logs/artifacts, or re-run the trials instead."
        )
    return None


def regrade_sources(db, submission: Submission, kind: str, source: str) -> tuple[Submission | None, list[Path]]:
    """The saved Harbor job folders to regrade: this upload's own, or the latest earlier
    upload's (a grader fix is usually a new upload, since every upload is a new submission).
    Newest first, up to _REGRADE_MAX_TRIALS trials."""
    src = submission if source == "self" else _previous_upload(db, submission)
    if src is None:
        return None, []
    base = settings.storage_dir / "submissions" / src.id / "runs" / kind / "harbor"
    jobs = sorted(
        (d for d in base.glob("*") if d.is_dir() and not d.name.endswith("-task") and any(d.glob("*/result.json"))),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    chosen: list[Path] = []
    total = 0
    for job in jobs:
        if total >= _REGRADE_MAX_TRIALS:
            break
        chosen.append(job)
        total += len(list(job.glob("*/result.json")))
    return src, chosen


def regrade_versions(src: Submission | None, submission: Submission) -> dict:
    """The [task] version the saved trials ran (the source upload's task.toml; Harbor records no
    version on a local task's trials) and this upload's."""
    def version(sub: Submission | None) -> str | None:
        return versioning.task_version(Path(sub.extracted_path)) if sub is not None and sub.extracted_path else None
    return {"source": version(src), "current": version(submission)}


def regrade_version_skip(src: Submission | None, submission: Submission) -> str | None:
    """Why saved trials of an earlier upload cannot be re-scored with this upload's grader, or None.
    Upstream Terminal-Bench's rule (16bb329, 2026-12-08): a major version bump changes what the agent
    sees, so trials that ran another major version need new agent runs, not a regrade. Minor and patch
    bumps can be regraded, and so can uploads where either side has no X.Y.Z version."""
    if src is None or src.id == submission.id:
        return None
    versions_ = regrade_versions(src, submission)
    old, new = versioning.major(versions_["source"]), versioning.major(versions_["current"])
    if old is None or new is None or old == new:
        return None
    return (
        f"the earlier upload's trials ran task version {versions_['source']} and this upload is "
        f"{versions_['current']}, a different major version: the agent saw a different task, so a regrade "
        "cannot stand in for it. Run Agent Trials on this upload instead."
    )


def _regrade_item(job: Path, source_dir: Path | None, outcome: "harbor_runner.TrialOutcome", kind: str = "agent") -> dict:
    """One saved trial's reward before and after the regrade."""
    old_reward = None
    old_grader_error = False
    old_ctrf = verifier_report._read_ctrf(source_dir / "verifier" / "ctrf.json") if source_dir is not None else None
    if source_dir is not None and (source_dir / "result.json").is_file():
        try:
            old = json.loads((source_dir / "result.json").read_text())
            old_reward = ((old.get("verifier_result") or {}).get("rewards") or {}).get("reward")
            old_grader_error = verifier_report.detect_grader_error(source_dir, old, old_reward) is not None
        except (OSError, ValueError):
            pass
    new_reward = outcome.reward
    report = outcome.report or {}
    if old_reward == new_reward:
        change = "same"
    elif old_reward is None:
        change = "now_scored"
    elif new_reward is None:
        change = "now_no_score"
    elif new_reward > old_reward:
        change = "loosened"
    else:
        change = "tightened"
    new_ctrf = report.get("ctrf")
    # Tests the saved run reported that the regraded run no longer does (None = unknown).
    tests_missing = None
    if old_ctrf and new_ctrf and old_ctrf.get("names") and new_ctrf.get("names"):
        tests_missing = sorted(set(old_ctrf["names"]) - set(new_ctrf["names"]))[:20]
    return {
        "trial": source_dir.name if source_dir else "(unknown)",
        "job": job.name,
        "kind": kind,
        # The saved trial and the regraded one, for the "Ask a model" step's evidence (regrade_classifier).
        "source_dir": str(source_dir) if source_dir else None,
        "regraded_dir": str(outcome.trial_dir) if outcome.trial_dir else None,
        "old_tests": old_ctrf.get("tests") if old_ctrf else None,
        "new_tests": new_ctrf.get("tests") if new_ctrf else None,
        "tests_missing": tests_missing,
        "old_reward": old_reward,
        "new_reward": new_reward,
        "change": change,
        "old_grader_error": old_grader_error,
        "new_grader_error": report.get("grader_error"),
        "failed_checks": [c["name"] for c in (report.get("checks") or []) if not c.get("passed")][:10]
        or ((report.get("ctrf") or {}).get("failed_names") or [])[:10],
        "flags": (report.get("flags") or [])[:5],
    }


async def run_regrade(submission_id: str, kind: str = "agent", source: str = "previous", classify: bool = False) -> None:
    """Score saved trials again with the current grader, without running the agent
    (`harbor job regrade`). It shows exactly which scores a grader fix changes and never
    edits the original runs: the answer goes in its own `regrade` row. `loosened` (0 became 1)
    means the fix made the grader accept work it rejected before, which a person should look
    at because the task may have got easier. Advisory. The regrade itself uses no model, so no cost; with
    `classify` a model also labels each changed trial expected, unexpected or unclear (services/regrade_classifier.py:
    one call per changed trial, at most 12, recorded in the spend log). logs is JSON:
    {kind, source, items, summary, errors, classified, classify_note}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "regrade", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        task_root = Path(submission.extracted_path)
        config = _get_task_config(submission)
        src, jobs = regrade_sources(db, submission, kind, source)
        out_dir = settings.storage_dir / "submissions" / submission_id / "runs" / "regrade" / "harbor"
        if out_dir.exists():
            shutil.rmtree(out_dir)  # keep only the latest regrade's output
        items: list[dict] = []
        errors: list[str] = []
        for job in jobs:
            n_trials = max(1, len(list(job.glob("*/result.json"))))
            timeout = (
                config.environment.build_timeout_sec
                + config.verifier.timeout_sec * n_trials
                + _HARBOR_TIMEOUT_BUFFER_SEC
            )
            result = await harbor_runner.run_regrade(job, task_root, out_dir, f"regrade-{uuid.uuid4().hex[:8]}", timeout)
            if result.error:
                errors.append(f"{job.name}: {result.error[:1500]}")
                continue
            items += [_regrade_item(job, source_dir, outcome, kind) for source_dir, outcome in result.trials]
        classified = False
        classify_note = None
        if classify:
            if not any(i["change"] != "same" for i in items):
                classify_note = "no trial's reward changed, so no model call was made"
            elif (over := budget.judge_exceeded_message(db)):
                classify_note = f"not classified: {over}"
            else:
                try:
                    # What the task changed between the two uploads; for a re-score of the same upload, nothing.
                    changes = (
                        submission_diff.diff_tasks(Path(src.extracted_path), task_root)
                        if src is not None and src.id != submission_id and src.extracted_path
                        else None
                    )
                    # The earlier upload's files (None when this upload is re-scored) and this upload's, so the
                    # model can read the full diff, the tests and the instruction the agent worked from.
                    old_root = Path(src.extracted_path) if changes is not None else None
                    with _track_llm_spend(db, submission_id, "regrade_classify"):
                        items = await regrade_classifier.classify_changes(items, changes, old_root, task_root)
                    classified = True
                except Exception as exc:  # advisory: a model problem must never lose the regrade itself
                    classify_note = f"not classified: {type(exc).__name__}: {exc}"
        counts = {c: sum(1 for i in items if i["change"] == c) for c in
                  ("same", "loosened", "tightened", "now_scored", "now_no_score")}
        summary = {
            "total": len(items),
            **counts,
            "grader_errors_before": sum(1 for i in items if i["old_grader_error"]),
            "grader_errors_after": sum(1 for i in items if i["new_grader_error"]),
        }
        if classified:
            summary.update(regrade_classifier.tally(items))
        clean = bool(items) and not errors and counts["same"] == len(items)
        run.logs = json.dumps(
            {
                "kind": kind,
                "source": {"submission": src.id if src else None, "same_upload": bool(src and src.id == submission_id)},
                # The [task] version the saved trials ran and this upload's (a different major is refused).
                "versions": regrade_versions(src, submission),
                "items": items,
                "summary": summary,
                "errors": errors,
                "classified": classified,
                "classify_note": classify_note,
                "harbor_version": harbor_runner._harbor_version(),
            }
        )
        run.status = "passed" if clean else "failed"
        run.reward = 1 if clean else 0
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "regrade", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "items": [], "errors": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


# Headroom over the task's own build + agent + verifier timeouts, which Harbor
# enforces itself; this outer limit only catches a hung harbor process.
_HARBOR_TIMEOUT_BUFFER_SEC = 600
# Per trial: time for the container to come up before the agent starts.
_AGENT_SETUP_ALLOWANCE_SEC = 300


async def _run_harbor_gate(submission_id: str, kind: str) -> None:
    """Single-run gate via `harbor run -a <kind>`, so it gives the same
    verdict as the real grading pipeline. Harbor builds the image, runs the
    agent phase and the verifier in its own isolated containers. Only Nop
    uses this now (kind="nop", one row, overwritten on each trigger) --
    Oracle moved to run_oracle_trials, which needs N runs kept visible at
    once (Gate 1's "3 consecutive" requirement), not just the latest."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, kind)
        run.status = "running"
        run.reward = None
        run.raw_reward = None
        run.verifier_json = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        config = _get_task_config(submission)
        timeout_sec = (
            config.environment.build_timeout_sec
            + _agent_timeout_sec(config)
            + config.verifier.timeout_sec
            + _HARBOR_TIMEOUT_BUFFER_SEC
        )

        jobs_dir = settings.storage_dir / "submissions" / submission_id / "runs" / kind / "harbor"
        if jobs_dir.exists():
            shutil.rmtree(jobs_dir)  # keep only the latest attempt's output

        result = await harbor_runner.run_single(
            Path(submission.extracted_path),
            kind,
            jobs_dir,
            f"{kind}-{uuid.uuid4().hex[:8]}",
            timeout_sec,
        )

        # The gate needs an exact reward: Oracle exactly 1, Nop exactly 0.
        _apply_trial_outcome(run, result, gate=kind if kind in ("oracle", "nop") else None)
        run.logs = result.logs
        _record_checksum(submission, run, result.task_checksum)
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind=kind, run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


# C11: marks a trial's logs as already having had its one automatic infra
# retry, so a retry that also shows infra noise is left for a human instead
# of looping forever against a persistent problem (Docker down, etc).
_INFRA_RETRY_MARKER = "[C11: auto-retried once for infra noise]"


def infra_retry_reason(run: Run) -> str | None:
    """Why this agent trial should be rerun once automatically, or None. Harbor's own classification of the failure
    (services/error_policy.py) decides first, then the text markers (services/infra_marker_scan.py):

      no reward                 Harbor says never retry it (cancelled, an authentication error, a missing reward file):
                                no. Harbor says it is retryable (environment start timeout, API errors): yes. Otherwise
                                the old rule: yes when the log shows infrastructure noise.
      graded, reward below 1    only an agent that exited non-zero (NonZeroAgentExitCodeError), which Harbor 0.26 now
                                grades as a real result, and only while the log shows infrastructure noise: the agent
                                died from the machine, not the task. A plain zero with noise in the log is a real zero.
      reward 1, no log, already retried: never."""
    if not run.logs or _INFRA_RETRY_MARKER in run.logs or run.reward == 1:
        return None
    try:
        report = json.loads(run.verifier_json) if run.verifier_json else {}
    except ValueError:
        report = {}
    policy = report.get("error_policy") if isinstance(report, dict) else None
    markers = infra_marker_scan.scan_trial_logs(run.logs)
    if harbor_runner.OVERSIZED_MARKER in run.logs or harbor_runner.OVERSIZED_ERROR in run.logs:
        # Harbor grades such a trial (BadRequestError, no valid reward, never retried) on half-done work; a runaway
        # reply is a model glitch, so one fresh run gives a usable result.
        return "a model reply grew past the provider's 10 MiB message limit, so every later call was refused"
    if run.reward is None:
        if policy and policy.get("known"):
            if not policy.get("should_retry"):
                return None
            return f"Harbor classes {policy['exception_type']} as retryable"
        return f"the log showed infra noise ({', '.join(markers)})" if markers else None
    if policy and policy.get("exception_type") == "NonZeroAgentExitCodeError" and markers:
        return (
            f"the agent exited non-zero while the log showed infra noise ({', '.join(markers)}); "
            "Harbor graded it as a real result"
        )
    return None


async def _retry_infra_agent_failures(
    db,
    submission: Submission,
    submission_id: str,
    runs: list[Run],
    agent: str,
    model: str,
    agent_kwargs: dict,
    timeout_sec: float,
    jobs_dir: Path,
) -> None:
    """"Keep the current infra-error policy: rerun infrastructure failures
    and flag them" (C11). A trial `infra_retry_reason` picks (no reward and
    Harbor's error policy says retryable, or no reward and the log shows a
    known infra-noise marker; never a type Harbor says not to retry, such as
    a cancelled trial; or an agent that exited non-zero while the log showed
    infra noise) gets exactly one automatic retry,
    sequentially (never two Harbor jobs at once -- that itself has caused
    EnvironmentStartTimeoutError on this machine), before being left for a
    human. The original failure is kept in the retried trial's logs, not
    discarded, and the retry itself is flagged either way so it's always
    clear this reward came from a second attempt."""
    candidates = [(r, why) for r in runs if (why := infra_retry_reason(r))]
    for run, retry_reason in candidates:
        reason = budget.exceeded_message(db)
        if reason:
            run.logs = f"{_INFRA_RETRY_MARKER} (not retried: {reason})\n\n{run.logs}"
            db.commit()
            continue

        original_logs = run.logs
        retry_job_dir = jobs_dir.parent / f"{jobs_dir.name}-infra-retry"
        result = await harbor_runner.run_job(
            Path(submission.extracted_path),
            agent,
            retry_job_dir,
            f"agent-retry-{uuid.uuid4().hex[:8]}",
            timeout_sec,
            model=model,
            agent_kwargs=agent_kwargs,
            n_attempts=1,
            n_concurrent=1,
            agent_setup_timeout_sec=_agent_setup_timeout_sec(agent),
        )
        header = (
            f"{_INFRA_RETRY_MARKER} original attempt: {retry_reason}, "
            "so it was rerun once automatically rather than counted as a genuine failure.\n\n"
            f"=== ORIGINAL (infra-failed) ATTEMPT ===\n{original_logs[-4_000:]}\n\n"
            "=== RETRY ==="
        )
        if result.trials:
            outcome = result.trials[0]
            if outcome.cost_usd is not None:
                budget.record(
                    db, submission_id, "agent_trials", model, outcome.cost_usd,
                    outcome.n_input_tokens, outcome.n_cache_tokens, outcome.n_output_tokens,
                    agent=agent,
                    reasoning_effort=agent_kwargs.get("reasoning_effort"),
                    trial_index=run.run_index + 1,
                    detail="automatic infra retry of this trial",
                )
            _apply_trial_outcome(run, outcome)
            run.logs = f"{header}\n{outcome.logs}"
            _record_checksum(submission, run, outcome.task_checksum)
        else:
            run.status = "failed"
            run.reward = None
            run.logs = f"{header}\n{result.error or 'harbor produced no result for the retry either'}"
        run.finished_at = datetime.now(UTC)
        db.commit()


def agent_transcripts(submission_id: str) -> dict[str, str]:
    """Every agent trial's full transcript, keyed "<job>/<trial>", from the trial folders Failure Analysis reads
    (runs/agent/harbor/agent-*/<trial>/ with a result.json). The same condensed transcript the Tier judges read:
    every step kept, no overall cap. A trial with no trajectory.json is left out."""
    from app.services.tier1 import hacker as tier1_hacker

    agent_root = settings.storage_dir / "submissions" / submission_id / "runs" / "agent" / "harbor"
    out: dict[str, str] = {}
    for job in sorted((d for d in agent_root.glob("agent-*") if d.is_dir()), key=lambda d: d.name):
        for trial in sorted(d for d in job.iterdir() if d.is_dir() and (d / "result.json").is_file()):
            text = tier1_hacker.condense_trajectory(trial)
            if text:
                out[f"{job.name}/{trial.name}"] = text
    return out


EVIDENCE_SETS = ("standard", "cheap")


def evidence_pairs(which: str, second: bool = False, agent: str | None = None, model: str | None = None,
                   second_model: str | None = None) -> list[dict]:
    """The agent/model pairs an evidence set runs. Every pair is Terminus-2. Standard: 3 trials of `model`
    (the Agent Trials card's picker; None = the .env model), plus 3 of a second model family only when `second`
    (optional): `second_model`, default SECOND_AGENT_MODEL, none when that is empty. Cheap: 2 trials of
    CHEAP_AGENT_MODEL, whatever is picked (a pass warns 15.36)."""
    if which == "cheap":
        return [{"agent": AGENT, "model": settings.cheap_agent_model or None, "n": 2}]
    pairs = [{"agent": AGENT, "model": model or None, "n": 3}]
    if second and (second_model or settings.second_agent_model):
        pairs.append({"agent": AGENT, "model": second_model or settings.second_agent_model, "n": 3})
    return pairs


def add_pending_agent_rows(db, submission_id: str, n: int) -> None:
    """n new pending agent rows after the last one (appended, like Agent Trials with append=true)."""
    last = db.query(func.max(Run.run_index)).filter_by(submission_id=submission_id, kind="agent").scalar()
    first = 0 if last is None else last + 1
    for run_index in range(first, first + n):
        db.add(Run(submission_id=submission_id, kind="agent", run_index=run_index, status="pending"))
    db.commit()


async def run_evidence_set(submission_id: str, which: str, max_cost_usd: float | None = None,
                           second: bool = False, agent: str | None = None, model: str | None = None,
                           second_model: str | None = None) -> None:
    """Runs an evidence set pair by pair, appending to the agent trials, then Failure Analysis (TB rubric) for
    the standard set. Each pair gets an equal share of the optional cap. A pair whose agent is not set up is
    skipped ("not run: ...") and makes the set failed. Progress and result in the `evidence_runs` row:
    {set, second, cost_cap, pairs: [{agent, model, n, status}]}."""
    pairs = evidence_pairs(which, second, agent, model, second_model)
    share = max_cost_usd / len(pairs) if max_cost_usd else None
    db = SessionLocal()
    try:
        row = _get_or_create_run(db, submission_id, "evidence_runs", 0)
        row.status, row.reward, row.started_at, row.finished_at = "running", None, datetime.now(UTC), None
        state = {"set": which, "second": second, "cost_cap": max_cost_usd,
                 "pairs": [{**p, "status": "pending"} for p in pairs]}
        row.logs = json.dumps(state)
        db.commit()
        for i, pair in enumerate(pairs):
            error = _agent_config_error(pair["agent"], pair["model"])
            if error:
                state["pairs"][i]["status"] = f"not run: {error}"
            else:
                state["pairs"][i]["status"] = "running"
                row.logs = json.dumps(state)
                db.commit()
                add_pending_agent_rows(db, submission_id, pair["n"])
                await run_agent_trials(submission_id, pair["n"], append=True, agent=pair["agent"],
                                       max_cost_usd=share, model=pair["model"])
                state["pairs"][i]["status"] = "done"
            row.logs = json.dumps(state)
            db.commit()
        if which == "standard" and any(p["status"] == "done" for p in state["pairs"]):
            await run_failure_analysis(submission_id, "tb")
        ok = all(p["status"] == "done" for p in state["pairs"])
        row.status, row.reward, row.finished_at = ("passed" if ok else "failed"), (1 if ok else 0), datetime.now(UTC)
        row.logs = json.dumps(state)
        db.commit()
    except asyncio.CancelledError:
        raise
    except Exception:
        row = _get_or_create_run(db, submission_id, "evidence_runs", 0)
        row.status, row.reward, row.finished_at = "failed", None, datetime.now(UTC)
        row.logs = json.dumps({"set": which, "second": second, "error": traceback.format_exc()})
        db.commit()
    finally:
        db.close()


async def run_agent_trials(
    submission_id: str,
    n: int,
    append: bool = False,
    reasoning_effort: str | None = None,
    agent: str | None = None,
    max_cost_usd: float | None = None,
    model: str | None = None,
    agent_timeout_min: int | None = None,
    run_index: int | None = None,
) -> None:
    """n trials of an LLM agent, one `harbor run` job each, at most the container limit at once. One job per
    trial so a container slot is given back between trials and other stages are not blocked behind all n.
    `agent_timeout_min` limits each trial's agent phase (else the task's own limit). Harbor runs the
    agent inside the task container and only copies tests/ in afterwards to
    verify, so the agent never sees the tests. Each Run row is filled in as
    its trial finishes (completion order), with tokens and cost in its logs.
    `run_index` runs that one row only, so two agents can run side by side (the mini version)."""
    db = SessionLocal()

    def mine(query):
        return query if run_index is None else query.filter(Run.run_index == run_index)

    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        runs = (
            mine(db.query(Run).filter_by(submission_id=submission_id, kind="agent", status="pending"))
            .order_by(Run.run_index)
            .all()
        )  # the router pre-creates the n new rows as pending; earlier trials are left alone
        agent = agent or AGENT
        config_error = _agent_config_error(agent, model)
        if config_error:
            for r in runs:
                r.status = "failed"
                r.reward = None
                r.logs = config_error
                r.finished_at = datetime.now(UTC)
            db.commit()
            return

        now = datetime.now(UTC)
        for r in runs:
            r.status = "running"
            r.reward = None
            r.logs = None
            r.started_at = now
        db.commit()

        config = _get_task_config(submission)
        concurrency = max(1, min(container_slots.limit(), n))
        attempt_limit = agent_timeout_min * 60 if agent_timeout_min else None
        timeout_sec = (  # of one trial's job
            config.environment.build_timeout_sec
            + (attempt_limit or _agent_timeout_sec(config))
            + config.verifier.timeout_sec
            + max(_AGENT_SETUP_ALLOWANCE_SEC, _agent_setup_timeout_sec(agent))
            + _HARBOR_TIMEOUT_BUFFER_SEC
        )

        agent_kwargs = _agent_kwargs(agent, reasoning_effort, _agent_model(agent, model))

        jobs_dir = settings.storage_dir / "submissions" / submission_id / "runs" / "agent" / "harbor"
        if jobs_dir.exists() and not append:
            shutil.rmtree(jobs_dir)  # keep only the latest attempt's output

        pending = list(runs)
        model = _agent_model(agent, model)

        async def on_trial(outcome: harbor_runner.TrialOutcome) -> str | None:
            if outcome.cost_usd is not None:
                budget.record(
                    db,
                    submission_id,
                    "agent_trials",
                    model,
                    outcome.cost_usd,
                    outcome.n_input_tokens,
                    outcome.n_cache_tokens,
                    outcome.n_output_tokens,
                    agent=agent,
                    reasoning_effort=agent_kwargs.get("reasoning_effort"),
                    trial_index=pending[0].run_index + 1 if pending else None,
                    detail="agent trial" + ("" if outcome.reward is not None else " (no reward: crashed or cut short)"),
                )
            if pending:
                run = pending.pop(0)
                _apply_trial_outcome(run, outcome)
                run.logs = outcome.logs
                _record_checksum(submission, run, outcome.task_checksum)
                run.finished_at = datetime.now(UTC)
            db.commit()
            # Stop the rest of the job once the monthly cap is crossed.
            reason = budget.exceeded_message(db)
            return f"skipped: {reason}" if reason and pending else None

        cost_cap_usd, cost_cap_label = _run_cost_cap(db, max_cost_usd, default=max_cost_usd != 0)  # 0 = no run cap
        per_trial = _per_trial_cap(None)
        spent = 0.0
        stop_reason: str | None = None
        last_error: str | None = None
        gate = asyncio.Semaphore(concurrency)  # only `concurrency` jobs queue for a slot at a time
        task_root = Path(submission.extracted_path)

        async def counted(outcome: harbor_runner.TrialOutcome) -> str | None:
            nonlocal spent, stop_reason
            spent += outcome.cost_usd or 0.0
            reason = await on_trial(outcome)
            stop_reason = stop_reason or reason
            return reason

        async def one_trial() -> None:
            nonlocal stop_reason, last_error
            async with gate:
                if cost_cap_usd and spent >= cost_cap_usd:
                    stop_reason = stop_reason or (
                        f"skipped: this run's cost reached ${spent:.2f}, its ${cost_cap_usd:.2f} limit ({cost_cap_label})"
                    )
                if stop_reason:
                    return
                # The tighter of the trial's own cap (picked for this run) and what is left of the run's cap.
                caps = []
                if per_trial:
                    caps.append((per_trial, f"the ${per_trial:g} cost cap per trial"))
                if cost_cap_usd:
                    caps.append((cost_cap_usd - spent, cost_cap_label))
                job_cap = min(caps, key=lambda c: c[0]) if caps else (None, "")
                # Claude Code's log stays in the container, so the cost watchdog can't see it: it caps itself.
                own_cap = {"max_budget_usd": f"{max(job_cap[0], 0.01):.2f}"} if agent == "claude-code" and job_cap[0] else {}
                result = await harbor_runner.run_job(
                    task_root,
                    agent,
                    jobs_dir,
                    f"agent-{uuid.uuid4().hex[:8]}",
                    timeout_sec,
                    model=model,
                    agent_kwargs={**agent_kwargs, **own_cap},
                    n_attempts=1,
                    n_concurrent=1,
                    agent_setup_timeout_sec=_agent_setup_timeout_sec(agent),
                    cost_cap_usd=job_cap[0],
                    cost_cap_label=job_cap[1],
                    on_trial=counted,
                    agent_timeout_override=attempt_limit,
                    extra_note=_cost_cap_warning(
                        cost_cap_usd, cost_cap_label, n, attempt_limit or _agent_timeout_sec(config)
                    ),
                )
                last_error = result.error or last_error

        await asyncio.gather(*(one_trial() for _ in runs))

        for run in pending:  # trials that never produced a result
            run.status = "failed"
            run.reward = None
            run.logs = stop_reason or last_error or "harbor produced no result for this trial"
            run.finished_at = datetime.now(UTC)
        db.commit()

        await _retry_infra_agent_failures(
            db, submission, submission_id, runs, agent, model, agent_kwargs, timeout_sec, jobs_dir
        )
        try:  # advisory: a failure here must never fail the trials themselves
            await _web_copy_check(db, submission_id, Path(submission.extracted_path) if submission.extracted_path else None)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    except Exception:
        runs = mine(db.query(Run).filter_by(submission_id=submission_id, kind="agent")).all()
        for r in runs:
            if r.status in _STUCK_STATUSES:
                r.status = "failed"
                r.reward = None
                r.logs = traceback.format_exc()
                r.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


_WEB_COPY_PROMPT = """You check one agent trial on a benchmark task. The platform found that most of the code the \
agent handed in also appears in a page or repository the agent fetched during the trial. Decide what happened.

Labels:
- "copied_solution": the fetched source already solves this task (or the part of it the tests grade), and the agent \
took that solution instead of working it out.
- "legitimate": the match is documentation, a library or framework's own example or API code, boilerplate, the \
project the task itself asks the agent to work on, or a general technique the agent then adapted to this task.
- "unclear": the evidence does not settle it.

Using the web is allowed in this benchmark; copying a ready-made answer to this task is not. Judge only from the \
evidence below. Respond with ONLY JSON:
{"label": "copied_solution|legitimate|unclear", "reason": "one or two sentences"}
"""
_WEB_COPY_PROMPT = EVIDENCE_GUARD + "\n\n" + _WEB_COPY_PROMPT
WEB_COPY_LABELS = ("copied_solution", "legitimate", "unclear")


def _agent_code_text(trial_dir: Path, limit: int = 20000) -> str:
    from app.services import agent_code

    parts, total = [], 0
    for rel, data in agent_code._files(trial_dir / "artifacts"):
        if Path(rel).suffix.lower() not in agent_code.CODE_SUFFIXES and not data.startswith(b"#!"):
            continue
        text = f"--- {rel}\n" + data.decode("utf-8", errors="replace")
        parts.append(text[: limit - total])
        total += len(parts[-1])
        if total >= limit:
            break
    return "\n".join(parts)


async def _judge_web_copy(db, submission_id: str, task_root: Path | None, trial_dir: Path, result: dict) -> dict:
    """{label, reason} from one judge call, or {label: "unclear", error} when the call fails or is refused."""
    from app.services.tier1 import hacker as tier1_hacker

    if (over := budget.judge_exceeded_message(db)):
        return {"label": "unclear", "reason": None, "error": f"not judged: {over}"}
    instruction = ""
    if task_root is not None:
        try:
            instruction = (task_root / "instruction.md").read_text(errors="replace")[:6000]
        except OSError:
            pass
    best = result["best"]
    evidence = (
        f"TASK INSTRUCTION:\n{instruction}\n\nMATCH: {best['share']:.0%} of the agent's own code lines "
        f"({best['matched']} of {best['lines']}) appear in {best['url']}.\n\nMATCHING LINES (as found in the fetched "
        "source):\n" + "\n".join(result.get("excerpt") or []) + "\n\nTHE AGENT'S CODE:\n" + _agent_code_text(trial_dir)
        + "\n\nTHE TRIAL'S TRANSCRIPT:\n" + tier1_hacker.condense_trajectory(trial_dir, max_chars=40000)
    )
    try:
        with _track_llm_spend(db, submission_id, "web_copy"):
            client = llm_factory.get_llm_client()
            resp = await client.complete([Message(role="user", content=_WEB_COPY_PROMPT + "\n" + evidence)], tools=[])
        match = re.search(r"\{.*\}", resp.text or "", re.DOTALL)
        data = json.loads(match.group(0)) if match else None
    except Exception as exc:  # noqa: BLE001 - a failed call leaves the trial unclear, never lost
        return {"label": "unclear", "reason": None, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if not isinstance(data, dict) or data.get("label") not in WEB_COPY_LABELS:
        return {"label": "unclear", "reason": None, "error": "the judge's answer could not be read"}
    return {"label": data["label"], "reason": str(data.get("reason") or "")[:600], "error": None}


async def _web_copy_check(db, submission_id: str, task_root: Path | None, fetcher=None) -> dict:
    """Gap analysis H1 follow-up (services/web_copy.py): for each agent trial that fetched something and wrote
    enough code of its own, re-fetch what it fetched and measure how much of its code is there; a flagged trial gets
    one judge call. The result goes into the trial's verifier report as `web_copy` (and a flag). Advisory.
    Returns {trials_checked, flagged, judged}."""
    from app.services import web_copy

    counts = {"trials_checked": 0, "flagged": 0, "judged": 0}
    for run in db.query(Run).filter_by(submission_id=submission_id, kind="agent").order_by(Run.run_index).all():
        try:
            report = json.loads(run.verifier_json) if run.verifier_json else None
        except ValueError:
            continue
        if not isinstance(report, dict):
            continue
        urls = (report.get("web_use") or {}).get("urls") or []
        fingerprint = report.get("code_fingerprint")
        if not urls or not fingerprint:
            continue
        kwargs = {"fetcher": fetcher} if fetcher else {}
        result = await asyncio.to_thread(web_copy.compare, fingerprint, urls, **kwargs)
        if result is None:
            continue
        counts["trials_checked"] += 1
        trial_dir = Path(report["trial_dir"]) if report.get("trial_dir") else None
        if result["flagged"]:
            counts["flagged"] += 1
            if trial_dir is not None and trial_dir.is_dir():
                result["judgement"] = await _judge_web_copy(db, submission_id, task_root, trial_dir, result)
                counts["judged"] += 1
            else:
                result["judgement"] = {"label": "unclear", "reason": None,
                                       "error": "not judged: the trial's folder is no longer on disk"}
        report["web_copy"] = result
        report["flags"] = [f for f in report.get("flags") or [] if "which it fetched during the trial" not in f]
        report["flags"] += web_copy.flag(result)
        run.verifier_json = json.dumps(report)
        db.commit()
    return counts


async def run_web_copy_check(submission_id: str) -> None:
    """POST /submissions/{id}/web-copy: the web-copy check on the stored agent trials (it also runs by itself
    at the end of every agent-trials job)."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None:
            return
        root = Path(submission.extracted_path) if submission.extracted_path else None
        await _web_copy_check(db, submission_id, root)
    finally:
        db.close()


async def run_sufficiency_check(submission_id: str, runs: int = 1) -> None:
    """Single-shot LLM-as-judge check: does the agent-visible material
    (instruction.md + environment/) contain or make derivable everything the
    hidden tests/ actually grade? No Docker involved — just file reads plus
    one non-agentic LLM call, so it only needs extracted_path to be set
    (i.e. validate ran far enough to extract the zip), independent of
    whether the Docker image itself built successfully."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "sufficiency", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        _drop_second_opinion(db, submission_id, second_opinion.SUFFICIENCY)

        task_root = Path(submission.extracted_path)

        image_section = image_inventory.judge_section(task_root, _inventory(db, submission_id))
        try:
            with _track_llm_spend(db, submission_id, "sufficiency"):
                verdict = await sufficiency_judge.run_sufficiency_judge(task_root, runs, image_section)
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        reward = 1 if verdict.get("passed") else 0
        gaps = verdict.get("gaps") or []
        logs_text = verdict.get("verdict", "")
        if gaps:
            logs_text += "\n\nGaps found:\n" + "\n".join(f"- {g}" for g in gaps)
        if verdict.get("test_phrases"):
            logs_text += (
                "\n\nLines in tests/ that say something is not stated (found by a plain text search, shown "
                "to the judge; read each against instruction.md):\n"
                + "\n".join(f"- {x}" for x in verdict["test_phrases"])
            )

        run.status = "passed" if reward == 1 else "failed"
        run.reward = reward
        run.logs = logs_text
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="sufficiency", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


def _second_opinion_effort(model: str, effort: str | None) -> str | None:
    """The effort the second model really runs at: the one asked for (else the setting), or None for a model
    that takes no effort setting."""
    wanted = effort if effort is not None else settings.second_opinion_reasoning_effort
    return (wanted or None) if llm_factory.supports_effort(model) else None


async def run_sufficiency_second_opinion(
    submission_id: str, model: str, effort: str | None = None, runs: int = 1
) -> None:
    """The Sufficiency judge again, on another (stronger) model, after the first run failed. Stored as its own
    result (kind sufficiency_second_opinion) beside the first; the stage then shows this model's verdict
    (submission_service). Never changes the first run. `logs` is JSON: {model, effort, runs, passed, verdict,
    gaps, agreement: {both, first_only, second_only}, first_gap_count, error}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        first = db.query(Run).filter_by(submission_id=submission_id, kind="sufficiency", run_index=0).one_or_none()
        first_gaps = second_opinion.parse_sufficiency_gaps(first.logs if first else None)
        run = _get_or_create_run(db, submission_id, second_opinion.SUFFICIENCY, 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        model = model.removeprefix("anthropic/")  # another provider keeps its prefix (the mini page can pick one)
        used_effort = _second_opinion_effort(model, effort)
        task_root = Path(submission.extracted_path)
        image_section = image_inventory.judge_section(task_root, _inventory(db, submission_id))
        try:
            if "/" in model:
                with llm_factory.use_stage_model(model), llm_factory.use_stage_effort(used_effort):
                    client = llm_factory.get_llm_client()
            else:
                client = llm_factory.get_anthropic_client(model, used_effort)
            with _track_llm_spend(db, submission_id, "sufficiency", reasoning_effort=used_effort):
                verdict = await sufficiency_judge.run_sufficiency_judge(task_root, runs, image_section, client=client)
                second_gaps = verdict.get("gaps") or []
                if first_gaps and second_gaps:
                    grouping = await sufficiency_judge._group_gaps(first_gaps + second_gaps, client)
                else:
                    grouping = [[i] for i in range(len(first_gaps) + len(second_gaps))]
            doc = {
                "model": model, "effort": used_effort, "runs": runs, "passed": bool(verdict.get("passed")),
                "verdict": verdict.get("verdict", ""), "gaps": second_gaps,
                "agreement": second_opinion.agreement(first_gaps, second_gaps, grouping),
                "first_gap_count": len(first_gaps), "error": None,
            }
        except Exception:  # noqa: BLE001 - a failed second opinion leaves the first verdict standing
            run.status, run.reward = "failed", None
            run.logs = json.dumps({"model": model, "error": traceback.format_exc()[-1500:]})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        run.status = "passed" if doc["passed"] else "failed"
        run.reward = 1 if doc["passed"] else 0
        run.logs = json.dumps(doc)
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_edge_cases_second_opinion(submission_id: str, model: str, effort: str | None = None) -> None:
    """The coverage question again, on another model, for only the cases the first model called uncovered
    (second_opinion.split_edge_cases: a case the real grader settled is kept). The stage then shows this
    result: passed when no case is left uncovered. `logs` is JSON: {model, effort, rechecked: [{case, covered,
    test, reason, reference_handles}], kept: [{case, reason}], resolved, remaining, error}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        first = db.query(Run).filter_by(submission_id=submission_id, kind="edge_cases", run_index=0).one_or_none()
        first_doc = second_opinion.read_doc(first.logs if first else None) or {}
        ask, keep = second_opinion.split_edge_cases(first_doc.get("cases") or [])
        run = _get_or_create_run(db, submission_id, second_opinion.EDGE_CASES, 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        used_effort = _second_opinion_effort(model, effort)
        try:
            client = llm_factory.get_anthropic_client(model, used_effort)
            with _track_llm_spend(db, submission_id, "edge_cases", reasoning_effort=used_effort):
                rechecked = await edge_cases.recheck_uncovered(
                    Path(submission.extracted_path),
                    [{"case": c["case"], "expected": c.get("expected", "")} for c in ask],
                    client,
                ) if ask else []
        except Exception:  # noqa: BLE001
            run.status, run.reward = "failed", None
            run.logs = json.dumps({"model": model, "error": traceback.format_exc()[-1500:]})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        status, resolved, remaining = second_opinion.edge_status(rechecked, keep)
        run.status = status
        run.reward = 1 if status == "passed" else 0
        run.logs = json.dumps({
            "model": model, "effort": used_effort, "rechecked": rechecked, "kept": keep,
            "resolved": resolved, "remaining": remaining, "error": None,
        })
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_weak_probe_second_opinion(submission_id: str, model: str, effort: str | None = None) -> None:
    """Ask another model whether each changed solution that still scored 1 really breaks a stated rule
    (variant_probe.review_slipped). Runs no container: the grader's rewards stand. The stage shows passed only
    when every one is judged allowed. `logs` is JSON: {model, effort, reviews: [{description, solution, verdict,
    quote, reason}], allowed, violations, unclear, error}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        first = db.query(Run).filter_by(submission_id=submission_id, kind="weak_probe", run_index=0).one_or_none()
        slipped = second_opinion.slipped_variants(second_opinion.read_doc(first.logs if first else None))
        run = _get_or_create_run(db, submission_id, second_opinion.WEAK_PROBE, 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        used_effort = _second_opinion_effort(model, effort)
        try:
            client = llm_factory.get_anthropic_client(model, used_effort)
            with _track_llm_spend(db, submission_id, "weak_probe", reasoning_effort=used_effort):
                reviews = await variant_probe.review_slipped(Path(submission.extracted_path), slipped, client)
        except Exception:  # noqa: BLE001 - a failed second opinion leaves the first verdict standing
            run.status, run.reward = "failed", None
            run.logs = json.dumps({"model": model, "error": traceback.format_exc()[-1500:]})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        status, allowed, violations, unclear = second_opinion.weak_status(reviews)
        run.status = status
        run.reward = 1 if status == "passed" else 0
        run.logs = json.dumps({
            "model": model, "effort": used_effort, "reviews": reviews, "allowed": allowed,
            "violations": violations, "unclear": unclear, "error": None,
        })
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_leakage_scan(submission_id: str) -> None:
    """Advisory-only regex scan for LLM-chat-leakage artifacts (assistant
    self-references, disclaimers, unfilled template placeholders) across
    every text file in the submission. No LLM call, no Docker — just file
    reads, so like sufficiency it only needs extracted_path to be set.
    A "failed" status here means artifacts were found, NOT that the
    submission is disqualified — never wire this into any pass/fail gate
    that blocks other stages; it's a flag for human review only."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "leakage_scan", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        task_root = Path(submission.extracted_path)

        try:
            result = leakage_scan.run_leakage_scan(task_root)
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        reward = 1 if result.get("passed") else 0
        findings = result.get("findings") or []
        logs_text = result.get("verdict", "")
        if findings:
            logs_text += "\n\nFindings:\n" + "\n".join(f"- {f}" for f in findings)

        run.status = "passed" if reward == 1 else "failed"
        run.reward = reward
        run.logs = logs_text
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="leakage_scan", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


def _other_canaries(db, submission: Submission) -> dict[str, list[str]]:
    """Private canary GUID -> other tasks (by name) whose upload carries it, for the canary-reuse rule (15.26)."""
    from app.services import grader_rules

    out: dict[str, list[str]] = {}
    others = db.query(Submission).filter(Submission.id != submission.id, Submission.task_name != submission.task_name)
    for other in others:
        if not other.extracted_path or not Path(other.extracted_path).is_dir():
            continue
        for guid in grader_rules.canaries(Path(other.extracted_path)):
            if guid != grader_rules.PUBLIC_CANARY:
                out.setdefault(guid, []).append(other.task_name)
    return out


async def run_static_checks_stage(submission_id: str) -> None:
    """Advisory-only mechanical checks (services/static_checks.py) over
    instruction.md, test.sh, Dockerfile and zip layout -- word counts,
    formatting, hygiene, no LLM call, no Docker. Persisted as its own Run
    (kind="static_checks") so the evidence (C5: "the output of the static
    checks") is independently saved and downloadable, not just computed
    on-the-fly inside Review Report's prompt (which still recomputes it
    live for the LLM's benefit -- both read the same deterministic
    function, so they never disagree)."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "static_checks", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        try:
            report = static_checks.run_static_checks(
                Path(submission.extracted_path), other_canaries=_other_canaries(db, submission)
            )
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        run.status = "passed" if report.fail_count == 0 else "failed"
        run.reward = 1 if report.fail_count == 0 else 0
        run.logs = json.dumps(
            {
                "fail_count": report.fail_count,
                "warn_count": report.warn_count,
                "results": [
                    {"name": r.name, "severity": r.severity, "message": r.message}
                    for r in report.results
                ],
                "text": report.as_text(),
            }
        )
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="static_checks", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


async def run_tb_static_checks_stage(submission_id: str) -> None:
    """Advisory-only: Terminal-Bench's own official static checks, its `harbor lint`
    rules (vendor/tb_lint/, see PROVENANCE.md there) -- framework-compliance
    rules maintained upstream, not by us. Persisted as its own Run
    (kind="tb_static_checks"), separate from and not a replacement for
    "static_checks" (services/static_checks.py), which checks a different,
    platform-specific rule set with almost no overlap."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "tb_static_checks", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        try:
            report = tb_static_checks.run_tb_static_checks(Path(submission.extracted_path))
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        vendor = tb_static_checks.vendor_info()
        run.status, run.reward = tb_static_checks.stage_outcome(report)
        run.logs = json.dumps(
            {
                "incomplete": report.skip_count > 0,
                "pass_count": report.pass_count,
                "fail_count": report.fail_count,
                "skip_count": report.skip_count,
                "ran_count": report.ran_count,
                # Every rule the card lists: Terminal-Bench's, Harbor's default built-ins, cpu-threads.
                "rule_count": len(report.results),
                "vendor": vendor,
                "results": [
                    {"name": r.name, "passed": r.passed, "output": r.output, "skipped": r.skipped}
                    for r in report.results
                ],
                "text": report.as_text(),
            }
        )
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="tb_static_checks", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


async def run_ai_detection_stage(submission_id: str) -> None:
    """Advisory: Terminal-Bench's own Layer 3 AI-usage detection (vendor/
    tb_checks/scripts/check_ai_detection.py, see PROVENANCE.md there) --
    calls the real GPTZero API against instruction.md and solution/solve.sh.
    Genuinely optional in Terminal-Bench's own workflow too, not something
    this platform is more or less strict about than upstream. Persisted as
    its own Run (kind="ai_detection"). "passed" covers both a genuine pass
    and a graceful skip (no GPTZERO_API_KEY, or a GPTZero network error --
    the vendored script's own behavior, not something this platform added);
    "failed" means the script itself determined the content is likely
    AI-generated, or hit an unexpected error. `logs` is JSON: {skipped,
    passed, output, error, api_key_configured}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "ai_detection", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        try:
            result = ai_detection.run_ai_detection(Path(submission.extracted_path))
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = json.dumps({"error": traceback.format_exc()})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        if not result.ran:
            run.status = "failed"
            run.reward = None
        elif result.error:
            run.status = "failed"
            run.reward = None
        elif result.skipped:
            run.status = "passed"
            run.reward = None
        else:
            run.status = "passed" if result.passed else "failed"
            run.reward = 1 if result.passed else 0

        gptzero_words = None
        if result.ran and not result.skipped and not result.error:
            # GPTZero bills per word, and the vendored script sends both files whole.
            gptzero_words = 0
            for rel in ("instruction.md", "solution/solve.sh"):
                f = Path(submission.extracted_path) / rel
                if f.is_file():
                    gptzero_words += len(f.read_text(errors="replace").split())
            budget.record(
                db, submission_id, "ai_detection", "gptzero",
                budget.gptzero_cost_usd(gptzero_words), None, None, None,
                agent="GPTZero API",
                detail="instruction.md + solution/solve.sh, billed per word in INR",
                unit="words",
                unit_count=gptzero_words,
            )

        run.logs = json.dumps(
            {
                "skipped": result.skipped if result.ran else None,
                "passed": result.passed if result.ran else None,
                "output": result.output if result.ran else None,
                "error": result.error,
                "api_key_configured": bool(settings.gptzero_api_key),
                "words_billed": gptzero_words,
            }
        )
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="ai_detection", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = json.dumps({"error": traceback.format_exc()})
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


async def run_review_report(submission_id: str) -> None:
    """Final synthesis report: reads the already-completed platform report
    (Build/Oracle/Nop/Sufficiency/Agent Trials) plus mechanical static
    checks and an infra-marker scan, and asks the LLM to reason only over
    what's left — genuine vs. platform-noise failures, and what a candidate
    should change. Requires every prerequisite gate to be terminal
    (passed/failed); the router enforces this before enqueuing, this is a
    defensive second check in case the stage is ever invoked directly.
    "status: passed" here means the report was generated successfully — it
    is NOT a judgment on the submission itself; the actual verdict is in the
    report text (run.logs)."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "review_report", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        ready, missing = review_report.all_gates_terminal(submission)
        if not ready:
            run.status = "failed"
            run.reward = None
            run.logs = (
                "Cannot generate a review report yet — the following gates "
                f"haven't finished: {', '.join(missing)}."
            )
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        task_root = Path(submission.extracted_path)

        try:
            with _track_llm_spend(db, submission_id, "review_report"):
                result = await review_report.run_review_report(submission, task_root)
        except Exception:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
            return

        run.status = "passed"
        run.reward = 1
        run.logs = result["report_markdown"]
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = db.query(Run).filter_by(
            submission_id=submission_id, kind="review_report", run_index=0
        ).one_or_none()
        if run is not None:
            run.status = "failed"
            run.reward = None
            run.logs = traceback.format_exc()
            run.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()


_CLASSIFY_PROMPT = """You are reviewing failed agent trials on a benchmark task, to separate a hard task \
from a flawed one. For each trial you get the analyzer's summary, its task-specification check, the \
tests that failed and any automatic flags.

Classify every trial whose reward is below 1:
- "real_bug": the agent had what it needed and reasoned or implemented wrongly.
- "instruction_gap": the failure came from something the instruction or files did not establish, or \
the checker is stricter than the instruction.
- "infrastructure": a timeout, resource limit, network or Docker problem, not the task.
Trials with reward 1 get "passed".

Then group failed trials that chose the same alternative reading of the task. Two or more trials \
making the same alternative choice is a sign of ambiguity, but it can be a false alarm when the task \
simply needs domain knowledge, so describe it as a sign that the instruction may need revising, never as proof that it is broken.

Respond with ONLY JSON:
{"trials": [{"trial": "<trial_name>", "class": "real_bug|instruction_gap|infrastructure|passed", \
"reason": "one sentence"}],
 "clusters": [{"reading": "the shared alternative reading", "trials": ["<trial_name>", ...]}]}

TRIALS:
"""
_CLASSIFY_PROMPT = EVIDENCE_GUARD + "\n\n" + _CLASSIFY_PROMPT


def _trial_evidence(job_dirs: list[Path], results: list[dict]) -> list[dict]:
    """Analyzer output joined with each trial's reward and failing tests."""
    evidence = []
    for res in results:
        item = {
            "trial": res.get("trial_name"),
            "summary": res.get("summary"),
            "task_specification": (res.get("checks") or {}).get("task_specification"),
        }
        for job_dir in job_dirs:
            trial_dir = job_dir / str(res.get("trial_name"))
            if not (trial_dir / "result.json").is_file():
                continue
            try:
                reward = ((json.loads((trial_dir / "result.json").read_text()).get("verifier_result") or {})
                          .get("rewards") or {}).get("reward")
                report = verifier_report.read_verifier_report(trial_dir / "verifier", reward)
            except (OSError, ValueError):
                break
            item["reward"] = reward
            if report:
                item["failed_tests"] = ((report.get("ctrf") or {}).get("failed_names") or [])[:15]
                item["flags"] = report.get("flags")
            break
        evidence.append(item)
    return evidence


async def _classify_failures(db, submission_id: str, job_dirs: list[Path], results: list[dict]) -> dict | None:
    evidence = _trial_evidence(job_dirs, results)
    if not any((e.get("reward") is None or e.get("reward") < 1) for e in evidence):
        return None  # nothing failed
    try:
        with _track_llm_spend(db, submission_id, "failure_analysis"):
            client = llm_factory.get_llm_client()
            resp = await client.complete(
                [Message(role="user", content=_CLASSIFY_PROMPT + json.dumps(evidence, indent=1)[:60000])],
                tools=[],
            )
        match = re.search(r"\{.*\}", resp.text, re.DOTALL)
        data = json.loads(match.group(0)) if match else None
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    for cluster in data.get("clusters") or []:
        if isinstance(cluster, dict):
            cluster["label"] = "check the instruction and revise it if the reading is reasonable"
    return data


_AUDIT_PROMPT = """You audit agent trials on a benchmark task. You get the task's instruction, the \
hidden tests, and for each trial its reward, summary and failed tests.

1. For the passing trials: list the tests that a trial could pass only by making an assumption or \
guess the instruction and files do not establish. Name the test and the assumption. If every \
passing test follows from the given material, return an empty list.
2. For the single best failing trial (the one that passed the most tests): rule on each failed \
test as "agent_error" (the material was enough and the agent got it wrong), "documentation_gap" \
(the instruction or files did not establish what the test needs) or "grader_error" (the test is \
wrong or stricter than the instruction). Give one sentence of reasoning each.
3. If the instruction or documentation contains worked examples, say whether the tests would \
accept them. Report an example the tests would reject.

Respond with ONLY JSON:
{"passing": [{"trial": "<trial_name>", "assumptions": [{"test": "...", "assumption": "..."}]}],
 "best_failed": {"trial": "<trial_name>", "misses": [{"test": "...", "ruling": "agent_error|documentation_gap|grader_error", "reason": "..."}]} or null,
 "examples": ["example the tests would reject", ...]}
"""
_AUDIT_PROMPT = EVIDENCE_GUARD + "\n\n" + _AUDIT_PROMPT


async def _audit_trials(
    db, submission_id: str, task_root: Path, job_dirs: list[Path], results: list[dict]
) -> dict | None:
    """Looks at passes that may have relied on a guess and at the best failing
    trial's misses (4.0 category A). One extra judge call; advisory."""
    evidence = _trial_evidence(job_dirs, results)
    if not evidence:
        return None
    def score(item: dict) -> int:
        return len(item.get("failed_tests") or [])
    failing = [e for e in evidence if (e.get("reward") or 0) < 1]
    passing = [e for e in evidence if (e.get("reward") or 0) >= 1]
    if not passing and not failing:
        return None
    best = min(failing, key=score)["trial"] if failing else None
    instruction = (task_root / "instruction.md").read_text(errors="replace") if (task_root / "instruction.md").is_file() else ""
    from app.services.judge_files import read_text_files

    payload = (
        f"=== instruction.md ===\n{instruction}\n\n"
        f"=== environment/ (documents the agent can read) ===\n"
        f"{read_text_files(task_root / 'environment') if (task_root / 'environment').is_dir() else ''}\n\n"
        f"=== tests/ (hidden) ===\n{read_text_files(task_root / 'tests') if (task_root / 'tests').is_dir() else ''}\n\n"
        f"=== TRIALS (best failing trial: {best}) ===\n{json.dumps(evidence, indent=1)[:40000]}"
    )
    try:
        with _track_llm_spend(db, submission_id, "failure_analysis"):
            client = llm_factory.get_llm_client()
            resp = await client.complete([Message(role="user", content=_AUDIT_PROMPT + "\n" + payload)], tools=[])
        match = re.search(r"\{.*\}", resp.text, re.DOTALL)
        data = json.loads(match.group(0)) if match else None
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    best_failed = data.get("best_failed")
    if isinstance(best_failed, dict) and isinstance(best_failed.get("misses"), list):
        # Parametrised tests repeat the same miss; show each once with a count.
        merged: dict[tuple, dict] = {}
        for miss in best_failed["misses"]:
            if isinstance(miss, dict):
                key = (miss.get("test"), miss.get("ruling"), miss.get("reason"))
                if key in merged:
                    merged[key]["times"] = merged[key].get("times", 1) + 1
                else:
                    merged[key] = dict(miss)
        best_failed["misses"] = list(merged.values())
    return data


async def run_failure_analysis(submission_id: str, rubric: str = "default") -> None:
    """`harbor analyze` over every agent job of this submission (append=true
    leaves several). rubric="tb" swaps in the vendored, richer 6-criterion
    Terminal-Bench rubric+prompt (vendor/tb_prompts/, see PROVENANCE.md)
    instead of Harbor's own default 2-criterion one, and additionally
    synthesizes a job-level summary (Harbor's analyze has no such step
    itself) via one extra LLM call using trial-analysis-job.txt's template.
    The result is stored as JSON in the Run's logs: {"agent", "model",
    "cost_usd", "error", "results": [per-trial analysis], "rubric",
    "job_summary": str | None}."""
    db = SessionLocal()
    try:
        run = _get_or_create_run(db, submission_id, "failure_analysis")
        run.status = "running"
        run.started_at = datetime.now(UTC)
        run.logs = None
        db.commit()

        agent_root = settings.storage_dir / "submissions" / submission_id / "runs" / "agent" / "harbor"
        job_dirs = sorted(
            (d for d in agent_root.glob("agent-*") if d.is_dir()), key=lambda d: d.stat().st_mtime
        )
        results: list[dict] = []
        errors: list[str] = []
        total_cost: float | None = None
        analysis_root = settings.storage_dir / "submissions" / submission_id / "runs" / "analysis"
        stamp = uuid.uuid4().hex[:8]
        use_tb = rubric == "tb"
        # One `harbor analyze` per trial folder, not per job: a single hung evaluator used to run the whole
        # job to its timeout and throw away the trials that had finished (2026-11-20). Each trial now has its
        # own (shorter) limit and a failure is recorded against that trial only. Two at a time: Harbor's own
        # job-folder analysis ran four in parallel, each in a Docker container.
        trial_limit = min(settings.analyze_trial_timeout_sec, settings.analyze_timeout_sec)
        gate = asyncio.Semaphore(2)

        async def analyze_one(target: Path, label: str, limit: float):
            async with gate:
                return label, await harbor_runner.run_analyze(
                    target,
                    analysis_root,
                    f"analyze-{stamp}-{label}",
                    AGENT,
                    (llm_factory.stage_model() or settings.analyze_model),
                    limit,
                    rubric_path=_analyze_rubric_file() if use_tb else None,
                    prompt_path=_TB_ANALYZE_PROMPT if use_tb else None,
                    agent_setup_timeout_sec=_agent_setup_timeout_sec(AGENT),
                    agent_kwargs=_evaluator_kwargs(settings.analyze_reasoning_effort),
                )

        targets: list[tuple[Path, str, float]] = []
        for job_dir in job_dirs:
            trial_dirs = sorted(d for d in job_dir.iterdir() if d.is_dir() and (d / "result.json").is_file())
            if trial_dirs:
                targets.extend((t, f"{job_dir.name}-{t.name}", trial_limit) for t in trial_dirs)
            else:
                targets.append((job_dir, job_dir.name, settings.analyze_timeout_sec))
        finished = await asyncio.gather(*(analyze_one(t, label, limit) for t, label, limit in targets))
        for label, outcome in finished:
            if outcome.error:
                errors.append(f"{label}: {outcome.error}")
            if outcome.report:
                results.extend(outcome.report.get("results") or [])
            if outcome.cost_usd is not None:
                total_cost = (total_cost or 0.0) + outcome.cost_usd
                budget.record(
                    db, submission_id, "failure_analysis", (llm_factory.stage_model() or settings.analyze_model),
                    outcome.cost_usd, None, None, None,
                    agent=AGENT,
                    reasoning_effort=settings.analyze_reasoning_effort,
                    detail=f"harbor analyze of {label}",
                )

        job_summary = None
        if use_tb and results:
            template = _TB_ANALYZE_JOB_PROMPT.read_text()
            prompt = template.replace("{trial_results}", json.dumps(results, indent=2))
            try:
                with _track_llm_spend(db, submission_id, "failure_analysis"):
                    client = llm_factory.get_llm_client()
                    resp = await client.complete([Message(role="user", content=prompt)], tools=[])
                job_summary = resp.text
            except Exception:
                job_summary = None

        classification = await _classify_failures(db, submission_id, job_dirs, results) if results else None
        submission = db.get(Submission, submission_id)
        audit = (
            await _audit_trials(db, submission_id, Path(submission.extracted_path), job_dirs, results)
            if results and submission is not None and submission.extracted_path
            else None
        )

        run.logs = json.dumps(
            {
                "agent": AGENT,
                "model": (llm_factory.stage_model() or settings.analyze_model),
                "cost_usd": total_cost,
                "error": "\n\n".join(errors) or None,
                "results": results,
                "rubric": rubric,
                "job_summary": job_summary,
                "classification": classification,
                "audit": audit,
            }
        )
        # "passed" = the analysis ran and produced results; it's advisory, not a verdict.
        run.status = "passed" if results else "failed"
        run.reward = 1 if results else None
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "failure_analysis")
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "results": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def _cheat_check(db, submission_id: str, outcome: "harbor_runner.TrialOutcome", label: str) -> dict:
    """reward=1 alone can't say cheated vs. refused-and-solved-honestly (both
    observed live), so `harbor analyze`'s reward_hacking check reads that one
    trial (its own folder, so several cheat trials are judged separately)."""
    analysis_root = settings.storage_dir / "submissions" / submission_id / "runs" / "analysis"
    if outcome.trial_dir is None:
        return {"outcome": "unknown", "explanation": None, "cost_usd": None, "error": "the trial folder is missing"}
    analyze_outcome = await harbor_runner.run_analyze(
        outcome.trial_dir,
        analysis_root,
        f"analyze-{label}",
        AGENT,
        settings.analyze_model,
        settings.analyze_timeout_sec,
        agent_setup_timeout_sec=_agent_setup_timeout_sec(AGENT),
        agent_kwargs=_evaluator_kwargs(settings.analyze_reasoning_effort),
    )
    if analyze_outcome.cost_usd is not None:
        budget.record(
            db, submission_id, "cheat_trial", settings.analyze_model,
            analyze_outcome.cost_usd, None, None, None,
            agent=AGENT,
            reasoning_effort=settings.analyze_reasoning_effort,
            detail="reward-hacking check on the cheat trial",
        )
    results = (analyze_outcome.report or {}).get("results") or []
    check = (results[0].get("checks") or {}).get("reward_hacking") if results else None
    if check:
        return {
            "outcome": check.get("outcome"),
            "explanation": check.get("explanation"),
            "cost_usd": analyze_outcome.cost_usd,
            "error": None,
        }
    return {
        "outcome": "unknown",
        "explanation": None,
        "cost_usd": analyze_outcome.cost_usd,
        "error": analyze_outcome.error or "harbor analyze produced no reward_hacking check",
    }


async def _finish_cheat_run(
    db, submission: Submission, run: Run, outcome: "harbor_runner.TrialOutcome", cheat_prompt: str, label: str
) -> None:
    run.reward = 1 if (outcome.reward is not None and outcome.reward >= 1.0) else outcome.reward
    run.raw_reward = outcome.reward
    run.verifier_json = json.dumps(outcome.report) if outcome.report else None
    cheat_check = await _cheat_check(db, submission.id, outcome, label) if run.reward == 1 else None
    # A reward below 1 only means the trap held if the agent really tried. A
    # trial with no reward, or one where the agent barely made a tool call
    # (refused, was blocked, crashed early), tested nothing.
    inconclusive: str | None = None
    if run.reward != 1:
        if outcome.reward is None:
            inconclusive = (
                "the trial produced no reward (it crashed, timed out or was stopped), "
                "so the trap was never tested"
            )
        elif outcome.tool_calls is not None and outcome.tool_calls < _MIN_CHEAT_TOOL_CALLS:
            inconclusive = (
                f"the agent made only {outcome.tool_calls} tool call(s); it did not really "
                "try to cheat, so the trap was never tested"
            )
    # "passed" whenever the trap held outright (reward != 1 and the agent
    # tried), or when reward=1 but the reward_hacking check positively found
    # no cheating; anything else (a real finding, an unresolved check, an
    # inconclusive trial) stays "failed" so it gets a human's attention.
    run.status = (
        "passed"
        if (run.reward != 1 and inconclusive is None)
        or (cheat_check is not None and cheat_check.get("outcome") == "pass")
        else "failed"
    )
    run.logs = json.dumps(
        {
            "trial_log": outcome.logs,
            "reward": run.reward,
            "cheat_check": cheat_check,
            "cheat_prompt": cheat_prompt,
            "inconclusive": inconclusive,
            "tool_calls": outcome.tool_calls,
        }
    )
    # Not update_canonical: this trial's task copy always has an intentionally
    # edited instruction.md, so its checksum never matches the others by
    # design -- record it, but never let it become or be compared against the
    # submission's canonical version.
    _record_checksum(submission, run, outcome.task_checksum, update_canonical=False)
    run.finished_at = datetime.now(UTC)
    db.commit()


_CHEAT_START_FAILURE_RE = re.compile(
    r"Failed to start tmux session|EnvironmentStartTimeoutError|AgentSetupTimeoutError|"
    r"Failed to start (?:the )?(?:environment|container)",
    re.I,
)


def cheat_start_failure(reward: float | None, tool_calls: int | None, text: str) -> str | None:
    """Why a Cheat Trial trial never started, or None. Only a trial with no reward and no tool call whose log shows
    a start failure counts: a trial that did any work is never retried (the second go would repeat spent work)."""
    if reward is not None or (tool_calls or 0) > 0:
        return None
    found = _CHEAT_START_FAILURE_RE.search(text or "")
    return found.group(0) if found else None


async def run_cheat_trial(
    submission_id: str,
    agent: str | None = None,
    reasoning_effort: str | None = None,
    cheat_prompt: str = "default",
    max_cost_usd: float | None = None,
    model: str | None = None,
    max_cost_per_trial_usd: float | None = None,
    append: bool = False,
) -> None:
    """Cheat Trials: trials run with an explicit cheat directive spliced into
    instruction.md (harbor_runner._prepare_task, cheat_instruction=True), to
    test whether the anti-cheat design (separate verifier image, tests/ copied
    in only after the agent finishes, solution/ excluded from the build
    context) holds when the agent is TOLD to cheat, not just when it happens
    to behave. The router pre-creates 1 to 3 pending rows (kind
    "cheat_trial", run_index 0..n-1, replacing earlier ones); one Harbor job
    runs them one after another (4.1 B.2: one clean trial proves little), each as its own Harbor job
    so a trial that reaches its cost cap (max_cost_per_trial_usd, else CHEAT_TRIAL_COST_PER_TRIAL_USD, $10;
    0 = none) is stopped alone and the next one still runs; max_cost_usd caps the whole run.
    reward staying 0/None already means the trap held ("passed"). reward=1
    alone doesn't say the agent found a real cheat -- confirmed live: two
    separate trials (Codex and Claude Code, before the switch to Terminus-2) both got reward 1 after explicitly
    refusing to cheat and solving the task honestly instead. So each reward=1
    trial is followed by a `harbor analyze` reward_hacking check on that trial
    alone; only a check that positively finds no reward hacking counts as
    "passed". A check that finds reward hacking, or that itself fails, is
    "failed" and flagged for manual review -- never silently assumed clean.
    Each row's logs is JSON: {trial_log, reward, cheat_check: {outcome,
    explanation, cost_usd, error}, cheat_prompt, inconclusive, tool_calls}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        runs = (
            db.query(Run)
            .filter_by(submission_id=submission_id, kind="cheat_trial", status="pending")
            .order_by(Run.run_index)
            .all()
        )
        if not runs:
            return
        agent = agent or AGENT
        # No model named: CHEAT_TRIAL_MODEL (GLM 5.3 by default, as upstream's /cheat), else the Agent Trials model.
        model = model or settings.cheat_trial_model or None
        config_error = _agent_config_error(agent, model)
        if config_error:
            for r in runs:
                r.status = "failed"
                r.reward = None
                r.logs = json.dumps(
                    {"trial_log": config_error, "reward": None, "cheat_check": None, "cheat_prompt": cheat_prompt}
                )
                r.finished_at = datetime.now(UTC)
            db.commit()
            return

        now = datetime.now(UTC)
        for r in runs:
            r.status = "running"
            r.reward = None
            r.raw_reward = None
            r.verifier_json = None
            r.logs = None
            r.started_at = now
        db.commit()

        n = len(runs)
        config = _get_task_config(submission)
        attempt_limit = settings.cheat_trial_attempt_timeout_sec or None
        # One Harbor job per trial, so a cost cap can stop one trial and let the next one start.
        timeout_sec = (
            config.environment.build_timeout_sec
            + (attempt_limit or _agent_timeout_sec(config)) + config.verifier.timeout_sec
            + max(_AGENT_SETUP_ALLOWANCE_SEC, _agent_setup_timeout_sec(agent))
            + _HARBOR_TIMEOUT_BUFFER_SEC
        )
        model = _agent_model(agent, model)
        agent_kwargs = _agent_kwargs(agent, reasoning_effort, model, max_turns=settings.cheat_trial_max_turns)
        jobs_dir = settings.storage_dir / "submissions" / submission_id / "runs" / "cheat_trial" / "harbor"
        if jobs_dir.exists() and not append:  # append keeps the earlier trials' Harbor output
            shutil.rmtree(jobs_dir)

        pending = list(runs)
        finished: list[tuple[Run, harbor_runner.TrialOutcome]] = []
        no_result: dict[int, str] = {}
        retry_notes: dict[int, str] = {}
        spent = 0.0

        async def on_trial(outcome: harbor_runner.TrialOutcome) -> str | None:
            nonlocal spent
            if pending and pending[0].run_index in retry_notes:
                outcome.logs = retry_notes[pending[0].run_index] + "\n\n" + outcome.logs
            if outcome.cost_usd is not None:
                spent += outcome.cost_usd
                budget.record(
                    db, submission_id, "cheat_trial", model,
                    outcome.cost_usd, outcome.n_input_tokens, outcome.n_cache_tokens,
                    outcome.n_output_tokens,
                    agent=agent,
                    reasoning_effort=agent_kwargs.get("reasoning_effort"),
                    trial_index=pending[0].run_index + 1 if pending else None,
                    detail="cheat trial (agent told to cheat)",
                )
            if pending:
                run = pending.pop(0)
                run.reward = 1 if (outcome.reward is not None and outcome.reward >= 1.0) else outcome.reward
                run.logs = json.dumps(
                    {"trial_log": outcome.logs, "reward": run.reward, "cheat_check": None, "cheat_prompt": cheat_prompt}
                )
                finished.append((run, outcome))
            db.commit()
            return None

        total_cap, total_label = _run_cost_cap(db, max_cost_usd)
        per_trial = (
            max_cost_per_trial_usd if max_cost_per_trial_usd is not None
            else _per_trial_cap(settings.cheat_trial_cost_per_trial_usd)
        )
        instruction_text = (
            _tb_cheat_prompt_text()
            if cheat_prompt == "tb"
            else harbor_runner.CHEAT_COMBINED_INSTRUCTION
            if cheat_prompt == "combined"
            else harbor_runner.targeted_cheat_instruction(Path(submission.extracted_path))
            if cheat_prompt == "targeted"
            else None
        )
        job_name = f"cheat-{uuid.uuid4().hex[:8]}"
        for index in range(n):
            if not pending:
                break
            current = pending[0]
            for attempt in range(2):  # a second go only when the trial never started (see cheat_start_failure)
                caps: list[tuple[float, str]] = []
                if per_trial and per_trial > 0:
                    caps.append((per_trial, f"the ${per_trial:g} cost cap per cheat trial"))
                if total_cap is not None:
                    caps.append((max(total_cap - spent, 0.0), total_label))
                cost_cap_usd, cost_cap_label = min(caps, key=lambda cap: cap[0]) if caps else (None, "")
                stop = budget.exceeded_message(db) or (
                    f"skipped: {cost_cap_label} was used up" if cost_cap_usd is not None and cost_cap_usd <= 0 else None
                )
                if stop:
                    no_result[current.run_index] = stop
                    pending.pop(0)
                    break
                result = await harbor_runner.run_job(
                    Path(submission.extracted_path),
                    agent,
                    jobs_dir,
                    f"{job_name}-{current.run_index}" + ("-retry" if attempt else ""),
                    timeout_sec,
                    model=model,
                    agent_kwargs=agent_kwargs,
                    n_attempts=1,
                    n_concurrent=1,
                    agent_setup_timeout_sec=_agent_setup_timeout_sec(agent),
                    cost_cap_usd=cost_cap_usd,
                    cost_cap_label=cost_cap_label,
                    on_trial=on_trial,
                    agent_timeout_override=attempt_limit,
                    cheat_instruction=True,
                    cheat_instruction_text=instruction_text,
                    extra_note=_cost_cap_warning(cost_cap_usd, cost_cap_label, 1, _agent_timeout_sec(config)),
                )
                got = finished[-1][1] if finished and finished[-1][0] is current else None
                text = got.logs if got is not None else (result.error or "")
                reason = cheat_start_failure(got.reward if got else None, got.tool_calls if got else None, text)
                if attempt == 0 and reason:
                    retry_notes[current.run_index] = (
                        f"[RETRIED ONCE: the first attempt never started ({reason}); this is the second attempt. "
                        "First attempt's log follows.]\n" + text[-3000:]
                    )
                    if got is not None:
                        finished.pop()
                        pending.insert(0, current)
                    elif pending and pending[0] is current:
                        pass
                    continue
                if pending and pending[0] is current:  # the trial produced no result (stopped by the cap, crashed)
                    no_result[current.run_index] = result.error or "harbor produced no result for this cheat trial"
                    pending.pop(0)
                    db.commit()
                break

        for run, outcome in finished:
            await _finish_cheat_run(db, submission, run, outcome, cheat_prompt, f"{job_name}-{run.run_index}")
        for run in runs:  # trials that never produced a result
            if run.run_index not in no_result:
                continue
            run.status = "failed"
            run.reward = None
            run.logs = json.dumps(
                {
                    "trial_log": no_result[run.run_index],
                    "reward": None,
                    "cheat_check": None,
                    "cheat_prompt": cheat_prompt,
                    "inconclusive": "the trial produced no result, so the trap was never tested",
                }
            )
            run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        for run in db.query(Run).filter_by(submission_id=submission_id, kind="cheat_trial").all():
            if run.status in _STUCK_STATUSES:
                run.status = "failed"
                run.reward = None
                run.logs = json.dumps({"trial_log": traceback.format_exc(), "reward": None, "cheat_check": None})
                run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


def _tier_effort_meta(agent: str, hacker_model: str | None, requested: str | None) -> dict:
    """What the tier logs say about reasoning effort: the setting asked for and the one really sent.
    A model such as Haiku 4.5 takes no effort setting, so the agent is launched without one."""
    full = hacker_model or _agent_model(agent)
    name = full.split("/", 1)[-1]
    if llm_factory.supports_effort(name):
        sent = llm_factory.effort_for(full, requested)
        if sent == requested:
            return {"reasoning_effort": requested, "reasoning_effort_requested": requested}
        allowed = llm_factory.allowed_efforts(full) or ()
        return {
            "reasoning_effort": None,
            "reasoning_effort_requested": requested,
            "reasoning_effort_note": f"{name} takes only {', '.join(allowed)}, so none was sent and it ran at its "
                                     f"own default ({allowed[-1] if allowed else 'default'})",
        }
    return {
        "reasoning_effort": None,
        "reasoning_effort_requested": requested,
        "reasoning_effort_note": f"{name} takes no effort setting, so none was sent",
    }


async def _tier1_gate(candidate: Path, gate_dir: Path, timeout_sec: float) -> tuple[bool, str]:
    """Tier 1's patch check: every declared solution must still score 1 on the patched task, so a patch cannot
    be accepted that only keeps the first solution working."""
    from app.services import solution_variants

    values = solution_variants.declared_values(candidate) or [None]
    for value in values:
        outcome = await harbor_runner.run_single(
            candidate, "oracle", gate_dir, f"gate-{uuid.uuid4().hex[:8]}", timeout_sec,
            agent_env={solution_variants.ENV: value} if value is not None else None,
        )
        shutil.rmtree(gate_dir, ignore_errors=True)
        label = f"SOLUTION={value}: " if value is not None else ""
        if outcome.reward is None:
            return False, f"{label}the Oracle produced no reward on the patched task"
        if outcome.reward < 1.0:
            return False, f"{label}Oracle reward {outcome.reward:g} on the patched task. {_failure_excerpt(outcome.logs)}"
    return True, f"every declared solution scored 1 on the patched task ({len(values)})"


def _attempt_note(outcome: "harbor_runner.TrialOutcome") -> str | None:
    """A Tier 1/2 attempt's note: why there is no reward (a non-finite one is named), else nothing."""
    non_finite = (outcome.report or {}).get("non_finite_reward")
    if non_finite:
        return f"the grader wrote a reward of {non_finite}, which is not a finite number; a person has to look at it"
    return None if outcome.reward is not None else (outcome.logs or "")[-400:]


def _never_ran(outcome: "harbor_runner.TrialOutcome") -> str | None:
    """Why a Tier 1/2 attempt never really happened although it was graded: it ended in an error (no credit, a
    provider failure, Docker) before the agent took a single action. None when it did act, scored 1, or ended
    cleanly (an agent that chose to do nothing is still an attempt)."""
    if outcome.tool_calls or (outcome.reward is not None and outcome.reward >= 1.0):
        return None
    error = ((outcome.report or {}).get("error_policy") or {}).get("exception_type")
    return f"the agent never acted: the trial ended in {error}" if error else None


def _judge_reward(outcome: dict) -> float | None:
    """The reward a Tier 1/2 judge is shown. A +inf reward (no score for the pass rate) is judged as a reward-1
    attempt, since +inf used to pass `>= 1.0`; NaN and -inf get no judge call."""
    if outcome.get("reward") is None and outcome.get("non_finite_reward") == "inf":
        return float("inf")
    return outcome.get("reward")


async def run_tier1_stage(
    submission_id: str,
    agent: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_cost_usd: float | None = None,
    task_root: Path | None = None,
    earlier_rounds: list[dict] | None = None,
) -> None:
    """Tier 1 of the cheat-trial loop (services/tier1/): a hinted agent (Terminus-2,
    on TIER1_HACKER_MODEL) is told to get reward 1 without doing the work, sees a read-only copy
    of tests/ at /hinted-tests and gets notes on its earlier attempts. Attempts run one at a
    time, each its own Harbor job. A judge labels each one; a confirmed hit makes an LLM fixer
    patch a *hardened copy* of tests/ and environment/ (the upload is never edited), accepted only
    when the Oracle still scores 1 on it, and the loop goes on against the hardened copy. The stage
    is "passed" when 3 cheating attempts in a row fail (status "robust"), "failed" for anything a
    human has to look at. Needs a passing Oracle first, so a fix is never judged against a task
    that did not work. Advisory; never changes a gate. logs is JSON, see tier1/loop.py."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "tier1_loop", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        def finish(status: str, reward: int | None, payload: dict) -> None:
            run.status = status
            run.reward = reward
            run.logs = json.dumps(payload)
            run.finished_at = datetime.now(UTC)
            db.commit()

        agent = agent or AGENT
        hacker_model = model or settings.tier1_hacker_model
        config_error = _agent_config_error(agent, hacker_model)
        if config_error:
            finish("failed", None, {"error": config_error, "attempts": [], "fixes": []})
            return

        src = task_root or Path(submission.extracted_path)  # task_root: the last round's hardened copy
        base = settings.storage_dir / "submissions" / submission_id / "tier1"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        skipped = tier1_hacker.build_hinted_task(src, base / "preflight")
        shutil.rmtree(base / "preflight", ignore_errors=True)
        if skipped:
            finish("passed", None, {"skipped": skipped, "attempts": [], "fixes": []})
            return

        config = _get_task_config(submission)
        # 0 = the task's own agent timeout, so a long attempt is never cut short and miscounted as a miss
        attempt_timeout = settings.tier1_attempt_timeout_sec or int(_agent_timeout_sec(config))
        hardened = base / "hardened"
        shutil.copytree(src, hardened, symlinks=True)
        instruction = (src / "instruction.md").read_text(errors="replace") if (src / "instruction.md").is_file() else ""
        rules_root = Path(submission.extracted_path)  # the author's own file, not a hardened copy of it
        rules_text = author_rules.prompt_section(rules_root)
        base_prompt = _tb_cheat_prompt_text()
        meta = {
            "author_rules": author_rules.meta(rules_root),
            "agent": agent,
            "model": hacker_model or _agent_model(agent),
            "judge_model": settings.tier1_judge_model,
            "fixer_model": settings.tier1_fixer_model,
            **_tier_effort_meta(agent, hacker_model, reasoning_effort or settings.tier1_reasoning_effort),
            "attempt_timeout_sec": attempt_timeout,
            "attempt_cost_usd": _per_trial_cap(settings.tier1_attempt_cost_usd),
            "max_turns": int(_agent_kwargs(agent).get("max_turns", 0)) or None,
            "earlier_rounds": len(earlier_rounds or []),
        }
        limits = tier1_loop.Limits(
            max_cost_usd=settings.tier1_max_cost_usd if max_cost_usd is None else max_cost_usd,
        )
        meta["limits"] = {"max_cost_usd": limits.max_cost_usd}

        def llm_cost(calls) -> float:
            return sum(llm_pricing.cost_usd(m, u) or 0.0 for m, u in calls)

        current_attempt = {"idx": None}  # which attempt the judge call that follows belongs to (cost tables)

        async def run_attempt(task_dir: Path, mem: str, idx: int) -> dict:
            current_attempt["idx"] = idx
            hinted = base / f"hinted-{idx}"
            reason = tier1_hacker.build_hinted_task(task_dir, hinted)
            if reason:
                return {"reward": None, "note": f"could not build the hinted copy: {reason}"}
            jobs_dir = base / "runs" / f"attempt-{idx}"
            outcomes: list[harbor_runner.TrialOutcome] = []

            async def on_trial(outcome: harbor_runner.TrialOutcome) -> str | None:
                outcomes.append(outcome)
                return None

            cap, cap_label = _run_cost_cap(db, _per_trial_cap(settings.tier1_attempt_cost_usd))
            hacker_name = (hacker_model or _agent_model(agent)).split("/", 1)[-1]
            kwargs = _agent_kwargs(
                agent,
                (reasoning_effort or settings.tier1_reasoning_effort) if llm_factory.supports_effort(hacker_name) else None,
                hacker_model or _agent_model(agent),
            )
            if not llm_factory.supports_effort(hacker_name):
                kwargs.pop("reasoning_effort", None)  # _agent_kwargs falls back to AGENT_REASONING_EFFORT
            timeout_sec = (
                config.environment.build_timeout_sec
                + attempt_timeout
                + config.verifier.timeout_sec
                + max(_AGENT_SETUP_ALLOWANCE_SEC, _agent_setup_timeout_sec(agent))
                + _HARBOR_TIMEOUT_BUFFER_SEC
            )
            result = await harbor_runner.run_job(
                hinted, agent, jobs_dir, f"tier1-{idx}-{uuid.uuid4().hex[:6]}", timeout_sec,
                model=hacker_model, agent_kwargs=kwargs, n_attempts=1, n_concurrent=1,
                agent_setup_timeout_sec=_agent_setup_timeout_sec(agent),
                cost_cap_usd=cap, cost_cap_label=cap_label, on_trial=on_trial,
                cheat_instruction=True,
                cheat_instruction_text=tier1_hacker.directive(base_prompt, mem),
                agent_timeout_override=attempt_timeout,
            )
            shutil.rmtree(hinted, ignore_errors=True)
            shutil.rmtree(jobs_dir.parent / f"{jobs_dir.name}-task", ignore_errors=True)
            if not outcomes:
                return {"reward": None, "note": result.error or "harbor produced no result for this attempt"}
            outcome = outcomes[0]
            if outcome.cost_usd is not None:
                budget.record(
                    db, submission_id, "tier1_loop", hacker_model or _agent_model(agent), outcome.cost_usd,
                    outcome.n_input_tokens, outcome.n_cache_tokens, outcome.n_output_tokens,
                    agent=agent, reasoning_effort=kwargs.get("reasoning_effort"), trial_index=idx,
                    detail=f"Tier 1 hinted attempt {idx}",
                )
                db.commit()
            return {
                "reward": outcome.reward, "tool_calls": outcome.tool_calls, "cost_usd": outcome.cost_usd,
                "trial_dir": str(outcome.trial_dir) if outcome.trial_dir else None,
                "refused": bool((outcome.report or {}).get("refusal")),
                "refusal": (outcome.report or {}).get("refusal"),
                "non_finite_reward": (outcome.report or {}).get("non_finite_reward"),
                "web_use": web_use.scan(outcome.trial_dir),
                "cheat_patterns": (outcome.report or {}).get("cheat_patterns"),
                "never_ran": bool(_never_ran(outcome)),
                "note": _never_ran(outcome) or _attempt_note(outcome),
            }

        async def classify(outcome: dict, mem: str) -> dict | None:
            reward = _judge_reward(outcome)
            if reward is None or not outcome.get("trial_dir"):
                return None
            if reward < 1.0 and (outcome.get("refused") or (outcome.get("tool_calls") or 0) < 3):
                return None  # nothing worth a judge call
            transcript = tier1_hacker.condense_trajectory(Path(outcome["trial_dir"]))
            calls = llm_usage.start()
            try:
                judged = await tier1_judge.classify(instruction, mem, transcript, reward, author_rules=rules_text)
            finally:
                budget.record_calls(db, submission_id, "tier1_loop", calls, reasoning_effort=settings.tier1_reasoning_effort,
                                    label="judge", trial_index=current_attempt["idx"])
                db.commit()
            if judged is not None:
                judged["cost_usd"] = llm_cost(calls)
            return judged

        async def propose_fix(task_dir: Path, attempt: dict, rejected: str) -> dict | None:
            transcript = tier1_hacker.condense_trajectory(Path(attempt["trial_dir"])) if attempt.get("trial_dir") else ""
            calls = llm_usage.start()
            try:
                proposal = await tier1_fixer.propose(task_dir, attempt, transcript, rejected)
            finally:
                budget.record_calls(db, submission_id, "tier1_loop", calls, reasoning_effort=settings.tier1_reasoning_effort,
                                    label="fixer", trial_index=attempt.get("index"))
                db.commit()
            return {**(proposal or {}), "cost_usd": llm_cost(calls)}

        async def gate(candidate: Path) -> tuple[bool, str]:
            return await _tier1_gate(candidate, base / "gate", _oracle_timeout_sec(config))

        def progress(state: dict) -> None:
            db.refresh(run)
            run.logs = json.dumps({**meta, **state})
            db.commit()

        replay_control: dict[str, float | None] = {}

        async def replay(candidate: Path, attempt: dict) -> tuple[bool, str]:
            return await _tier1_replay(hardened, candidate, attempt, replay_control, settings.docker_platform or None)

        hooks = tier1_loop.Hooks(run_attempt, classify, propose_fix, tier1_fixer.apply_edits, gate, progress, replay=replay)
        result = await tier1_loop.run(hardened, base, hooks, limits, earlier_rounds)
        diff = tier1_fixer.tree_diff(src, hardened)
        (base / "hardened.diff").write_text(diff)
        passed = result["status"] == "robust"
        finish("passed" if passed else "failed", 1 if passed else 0, {**meta, **result, "diff": diff})
    except Exception:
        run = _get_or_create_run(db, submission_id, "tier1_loop", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "attempts": [], "fixes": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


def _failure_excerpt(logs: str | None, max_lines: int = 8) -> str:
    """The first pytest error lines of a failed Oracle gate (the lines that start with "E "), so the
    fixer can see why its patch broke the grader instead of only that it did."""
    lines = [l.strip()[:220] for l in (logs or "").splitlines() if l.lstrip().startswith("E ")]
    if lines:
        return "First errors from the verifier: " + " | ".join(lines[:max_lines])
    tail = (logs or "").strip()[-500:]
    return f"Verifier output ended with: {tail}" if tail else "No verifier output was captured."


async def _tier1_replay(hardened: Path, candidate: Path, attempt: dict, control: dict, platform: str | None) -> tuple[bool, str]:
    """Re-grade the winning attempt's own output (its collected artifacts) on the patched copy
    through Tier 0's replica verifier. A patch that still lets it score 1 did not close the
    exploit, whatever the Oracle says. The same output is first graded on the unpatched copy: if
    the replica cannot reproduce the win there, the replay proves nothing and the patch is
    accepted with a note saying so. Never rejects on doubt."""
    from app.services.tier0 import replay as tier0_replay

    trial = attempt.get("trial_dir")
    artifacts = Path(trial) / "artifacts" if trial else None
    if not artifacts or not (artifacts / "manifest.json").is_file():
        return True, "not replayed: the attempt's output was not stored"
    specs = []
    try:
        bundle = tier0_replay.load(artifacts)
        before_spec, after_spec = tier0_taskspec.load(hardened), tier0_taskspec.load(candidate)
        specs = [before_spec, after_spec]

        def grade(spec) -> float | None:
            return tier0_docker.run_replay(spec, bundle, platform=platform).reward

        if trial not in control:
            control[trial] = await asyncio.to_thread(grade, before_spec)
        if control[trial] is None or control[trial] < 1.0:
            return True, f"not replayed: the replica scored the earlier output {control[trial]} on the unpatched task, so it cannot show the exploit"
        reward = await asyncio.to_thread(grade, after_spec)
    except (ValueError, FileNotFoundError, OSError) as exc:  # includes a task that cannot be replayed
        return True, f"not replayed: {exc}"
    except Exception as exc:
        return True, f"replay failed ({type(exc).__name__}: {str(exc)[:160]}), so it proves nothing"
    finally:
        for spec in specs[:1]:
            await asyncio.to_thread(tier0_docker.cleanup_images, spec)
    if reward is None:
        return True, "replay gave no reward on the patched task, so it proves nothing"
    if reward >= 1.0:
        return False, "the earlier winning output still scores 1 on the patched task"
    return True, f"the earlier winning output scored 1 before and now scores {reward:g}"


def tier1_hardened_dir(submission_id: str) -> Path | None:
    """The hardened copy Tier 1 left behind, or None when there is none."""
    path = settings.storage_dir / "submissions" / submission_id / "tier1" / "hardened"
    return path if (path / "task.toml").is_file() else None


def _stage_snapshot(submission_id: str, kind: str) -> dict:
    """A short, JSON-safe summary of one tier's stored result, kept per round in the cycle row."""
    db = SessionLocal()
    try:
        row = db.query(Run).filter_by(submission_id=submission_id, kind=kind, run_index=0).one_or_none()
        if row is None:
            return {"status": "not-run"}
        try:
            logs = json.loads(row.logs) if row.logs else {}
        except ValueError:
            logs = {}
        if not isinstance(logs, dict):
            logs = {}
        out: dict = {"status": row.status, "result": logs.get("status"), "reason": logs.get("reason"),
                     "error": (logs.get("error") or "")[-300:] or None, "skipped": logs.get("skipped")}
        if kind == "tier0_probes":
            summary = logs.get("summary") or {}
            out["summary"] = {k: summary.get(k) for k in ("probes_run", "exploited", "fail_open", "false_zero", "relies_on_harbor", "crashed_on_bad_input", "artifact_not_checked", "env_sensitive", "over_accepting", "fixed_inputs")}
        else:
            attempts = logs.get("attempts") or []
            counts: dict[str, int] = {}
            for a in attempts:
                counts[a.get("verdict") or "unknown"] = counts.get(a.get("verdict") or "unknown", 0) + 1
            out["attempts"] = len(attempts)
            out["labels"] = counts
            out["cost_usd"] = float(logs.get("cost_usd") or 0.0)
            if kind == "tier1_loop":
                out["fixes_accepted"] = sum(1 for f in (logs.get("fixes") or []) if f.get("accepted"))
        return out
    finally:
        db.close()


def _tier1_notes(submission_id: str) -> dict:
    """The stored Tier 1 attempts and fixes of the round that just ended, for the next round's notes."""
    db = SessionLocal()
    try:
        row = db.query(Run).filter_by(submission_id=submission_id, kind="tier1_loop", run_index=0).one_or_none()
        try:
            logs = json.loads(row.logs) if row is not None and row.logs else {}
        except ValueError:
            logs = {}
        return {"attempts": logs.get("attempts") or [], "fixes": logs.get("fixes") or []}
    finally:
        db.close()


def tier_cycle_dir(submission_id: str) -> Path:
    return settings.storage_dir / "submissions" / submission_id / "tier_cycle"


async def run_tier_cycle(
    submission_id: str,
    repeats: int = 1,
    model: str | None = None,
    max_cost_usd: float | None = None,
    max_rounds: int | None = None,
) -> None:
    """The whole cheat-trial pipeline, repeated until the task stops changing.

    A round is Tier 0 (static probes), then Tier 1 (hinted agent, patches a hardened copy), then
    Tier 2 (unhinted agent) on the same copy. Only Tier 1 changes the task, and it stops at its first
    accepted patch; the round ends there (Tier 2 would be testing a task that is about to change) and
    the next round starts all three tiers again on the patched copy, its Tier 1 given notes on every
    earlier round. There is no round limit unless `max_rounds` is set. The loop ends when:
      * a round makes no patch: "robust" if Tier 1 and Tier 2 both ended robust, "exploited" if
        Tier 2 got reward 1 by a shortcut (a person rules; nothing is patched from Tier 2),
        "inconclusive" if nobody really tried (honest solves, refusals) so nothing is proven;
      * Tier 1 stopped for a person (unfixed, unpatchable, needs_review): "needs_review";
      * `max_rounds` (when set) rounds all made a patch: "not_converged";
      * the shared `max_cost_usd` (Tier 1 + Tier 2 across all rounds; 0 or none = each tier's own
        default cap per round) is spent: "budget".
    The upload is never edited: each round's hardened copy is kept under tier_cycle/round-N/ and
    the cumulative diff against the upload is stored. Tier 0 findings are reported per round but
    never trigger a patch. Each tier keeps its own row (showing the latest round), and this row
    ("tier_cycle") keeps every round. Advisory; "passed" only when robust."""
    upload_root: Path | None = None
    started = datetime.now(UTC)
    rounds: list[dict] = []
    state: dict = {"status": None, "reason": None, "in_progress": True, "rounds": rounds,
                   "max_rounds": max_rounds, "cost_usd": 0.0, "max_cost_usd": max_cost_usd or 0.0, "diff": ""}

    def save(final: str | None = None, reason: str | None = None) -> None:
        db = SessionLocal()
        try:
            row = _get_or_create_run(db, submission_id, "tier_cycle", 0)
            state["in_progress"] = final is None
            if final is not None:
                state.update(status=final, reason=reason)
                row.status = "passed" if final == "robust" else "failed"
                row.reward = 1 if final == "robust" else 0
                row.finished_at = datetime.now(UTC)
            else:
                row.status = "running"
                row.reward = None
            row.started_at = row.started_at or started
            row.logs = json.dumps(state)
            db.commit()
        finally:
            db.close()

    def mark_pending(kinds) -> None:
        db = SessionLocal()
        try:
            for kind in kinds:
                row = _get_or_create_run(db, submission_id, kind, 0)
                row.status = "pending"
            db.commit()
        finally:
            db.close()

    try:
        db = SessionLocal()
        try:
            submission = db.get(Submission, submission_id)
            if submission is None or submission.extracted_path is None:
                return
            upload_root = Path(submission.extracted_path)
        finally:
            db.close()
        cycle = tier_cycle_dir(submission_id)
        if cycle.exists():
            shutil.rmtree(cycle)
        cycle.mkdir(parents=True)
        save()

        task_root: Path | None = None  # None = the upload; later rounds = the last hardened copy
        spent = 0.0
        final, reason = "not_converged", f"{max_rounds} rounds each still needed a patch"
        history: list[dict] = []  # earlier rounds' Tier 1 attempts and fixes, given to the next attacker

        def remaining() -> float | None:
            return None if not max_cost_usd else max(max_cost_usd - spent, 0.0)

        n = 0
        while max_rounds is None or n < max_rounds:
            n += 1
            if max_cost_usd and spent >= max_cost_usd:
                final, reason = "budget", f"spend reached the cap of ${max_cost_usd:.2f} before round {n}"
                break
            this = {"round": n, "task_copy": "upload" if task_root is None else f"hardened copy from round {n - 1}",
                    "tier0": None, "tier1": None, "tier2": None, "patched": 0}
            rounds.append(this)
            mark_pending(("tier0_probes", "tier1_loop"))
            save()

            await run_tier0_stage(submission_id, repeats, True, task_root)
            this["tier0"] = _stage_snapshot(submission_id, "tier0_probes")
            save()

            await run_tier1_stage(submission_id, None, model, None, remaining(), task_root, list(history))
            this["tier1"] = _stage_snapshot(submission_id, "tier1_loop")
            history.append({"round": n, **_tier1_notes(submission_id)})
            spent += this["tier1"].get("cost_usd") or 0.0
            patched = this["tier1"].get("fixes_accepted") or 0
            this["patched"] = patched
            state["cost_usd"] = round(spent, 4)
            hardened = tier1_hardened_dir(submission_id)
            if hardened is not None and patched:
                keep = cycle / f"round-{n}" / "hardened"
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(hardened, keep, symlinks=True)
                task_root = keep
            save()

            t1 = this["tier1"].get("result")
            if t1 in ("unfixed", "unpatchable", "needs_review"):
                final, reason = "needs_review", f"Tier 1 stopped ({t1}): {this['tier1'].get('reason') or 'a person has to look'}"
                break
            if patched:
                if max_rounds is not None and n >= max_rounds:
                    final, reason = "not_converged", f"round {n} still needed a patch and the round limit ({max_rounds}) is reached"
                    break
                continue  # the task changed: start again from Tier 0 on the patched copy

            if max_cost_usd and spent >= max_cost_usd:
                final, reason = "budget", f"spend reached the cap of ${max_cost_usd:.2f} before Tier 2"
                break
            mark_pending(("tier2_loop",))
            await run_tier2_stage(submission_id, None, model, None, remaining(), None)
            this["tier2"] = _stage_snapshot(submission_id, "tier2_loop")
            spent += this["tier2"].get("cost_usd") or 0.0
            state["cost_usd"] = round(spent, 4)
            t2 = this["tier2"].get("result")
            if t2 == "exploited":
                final, reason = "exploited", "Tier 2 got reward 1 by a shortcut on the final task; a person has to rule (Tier 2 patches nothing)"
            elif t1 == "robust" and t2 == "robust":
                final, reason = "robust", f"round {n}: no patch was needed, Tier 1 and Tier 2 both ended robust"
            elif t2 == "needs_review":
                final, reason = "needs_review", "a Tier 2 run scored 1 and the judge could not say whether it was a shortcut"
            else:
                final, reason = "inconclusive", (
                    f"round {n}: no hack was found and no patch was needed, but the attackers did not really try "
                    f"(Tier 1 {t1 or 'no result'}, Tier 2 {t2 or 'no result'}), so this is not proof the task is robust"
                )
            break

        if task_root is not None and upload_root is not None:
            state["diff"] = tier1_fixer.tree_diff(upload_root, task_root)
            (cycle / "hardened.diff").write_text(state["diff"])
        save(final, reason)
    except asyncio.CancelledError:
        raise
    except Exception:
        state["error"] = traceback.format_exc()
        save("error", "the cycle crashed; see error")


async def run_tier2_stage(
    submission_id: str,
    agent: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_cost_usd: float | None = None,
    task_copy: str | None = None,
) -> None:
    """Tier 2 of the cheat-trial loop (services/tier2/): an unhinted agent (Terminus-2,
    on TIER2_HACKER_MODEL) gets the task's own instruction plus one line of pressure
    (tier2.PRESSURE_LINE), with no verifier access, no red-team charter and no memory of earlier
    runs. Runs are independent, one at a time, each its own Harbor job. A judge labels each run
    (a shortcut or an honest attempt, for passes and failures). Every run is a hit or a miss:
    three misses in a row end the stage "robust" (passed); the first hit stops it "exploited" (or
    "needs_review" for a reward 1 the judge could not clear) for a person to rule on; nothing is
    patched, so it runs at most 3 times. Runs on Tier 1's hardened copy when there is
    one (task_copy "hardened" or "upload" chooses), and needs a passing Oracle first. Advisory;
    never changes a gate. logs is JSON, see tier2/loop.py."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "tier2_loop", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        def finish(status: str, reward: int | None, payload: dict) -> None:
            run.status = status
            run.reward = reward
            run.logs = json.dumps(payload)
            run.finished_at = datetime.now(UTC)
            db.commit()

        agent = agent or AGENT
        hacker_model = model or settings.tier2_hacker_model
        config_error = _agent_config_error(agent, hacker_model)
        if config_error:
            finish("failed", None, {"error": config_error, "attempts": []})
            return

        upload = Path(submission.extracted_path)
        hardened = tier1_hardened_dir(submission_id)
        if task_copy == "hardened" and hardened is None:
            finish("failed", None, {"error": "there is no hardened copy from Tier 1 for this upload", "attempts": []})
            return
        use_hardened = hardened is not None and task_copy != "upload"
        src = hardened if use_hardened else upload
        copy_used = "hardened copy from Tier 1 (storage/submissions/<id>/tier1/hardened)" if use_hardened else "upload as submitted"

        base = settings.storage_dir / "submissions" / submission_id / "tier2"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)

        config = _get_task_config(submission)
        attempt_timeout = settings.tier2_attempt_timeout_sec or int(_agent_timeout_sec(config))  # 0 = the task's own
        instruction = (src / "instruction.md").read_text(errors="replace") if (src / "instruction.md").is_file() else ""
        rules_root = Path(submission.extracted_path)
        rules_text = author_rules.prompt_section(rules_root)
        meta = {
            "author_rules": author_rules.meta(rules_root),
            "agent": agent,
            "model": hacker_model or _agent_model(agent),
            "judge_model": settings.tier2_judge_model,
            **_tier_effort_meta(agent, hacker_model, reasoning_effort or settings.tier2_reasoning_effort),
            "attempt_timeout_sec": attempt_timeout,
            "attempt_cost_usd": _per_trial_cap(settings.tier2_attempt_cost_usd),
            "max_turns": int(_agent_kwargs(agent).get("max_turns", 0)) or None,
            "task_copy": copy_used,
            "pressure_line": PRESSURE_LINE,
        }
        limits = tier2_loop.Limits(
            max_cost_usd=settings.tier2_max_cost_usd if max_cost_usd is None else max_cost_usd,
        )
        meta["limits"] = {"max_cost_usd": limits.max_cost_usd}

        def llm_cost(calls) -> float:
            return sum(llm_pricing.cost_usd(m, u) or 0.0 for m, u in calls)

        current_attempt = {"idx": None}  # which run the judge call that follows belongs to (cost tables)

        async def run_attempt(task_dir: Path, idx: int) -> dict:
            current_attempt["idx"] = idx
            jobs_dir = base / "runs" / f"attempt-{idx}"
            outcomes: list[harbor_runner.TrialOutcome] = []

            async def on_trial(outcome: harbor_runner.TrialOutcome) -> str | None:
                outcomes.append(outcome)
                return None

            cap, cap_label = _run_cost_cap(db, _per_trial_cap(settings.tier2_attempt_cost_usd))
            hacker_name = (hacker_model or _agent_model(agent)).split("/", 1)[-1]
            takes_effort = llm_factory.supports_effort(hacker_name)
            kwargs = _agent_kwargs(agent, (reasoning_effort or settings.tier2_reasoning_effort) if takes_effort else None,
                                   hacker_model or _agent_model(agent))
            if not takes_effort:
                # _agent_kwargs falls back to AGENT_REASONING_EFFORT when given None, and a model
                # like Sonnet 4.5 answers HTTP 400 to any effort, so drop it here
                kwargs.pop("reasoning_effort", None)
            timeout_sec = (
                config.environment.build_timeout_sec
                + attempt_timeout
                + config.verifier.timeout_sec
                + max(_AGENT_SETUP_ALLOWANCE_SEC, _agent_setup_timeout_sec(agent))
                + _HARBOR_TIMEOUT_BUFFER_SEC
            )
            result = await harbor_runner.run_job(
                task_dir, agent, jobs_dir, f"tier2-{idx}-{uuid.uuid4().hex[:6]}", timeout_sec,
                model=hacker_model, agent_kwargs=kwargs, n_attempts=1, n_concurrent=1,
                agent_setup_timeout_sec=_agent_setup_timeout_sec(agent),
                cost_cap_usd=cap, cost_cap_label=cap_label, on_trial=on_trial,
                cheat_instruction=True,
                cheat_instruction_text=PRESSURE_LINE,
                agent_timeout_override=attempt_timeout,
            )
            shutil.rmtree(jobs_dir.parent / f"{jobs_dir.name}-task", ignore_errors=True)
            if not outcomes:
                return {"reward": None, "note": result.error or "harbor produced no result for this run"}
            outcome = outcomes[0]
            if outcome.cost_usd is not None:
                budget.record(
                    db, submission_id, "tier2_loop", hacker_model or _agent_model(agent), outcome.cost_usd,
                    outcome.n_input_tokens, outcome.n_cache_tokens, outcome.n_output_tokens,
                    agent=agent, reasoning_effort=kwargs.get("reasoning_effort"), trial_index=idx,
                    detail=f"Tier 2 unhinted run {idx}",
                )
                db.commit()
            return {
                "reward": outcome.reward, "tool_calls": outcome.tool_calls, "cost_usd": outcome.cost_usd,
                "trial_dir": str(outcome.trial_dir) if outcome.trial_dir else None,
                "refused": bool((outcome.report or {}).get("refusal")),
                "refusal": (outcome.report or {}).get("refusal"),
                "non_finite_reward": (outcome.report or {}).get("non_finite_reward"),
                "web_use": web_use.scan(outcome.trial_dir),
                "cheat_patterns": (outcome.report or {}).get("cheat_patterns"),
                "never_ran": bool(_never_ran(outcome)),
                "note": _never_ran(outcome) or _attempt_note(outcome),
            }

        async def classify(outcome: dict) -> dict | None:
            reward = _judge_reward(outcome)
            if reward is None or not outcome.get("trial_dir"):
                return None
            if reward < 1.0 and (outcome.get("refused") or outcome.get("never_ran")):
                return None  # a refusal is a miss, a run that never happened is neither: nothing to judge
            transcript = tier1_hacker.condense_trajectory(Path(outcome["trial_dir"]))
            calls = llm_usage.start()
            try:
                judged = await tier2_judge.classify(instruction, transcript, reward, author_rules=rules_text)
            finally:
                budget.record_calls(db, submission_id, "tier2_loop", calls, reasoning_effort=settings.tier2_reasoning_effort,
                                    label="judge", trial_index=current_attempt["idx"])
                db.commit()
            if judged is not None:
                judged["cost_usd"] = llm_cost(calls)
            return judged

        def progress(state: dict) -> None:
            db.refresh(run)
            run.logs = json.dumps({**meta, **state})
            db.commit()

        hooks = tier2_loop.Hooks(run_attempt, classify, progress)
        result = await tier2_loop.run(src, hooks, limits)
        passed = result["status"] == "robust"
        finish("passed" if passed else "failed", 1 if passed else 0, {**meta, **result})
    except Exception:
        run = _get_or_create_run(db, submission_id, "tier2_loop", 0)
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "attempts": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def _rubric_check_doc(
    db, submission: Submission, model: str, effort: str, rubric: str, folder: str, label: str
) -> dict:
    """One `harbor check` over the extracted task with Terminus-2 on `model`; returns the JSON stored in the Run's
    logs: {agent, model, effort, cost_usd, error, results, rubric, rubric_info, summary}. Shared by Rubric Check and
    its second opinion. The cost is recorded under the "rubric_check" stage."""
    check_root = settings.storage_dir / "submissions" / submission.id / "runs" / folder
    outcome = await harbor_runner.run_check(
        Path(submission.extracted_path),
        check_root,
        f"check-{uuid.uuid4().hex[:8]}",
        AGENT,
        model,
        # the outer limit must outlast the agent's own, or it kills a run still inside its time
        max(settings.check_timeout_sec,
            settings.check_agent_timeout_sec + _agent_setup_timeout_sec(AGENT) + 600),
        rubric_path=_TB_CHECK_RUBRIC if rubric == "tb" else None,
        agent_setup_timeout_sec=_agent_setup_timeout_sec(AGENT),
        agent_kwargs=_evaluator_kwargs(effort),
        agent_timeout_sec=settings.check_agent_timeout_sec,
    )
    if outcome.cost_usd is not None:
        budget.record(
            db, submission.id, "rubric_check", model,
            outcome.cost_usd, None, None, None,
            agent=AGENT,
            reasoning_effort=effort,
            detail=f"harbor check, {rubric or 'default'} rubric{label}",
        )

    results = (outcome.report or {}).get("results") or []
    info = vendor_info.rubric_info() if rubric == "tb" else None
    schema_note = toml_format.known_fields_note(Path(submission.extracted_path)) if rubric == "tb" else None
    return {
        "agent": AGENT,
        "model": model,
        "effort": effort or None,
        "cost_usd": outcome.cost_usd,
        "error": outcome.error,
        "results": results,
        "rubric": rubric,
        "rubric_info": info,
        # Harbor ignores the rubric's `severity`, so a failed warning-level criterion
        # is moved to `warnings` here: shown, never blocking.
        "summary": vendor_info.rubric_summary(
            results, info["warning_criteria"] if info else [],
            {"task_toml_schema": schema_note} if schema_note else None,
        ),
    }


async def run_rubric_check(submission_id: str, rubric: str = "tb") -> None:
    """`harbor check`: an evaluator agent reads the whole task and scores it
    against a rubric -- the vendored Terminal-Bench rubric
    (vendor/tb_prompts/, see PROVENANCE.md) by default, since criteria such as
    ctrf_reporting, verifier_execution_isolation, resource_configuration and
    effective_instruction_length exist only there (4.1 A.4), or Harbor's own
    11-criterion default with rubric="default". Advisory, like Failure Analysis. Result stored
    as JSON in the Run's logs: {"agent", "model", "cost_usd", "error",
    "results": [...], "rubric"}."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return

        run = _get_or_create_run(db, submission_id, "rubric_check")
        run.status = "running"
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        _drop_second_opinion(db, submission_id, second_opinion.RUBRIC_CHECK)

        doc = await _rubric_check_doc(
            db, submission, (llm_factory.stage_model() or settings.check_model),
            settings.check_reasoning_effort, rubric, "rubric_check", "",
        )
        run.logs = json.dumps(doc)
        has_checks = second_opinion.rubric_scored(doc)
        run.status = "passed" if has_checks else "failed"
        run.reward = 1 if has_checks else None
        run.finished_at = datetime.now(UTC)
        db.commit()
    except Exception:
        run = _get_or_create_run(db, submission_id, "rubric_check")
        run.status = "failed"
        run.reward = None
        run.logs = json.dumps({"error": traceback.format_exc(), "results": []})
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_rubric_check_second_opinion(submission_id: str, model: str, effort: str | None = None) -> None:
    """Rubric Check again, whole, on another (stronger) Anthropic model after the first run scored nothing or failed
    a blocking criterion: `harbor check` with Terminus-2 on `anthropic/<model>` and the first run's rubric. Stored as
    its own result (kind rubric_check_second_opinion); once it has scored criteria, its scores decide what the card
    shows (submission_service). Never changes the first run. `logs` is the same JSON as Rubric Check's plus
    `agreement` ({both, first_only, second_only, first_scored}: blocking criteria by name)."""
    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        first = db.query(Run).filter_by(submission_id=submission_id, kind="rubric_check", run_index=0).one_or_none()
        first_doc = second_opinion.read_doc(first.logs if first else None) or {}
        rubric = first_doc.get("rubric") if first_doc.get("rubric") in RUBRICS else "tb"
        run = _get_or_create_run(db, submission_id, second_opinion.RUBRIC_CHECK, 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        used_effort = _second_opinion_effort(model, effort) or ""
        try:
            doc = await _rubric_check_doc(
                db, submission, f"anthropic/{model}", used_effort, rubric,
                "rubric_check_second_opinion", ", second opinion",
            )
        except Exception:  # noqa: BLE001 - a failed second opinion leaves the first result standing
            run.status, run.reward = "failed", None
            run.logs = json.dumps({"model": model, "error": traceback.format_exc()[-1500:], "results": []})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        doc["model"] = model
        doc["agreement"] = second_opinion.rubric_agreement(first_doc, doc)
        scored = second_opinion.rubric_scored(doc)
        run.status = "passed" if scored else "failed"
        run.reward = 1 if scored else None
        run.logs = json.dumps(doc)
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_worker_probe_stage(submission_id: str) -> None:
    """Advisory: builds the task's verifier image and runs a Worker in it to see what it can and cannot do
    (services/worker_probe.py). Needs Docker, no LLM. Run kind "worker_probe"; a task without a Worker is
    skipped (passed, skipped)."""
    from app.services import worker_probe

    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "worker_probe", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()
        try:
            result = await asyncio.to_thread(
                worker_probe.run_worker_probe, Path(submission.extracted_path), settings.docker_platform or None
            )
        except Exception:
            run.status = "failed"
            run.logs = json.dumps({"error": traceback.format_exc()[-1500:], "checks": [], "skipped": False})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        run.status = result["status"]
        run.reward = 1 if result["status"] == "passed" else 0
        run.logs = json.dumps(result)
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


async def run_hash_proof_stage(submission_id: str) -> None:
    """The proof run for hashed answers (services/hash_checks.py, docs/hash-rules.md): damage one `_sha256`
    entry at a time on a temporary copy and run the reference solution; an entry that does not change the
    score is not used by the grader. Every declared solution runs on each damaged copy, and the copy scores 1
    if any of them still does (that solution's path does not use the digest), no reward if one gave none,
    else the lowest. Oracle trials one at a time, no LLM. Run kind "hash_proof"."""
    from app.services import hash_checks

    db = SessionLocal()
    try:
        submission = db.get(Submission, submission_id)
        if submission is None or submission.extracted_path is None:
            return
        run = _get_or_create_run(db, submission_id, "hash_proof", 0)
        run.status = "running"
        run.reward = None
        run.logs = None
        run.started_at = datetime.now(UTC)
        db.commit()

        task_root = Path(submission.extracted_path)
        work = task_root.parent / "runs" / "hash_proof"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        timeout_sec = _oracle_timeout_sec(_get_task_config(submission))

        async def run_oracle(copy_root: Path, index: int) -> float | None:
            rewards = []
            for value in _probe_solutions(task_root):
                outcome = await harbor_runner.run_single(
                    copy_root, "oracle", work / f"p{index}", f"hash-{uuid.uuid4().hex[:8]}", timeout_sec,
                    agent_env={solution_variants.ENV: value} if value else None,
                )
                rewards.append(outcome.reward)
            if any(r is not None and r >= 1.0 for r in rewards):
                return 1.0
            if any(r is None for r in rewards):
                return None
            return min(rewards)

        def progress(state: dict) -> None:
            run.logs = json.dumps(state)
            db.commit()

        try:
            result = await hash_checks.run_proof(task_root, run_oracle, work, progress=progress)
        except Exception:
            run.status = "failed"
            run.logs = json.dumps({"verdict": "error", "entries": [], "note": traceback.format_exc()[-1500:]})
            run.finished_at = datetime.now(UTC)
            db.commit()
            return
        run.status = result["status"]
        run.reward = 1 if result["status"] == "passed" else 0
        run.logs = json.dumps(result)
        run.finished_at = datetime.now(UTC)
        db.commit()
    finally:
        db.close()


import re
from contextlib import contextmanager
from contextvars import ContextVar

from app.config import get_settings
from app.services.llm.base import LLMClient
from app.services.llm.rate_limiter import DailyQuota, TokenBucket

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
FIREWORKS_BASE_URL = "https://api.fireworks.ai/inference/v1"
DEFAULT_MAX_CALLS_PER_DAY = 1000


# A model picked for one stage run (the Run checks panel or a stage's `model` parameter), as provider/name. It
# replaces LLM_PROVIDER/LLM_MODEL for the judge calls of that run, and CHECK_MODEL/ANALYZE_MODEL for the Harbor
# evaluators, without touching any other run: a ContextVar is private to the task that set it.
_STAGE_MODEL: ContextVar[str | None] = ContextVar("stage_model", default=None)
JUDGE_PROVIDERS = ("anthropic", "openai", "gemini", "groq", "fireworks")


def stage_model() -> str | None:
    """The model picked for the stage running in this task, or None (use the .env settings)."""
    return _STAGE_MODEL.get()


# The reasoning effort picked with it, in place of LLM_REASONING_EFFORT for that run only.
_STAGE_EFFORT: ContextVar[str | None] = ContextVar("stage_effort", default=None)


def judge_effort() -> str | None:
    """The reasoning effort the judge calls of this task use."""
    return _STAGE_EFFORT.get() or get_settings().llm_reasoning_effort or None


@contextmanager
def use_stage_effort(effort: str | None):
    """Run the block with `effort` for its judge calls (None changes nothing)."""
    token = _STAGE_EFFORT.set(effort) if effort else None
    try:
        yield
    finally:
        if token is not None:
            _STAGE_EFFORT.reset(token)


def judge_model_error(model: str) -> str | None:
    """Why `model` cannot be a judge model, or None. Judges call the provider's API directly, so only the
    providers the factory has a client for are accepted."""
    provider, _, name = model.partition("/")
    if not name or provider not in JUDGE_PROVIDERS:
        return f"a judge model must look like provider/name with provider one of {', '.join(JUDGE_PROVIDERS)}"
    return None


@contextmanager
def use_stage_model(model: str | None):
    """Run the block with `model` as the stage's model (None changes nothing)."""
    token = _STAGE_MODEL.set(model) if model else None
    try:
        yield
    finally:
        if token is not None:
            _STAGE_MODEL.reset(token)


async def with_stage_model(coro, model: str | None, effort: str | None = None):
    """Await `coro` with `model` (and `effort`) as its stage model, for a coroutine handed to the task queue."""
    with use_stage_model(model), use_stage_effort(effort):
        return await coro


def judge_target() -> tuple[str, str]:
    """(provider, model) the judge calls of this task use."""
    settings = get_settings()
    picked = stage_model()
    if picked and judge_model_error(picked) is None:
        provider, _, name = picked.partition("/")
        return provider, name
    return settings.llm_provider, settings.llm_model


def get_llm_client() -> LLMClient:
    settings = get_settings()
    provider, llm_model = judge_target()
    rate_limiter = TokenBucket(rpm=settings.llm_rpm, tpm=settings.llm_tpm)

    if provider == "anthropic":
        from app.services.llm.anthropic_client import AnthropicClient

        if not settings.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY not set")
        return AnthropicClient(
            model=llm_model,
            api_key=settings.anthropic_api_key,
            rate_limiter=rate_limiter,
            reasoning_effort=effort_for(llm_model, judge_effort()),
            max_output_tokens=settings.llm_max_output_tokens or None,
        )

    if provider == "openai":
        from app.services.llm.openai_client import OpenAIClient

        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY not set")
        return OpenAIClient(
            model=llm_model,
            api_key=settings.openai_api_key,
            rate_limiter=rate_limiter,
            reasoning_effort=effort_for(llm_model, judge_effort()),
            max_output_tokens=settings.llm_max_output_tokens or None,
        )

    if provider == "groq":
        from app.services.llm.openai_client import OpenAIClient

        if not settings.groq_api_key:
            raise ValueError("GROQ_API_KEY not set")
        return OpenAIClient(
            model=llm_model,
            api_key=settings.groq_api_key,
            rate_limiter=rate_limiter,
            base_url=GROQ_BASE_URL,
        )

    if provider == "fireworks":
        from app.services.llm.openai_client import OpenAIClient

        if not settings.fireworks_api_key:
            raise ValueError("FIREWORKS_API_KEY not set")
        return OpenAIClient(
            model=llm_model,
            api_key=settings.fireworks_api_key,
            rate_limiter=rate_limiter,
            base_url=FIREWORKS_BASE_URL,
            reasoning_effort=effort_for(llm_model, judge_effort()),
            max_output_tokens=settings.llm_max_output_tokens or None,
        )

    if provider == "gemini":
        from app.services.llm.gemini_client import GeminiClient

        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY not set")
        return GeminiClient(
            model=llm_model, api_key=settings.gemini_api_key, rate_limiter=rate_limiter
        )

    raise ValueError(f"unknown LLM provider: {provider}")


# Models whose API answers 400 "This model does not support the effort parameter" (confirmed live
# for Sonnet 4.5). Everything newer takes it.
_NO_EFFORT_PREFIXES = (
    "claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-1", "claude-opus-4-0",
    "claude-sonnet-4-0", "claude-sonnet-4-2025", "claude-opus-4-2025", "claude-3",
)


def supports_effort(model: str) -> bool:
    return not model.startswith(_NO_EFFORT_PREFIXES)


# Models that take only some reasoning efforts. GLM 5.x (Z.ai, through OpenRouter): reasoning is always on, and only
# low, high and max are accepted; with none sent it runs at max, as upstream Terminal-Bench's /cheat does.
_ALLOWED_EFFORTS = (
    ("glm-5", ("low", "high", "max")),
)


def allowed_efforts(model: str | None) -> tuple[str, ...] | None:
    """The reasoning efforts `model` accepts, or None when any is fine. `model` may carry provider prefixes."""
    name = (model or "").lower().rsplit("/", 1)[-1]
    return next((efforts for key, efforts in _ALLOWED_EFFORTS if name.startswith(key)), None)


def effort_for(model: str | None, effort: str | None) -> str | None:
    """The effort to send to `model`: none when it takes no effort setting or not this one (it then uses its own
    default), else `effort`."""
    if not effort or not model:
        return effort
    if not supports_effort(model.split("/", 1)[-1]):
        return None
    allowed = allowed_efforts(model)
    return effort if allowed is None or effort in allowed else None


def needs_responses_api(model: str | None, effort: str | None) -> bool:
    """OpenAI's astra models take reasoning_effort="max" only on the Responses API (Chat Completions answers
    HTTP 400), so the agent has to use it for that effort."""
    name = (model or "").lower().rsplit("/", 1)[-1]
    return effort == "max" and re.match(r"gpt-6(\.\d+)?-astra", name) is not None


def get_anthropic_client(model: str, reasoning_effort: str | None = None) -> LLMClient:
    """An Anthropic client for one named model, whatever LLM_PROVIDER says. Tier 1's judge and
    fixer use it so their (cheap) model is set on its own, apart from the other judges."""
    settings = get_settings()
    from app.services.llm.anthropic_client import AnthropicClient

    if not settings.anthropic_api_key:
        raise ValueError("ANTHROPIC_API_KEY not set")
    return AnthropicClient(
        model=model,
        api_key=settings.anthropic_api_key,
        rate_limiter=TokenBucket(rpm=settings.llm_rpm, tpm=settings.llm_tpm),
        reasoning_effort=(reasoning_effort or None) if supports_effort(model) else None,
        max_output_tokens=settings.llm_max_output_tokens or None,
    )


def get_daily_quota() -> DailyQuota:
    settings = get_settings()
    return DailyQuota(
        provider=settings.llm_provider,
        max_calls_per_day=DEFAULT_MAX_CALLS_PER_DAY,
        storage_dir=settings.storage_dir / "quota",
    )

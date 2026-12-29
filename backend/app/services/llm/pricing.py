"""USD prices per million tokens as (input, cached input, output, cache write).
Only models listed here get their spend tracked against the budget; anything
else (e.g. Fireworks) is left untracked rather than recorded at a wrong price.

Cache writes cost more than plain input (25% more for gpt-6-astra) and the API
reports them separately, so leaving them out under-counts nearly every fresh
prompt. OpenAI bills a whole request at higher rates once its input passes 272k
tokens; LONG_CONTEXT holds those rates for the models that have them (agent
trials resend the whole conversation, so long trials cross it)."""

from app.services.llm.base import Usage

PRICES_PER_M: dict[str, tuple[float, float, float, float]] = {
    "gpt-6-astra": (10.0, 1.0, 50.0, 12.5),
    # gpt-6.3-astra: $8 / $0.40 cached / $40 per M, cache write $10 (30-minute retention), the same as LiteLLM's
    # cost map and published price guides (Dec 2026; OpenAI's own page was not read). Harbor's trial costs already
    # use these rates; this entry is the platform's fallback and the cut-off reply estimate.
    "gpt-6.3-astra": (8.0, 0.40, 40.0, 10.0),
    "gpt-6-sol": (2.0, 0.2, 10.0, 2.5),
    "gpt-6-luna": (0.1, 0.01, 0.5, 0.125),
    # Google paid tier; no cache-write premium, output includes thinking tokens.
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50, 0.30),
    # Anthropic list price; cache reads are 0.025x input on Fable 5.1, 5-minute cache writes 1.25x.
    "claude-fable-5-1": (10.0, 0.25, 50.0, 12.5),
    # Fable 5.2: $8 / $40 per M, cache read $0.20, 5-minute cache write $10 (LiteLLM's cost map in Harbor 0.28.0).
    "claude-fable-5-2": (8.0, 0.20, 40.0, 10.0),
    # Sonnet 5.5: $2 / $10 per M, cache read 0.1x, 5-minute cache write 1.25x.
    "claude-sonnet-5-5": (2.0, 0.20, 10.0, 2.5),
    # Sonnet 5.6 ($2 / $10, cache read $0.10) and Opus 5.6 ($4 / $20, cache read $0.20); 5-minute cache write 1.25x.
    # The same in Anthropic's price list and LiteLLM's cost map in Harbor 0.28.0.
    "claude-sonnet-5-6": (2.0, 0.10, 10.0, 2.5),
    "claude-opus-5-6": (4.0, 0.20, 20.0, 5.0),
    # Haiku 5.5: $0.10 / $0.50 per M for prompts up to 100K tokens ($0.50 / $2.50 beyond, not
    # modelled). Cache rates assumed to follow the other models (read 0.1x, 5-minute write 1.25x).
    "claude-haiku-5-5": (0.10, 0.01, 0.50, 0.125),
    # Haiku 4.5: $1 / $5 per M, cache read 0.1x, 5-minute cache write 1.25x (matches LiteLLM's cost map).
    "claude-haiku-4-5": (1.00, 0.10, 5.00, 1.25),
    # Sonnet 4.5 (retires 2026-11-30): $3 / $15 per M, cache read 0.1x, 5-minute cache write 1.25x.
    "claude-sonnet-4-5": (3.0, 0.30, 15.0, 3.75),
    # Sonnet 4.6 (Harbor's own default model for check/analyze): $3 / $15 per M, cache read 0.1x, 5-minute write 1.25x.
    "claude-sonnet-4-6": (3.0, 0.30, 15.0, 3.75),
    # Fireworks serverless gpt-oss-120b ($0.15 / $0.015 cached / $0.60); no cache-write premium.
    # Keyed without the "fireworks_ai/" LiteLLM prefix, which callers strip.
    "accounts/fireworks/models/gpt-oss-120b": (0.15, 0.015, 0.60, 0.15),
    # GLM 5.3 through OpenRouter (keyed without the "openrouter/" prefix). OpenRouter sends each request to one of
    # ~50 hosts at that host's price (Dec 2026: $0.07 to $2.10 in, $1.32 to $6.60 out per M). This is Z.ai's own price
    # ($1.40 / $0.26 cached / $4.40), above what most requests cost, so the budget guard errs on the safe side. Only a
    # fallback: Terminus-2 reports OpenRouter's real cost per trial (seen live: $0.0035 for one smoke-task trial).
    "z-ai/glm-5.3": (1.40, 0.26, 4.40, 1.40),
}


# Rates for a request whose input is over the threshold: (threshold, input, cached, output, cache write) per M.
LONG_CONTEXT: dict[str, tuple[int, float, float, float, float]] = {
    "gpt-6.3-astra": (272_000, 16.0, 0.80, 60.0, 20.0),
}

# Each model's own largest reply in tokens (LiteLLM's cost map), for estimating a reply cut off at that limit.
MAX_OUTPUT_TOKENS: dict[str, int] = {
    "gpt-6-astra": 128_000,
    "gpt-6.3-astra": 128_000,
}


def is_priced(model: str) -> bool:
    return model in PRICES_PER_M


def cost_usd(model: str, usage: Usage) -> float | None:
    prices = PRICES_PER_M.get(model)
    if prices is None:
        return None
    input_price, cached_price, output_price, write_price = prices
    tier = LONG_CONTEXT.get(model)
    if tier and usage.input_tokens > tier[0]:
        input_price, cached_price, output_price, write_price = tier[1:]
    uncached = max(usage.input_tokens - usage.cached_tokens - usage.cache_write_tokens, 0)
    return (
        uncached * input_price
        + usage.cached_tokens * cached_price
        + usage.cache_write_tokens * write_price
        + usage.output_tokens * output_price
    ) / 1_000_000

"""Which Terminus-2 the platform launches: stock, or terminus-2-minimal (harbor_agents/terminus_simple.py).

Why: Anthropic models refuse stock Terminus-2's prompt (stop_reason refusal, category reasoning_extraction,
since 2026-12-04). TERMINUS_VARIANT=minimal swaps in TerminusMinimal for `anthropic/*` models only; any other
model, and any agent that is not Terminus-2, is left alone. Every place the platform starts the harness goes
through `resolve`, so one setting changes agent trials, evidence sets, the cheat trial, Tier 1, Tier 2,
Failure Analysis and Rubric Check together.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.config import get_settings

AGENT_DIR = Path(__file__).resolve().parent.parent.parent / "harbor_agents"
MINIMAL_AGENT = "harbor_agents.terminus_simple:TerminusMinimal"
MINIMAL_LABEL = "terminus-2-minimal"
REFUSED = "ModelRefusedError"


def is_active(agent: str, model: str | None) -> bool:
    return (
        get_settings().terminus_variant.strip().lower() == "minimal"
        and agent == "terminus-2"
        and (model or "").startswith("anthropic/")
    )


def resolve(agent: str, model: str | None) -> tuple[str, dict[str, str], str | None]:
    """(value for --agent, extra environment, label shown to people or None when stock)."""
    if not is_active(agent, model):
        return agent, {}, None
    backend = str(AGENT_DIR.parent)
    return MINIMAL_AGENT, {"PYTHONPATH": backend}, MINIMAL_LABEL


def write_job_config(path: Path) -> Path:
    """A refusal is not a 0: Harbor must not retry it, grade it or count its reward."""
    path.write_text(json.dumps({"override_error_policy": {
        REFUSED: {"should_retry": False, "should_grade": False, "has_valid_reward": False}}}))
    return path

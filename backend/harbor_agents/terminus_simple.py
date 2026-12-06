"""Terminus-2 with a short prompt, a JSON schema on each reply, and a stop at the first refusal.

Why: since 2026-12-04 Anthropic models refuse stock Terminus-2's prompt with
`stop_reason: refusal`, category `reasoning_extraction`. Removing only the
`analysis` and `plan` fields was still refused (req_011Chi17KqThVXoG8TTTEZA5);
a short prompt that asks only for the keystrokes was accepted
(req_011Chi1teugjkmAFowJXGvC8).

Differences from stock Terminus-2 (results must be labelled as this variant):
- prompt: `terminus-json-simple.txt` (task, terminal, keystroke rules; no
  analysis/plan/summary field);
- every main-loop reply is constrained by `commands_schema.json` (structured
  outputs); context summaries are left free text;
- a refusal (`finish_reason == "content_filter"`) is never retried: the trial
  stops with `ModelRefusedError`, `refusal.json` is written next to the
  trajectory, and the request id is kept;
- the Anthropic request id of every call goes to `request_ids.jsonl`.

Run with `harbor run -a harbor_agents.terminus_simple:TerminusSimple` with the
backend folder on PYTHONPATH, and give Harbor a job config that marks
`ModelRefusedError` as not graded and not retried (a refusal is not a 0).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tenacity import (
    retry,
    retry_if_exception_type,
    retry_if_not_exception_type,
    stop_after_attempt,
)

from harbor.agents.terminus_2.terminus_2 import Terminus2
from harbor.agents.terminus_2.terminus_json_plain_parser import TerminusJSONPlainParser
from harbor.llms.base import ContextLengthExceededError
from harbor.llms.lite_llm import LiteLLM

HERE = Path(__file__).parent
TEMPLATE = HERE / "terminus-json-simple.txt"
SCHEMA = json.loads((HERE / "commands_schema.json").read_text())
RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "terminal_commands", "schema": SCHEMA, "strict": True},
}


class ModelRefusedError(Exception):
    """The model provider refused the request (e.g. Anthropic stop_reason=refusal)."""

    def __init__(self, details: dict[str, Any]):
        self.details = details
        stop = details.get("stop_details") or {}
        super().__init__(
            "Model refused the request (stop_reason=refusal, category="
            f"{stop.get('category')}, request_id={details.get('request_id')}). "
            "Not retried."
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RefusalAwareLiteLLM(LiteLLM):
    """LiteLLM that adds the reply schema, logs request ids and raises on a refusal.

    Instances are made by swapping the class of the LiteLLM Terminus-2 builds,
    so the attributes below are read with getattr defaults.
    """

    def _extract_usage_info(self, response):
        self._last_raw_response = response
        return super()._extract_usage_info(response)

    async def call(
        self,
        prompt: str,
        message_history: list = [],
        response_format: Any = None,
        logging_path: Path | None = None,
        **kwargs,
    ):
        if response_format is None and getattr(self, "use_schema", True):
            response_format = RESPONSE_FORMAT
        self._last_raw_response = None
        result = await super().call(
            prompt, message_history, response_format, logging_path, **kwargs
        )
        details = self._describe_last_response()
        self._log_request(details)
        if details.get("finish_reason") == "content_filter" or details.get("stop_reason") == "refusal":
            raise ModelRefusedError(details)
        return result

    def _describe_last_response(self) -> dict[str, Any]:
        raw = getattr(self, "_last_raw_response", None)
        if raw is None:
            return {}
        try:
            choice = raw["choices"][0]
            message = choice["message"]
            psf = getattr(message, "provider_specific_fields", None) or {}
            hidden = getattr(raw, "_hidden_params", None) or {}
            headers = hidden.get("additional_headers") or {}
            usage = getattr(raw, "usage", None)
            return {
                "at_utc": _now(),
                "request_id": headers.get("request-id") or headers.get("llm_provider-request-id"),
                "finish_reason": choice.get("finish_reason"),
                "stop_reason": psf.get("stop_reason"),
                "stop_details": psf.get("stop_details"),
                "output_tokens": getattr(usage, "completion_tokens", None),
                "schema": bool(getattr(self, "use_schema", True)),
            }
        except Exception as exc:  # never let logging break a trial
            return {"at_utc": _now(), "describe_error": repr(exc)}

    def _log_request(self, details: dict[str, Any]) -> None:
        path = getattr(self, "request_log_path", None)
        if path is None or not details:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as f:
                f.write(json.dumps(details) + "\n")
        except OSError:
            pass


class SimpleParser(TerminusJSONPlainParser):
    """Stock JSON parser with only `commands` required and no field-order check."""

    def __init__(self):
        super().__init__()
        self.required_fields = ["commands"]

    def _check_field_order(self, data, response, warnings) -> None:
        return None


_stock_query_llm = Terminus2._query_llm.__wrapped__


class TerminusSimple(Terminus2):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if isinstance(self._llm, RefusalAwareLiteLLM):
            self._llm.request_log_path = Path(self.logs_dir) / "request_ids.jsonl"

    @staticmethod
    def name() -> str:
        return "terminus-2-simple"

    def version(self) -> str | None:
        return "2.0.0-simple"

    def _init_llm(self, *args, **kwargs):
        llm = super()._init_llm(*args, **kwargs)
        if type(llm) is LiteLLM:
            llm.__class__ = RefusalAwareLiteLLM
        return llm

    def _get_parser(self):
        return SimpleParser()

    def _get_prompt_template_path(self) -> Path:
        return TEMPLATE

    async def _summarize(self, *args, **kwargs):
        # Context summaries are prose; do not force the command schema on them.
        previous = getattr(self._llm, "use_schema", True)
        self._llm.use_schema = False
        try:
            return await super()._summarize(*args, **kwargs)
        finally:
            self._llm.use_schema = previous

    # Same retry as stock Terminus-2, except a refusal is never retried.
    @retry(
        stop=stop_after_attempt(3),
        retry=(
            retry_if_not_exception_type((ContextLengthExceededError, ModelRefusedError))
            & retry_if_exception_type(Exception)
        ),
        reraise=True,
    )
    async def _query_llm(self, chat, prompt, original_instruction="", session=None):
        try:
            return await _stock_query_llm(self, chat, prompt, original_instruction, session)
        except ModelRefusedError as exc:
            try:
                (Path(self.logs_dir) / "refusal.json").write_text(
                    json.dumps(exc.details, indent=1)
                )
            except OSError:
                pass
            raise


class TerminusMinimal(TerminusSimple):
    """Closest to stock: the stock prompt with only `analysis`/`plan` removed and the
    task moved to the top (accepted: req_011Chi8WSk9XuxWj27mwfN67; removing the
    fields alone was refused: req_011Chi8W3PDCGYwTrMMi3aNv). Parser, schema,
    refusal stop and request-id log are the same as TerminusSimple."""

    @staticmethod
    def name() -> str:
        return "terminus-2-minimal"

    def version(self) -> str | None:
        return "2.0.0-minimal"

    def _get_prompt_template_path(self) -> Path:
        return HERE / "terminus-json-minimal.txt"

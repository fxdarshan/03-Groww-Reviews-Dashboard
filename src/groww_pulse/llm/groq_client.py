"""Groq client with the same interface as `LLMClient`, built for small free-plan limits.

Groq serves open models over one OpenAI-style endpoint, so this uses plain HTTP. What
differs from Claude:

- **Pacing.** The free plan allows few tokens a minute. Before each call the client waits
  until the request should fit, from the `x-ratelimit-*` headers of the previous reply.
- **Our own daily cap** (`DailyBudget`), checked before every request and set below Groq's.
- **Daily limits.** When Groq asks for a long wait, the client raises `LimitReached`
  instead of sleeping for hours. Finished work is already saved, so a later run continues.
- **Size.** A prompt too big for one minute's tokens can never succeed, so it fails first.
- No batches and no server-side refusal fallback.

Structured output uses strict `json_schema`, and the reply is still validated with the
Pydantic model. Errors never carry review text.
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
from pydantic import ValidationError

from groww_pulse.llm.budget import DailyBudget
from groww_pulse.llm.client import (
    Effort,
    InvalidReply,
    LimitReached,
    LLMError,
    M,
    Refused,
    Truncated,
    Usage,
    reply_error,
    schema_of,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.groq.com/openai/v1"
API_KEY_ENV = "GROQ_API_KEY"
MAX_RETRIES = 4
TIMEOUT_SECONDS = 120
LONGEST_WAIT = 120  # seconds; a longer retry-after means a daily limit, not a busy minute

# Starting assumptions for the free plan; reply headers replace the token figure.
TOKENS_PER_MINUTE = 8_000
REQUESTS_PER_MINUTE = 10
CHARS_PER_TOKEN = 3.7  # measured 3.9 on real prompts, so this slightly over-estimates
MARGIN = 200
MIN_OUTPUT = 1_000

# Always low. Reasoning shares the output allowance, and at medium it used all of it on
# real note prompts, leaving an empty reply. Code checks the result either way.
REASONING = "low"
# Most a reply may use, reasoning included: 40 classifications, or one note.
CLASSIFY_OUTPUT, NOTE_OUTPUT = 2_500, 4_000

KEY_HINT = (
    f"Set {API_KEY_ENV} in .env (create a key at https://console.groq.com/keys), or set "
    '[llm] provider = "anthropic" in config/settings.toml.'
)
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNIT = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}


def parse_duration(value: str | None) -> float:
    """`7.66s`, `2m59.56s`, `120ms` or plain seconds, in seconds. Unknown text is 0."""
    if not value:
        return 0.0
    try:
        return float(value)
    except ValueError:
        return sum(float(n) * _UNIT[unit] for n, unit in _DURATION.findall(value))


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value else None
    except ValueError:
        return None


@dataclass
class GroqClient:
    model: str
    budget: DailyBudget | None = None
    http: Any = None
    usage: Usage = field(default_factory=lambda: Usage(free=True))
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    supports_batches = False

    def __post_init__(self) -> None:
        self._limit = TOKENS_PER_MINUTE
        self._remaining = float(TOKENS_PER_MINUTE)
        self._seen_at = self.clock()
        self._last_start: float | None = None

    # --- the LLMClient interface -----------------------------------------------------------

    def check(self) -> None:
        """Fail fast on a missing or rejected key (CLS-12) or an unknown model (CLS-13)."""
        self._send("GET", f"/models/{self.model}")

    def call(
        self,
        *,
        system: str,
        user: str,
        schema: type[M],
        effort: Effort,
        max_tokens: int = 16_000,
    ) -> M:
        json_schema = schema_of(schema)
        prompt = estimate_tokens(system + user + str(json_schema)) + MARGIN
        room = self._limit - prompt
        if room < MIN_OUTPUT:
            raise LLMError(
                f"This request is about {prompt:,} tokens, too big for Groq's limit of "
                f"{self._limit:,} a minute. For classification, lower [llm] "
                "classify_batch_size. Instead of `pulse themes discover`, run `pulse themes "
                "approve --file config/themes.reference.yaml`."
            )
        output = min(CLASSIFY_OUTPUT if effort == "low" else NOTE_OUTPUT, max_tokens, room)
        if self.budget is not None:
            self.budget.require(prompt + output)
        self._pace(prompt + output)
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_completion_tokens": output,
            "reasoning_effort": REASONING,
            "include_reasoning": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True, "schema": json_schema},
            },
        }
        try:
            reply = self._send("POST", "/chat/completions", body)
        except (InvalidReply, Truncated):
            # Groq rejected its own reply and reports no usage: count the most it can be.
            if self.budget is not None:
                self.budget.spend(prompt + output)
            raise
        self._count(reply.get("usage") or {})
        return self._read(reply, schema)

    # --- helpers ---------------------------------------------------------------------------

    def _read(self, reply: dict[str, Any], schema: type[M]) -> M:
        choice = (reply.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise Refused("the model declined the request")
        if choice.get("finish_reason") == "length":
            raise Truncated("the reply hit max_completion_tokens")
        if not message.get("content"):
            raise InvalidReply("the reply had no text")
        try:
            return schema.model_validate_json(message["content"])
        except ValidationError as exc:
            raise reply_error(exc) from None

    def _count(self, usage: dict[str, Any]) -> None:
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        self.usage.add_tokens(
            self.model,
            inp=(usage.get("prompt_tokens") or 0) - cached,
            out=usage.get("completion_tokens") or 0,
            read=cached,
        )
        if self.budget is not None:
            self.budget.spend(
                (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
            )

    def _pace(self, need: int) -> None:
        """Wait until the request should fit in the per-minute limits."""
        now = self.clock()
        wait = 0.0
        if self._last_start is not None:
            wait = self._last_start + 60 / REQUESTS_PER_MINUTE - now
        per_second = self._limit / 60
        available = min(self._limit, self._remaining + (now - self._seen_at) * per_second)
        wait = max(wait, (min(need, self._limit) - available) / per_second)
        if wait > 0:
            log.info("waiting %.0fs for Groq's per-minute limit", wait)
            self.sleep(wait)
        self._last_start = self.clock()

    def _learn(self, headers: Any) -> None:
        limit = _int(headers.get("x-ratelimit-limit-tokens"))
        remaining = _int(headers.get("x-ratelimit-remaining-tokens"))
        if limit:
            self._limit = limit
        if remaining is not None:
            self._remaining, self._seen_at = float(remaining), self.clock()

    def _client(self) -> Any:
        if self.http is None:
            key = os.environ.get(API_KEY_ENV, "").strip()
            if not key:
                raise LLMError(f"No Groq API key found. {KEY_HINT}")
            self.http = httpx2.Client(
                headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT_SECONDS
            )
        return self.http

    def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        http = self._client()
        problem = ""
        for attempt in range(MAX_RETRIES + 1):
            delay = float(2**attempt)
            try:
                response = http.request(method, BASE_URL + path, json=body)
            except httpx2.HTTPError as exc:
                problem = f"couldn't reach Groq ({type(exc).__name__})"
            else:
                self._learn(response.headers)
                status = response.status_code
                if status < 400:
                    return response.json()
                if status == 429:
                    delay = max(parse_duration(response.headers.get("retry-after")), 1.0)
                    if delay > LONGEST_WAIT:
                        raise LimitReached(
                            "Groq's usage limit is reached; it resets in about "
                            f"{math.ceil(delay / 60)} minutes. Finished work is saved, so run "
                            "the same command again later."
                        )
                    problem = "Groq's rate limit (429)"
                elif status >= 500:
                    problem = f"Groq error {status}"
                else:
                    self._fail(status, response)
            if attempt < MAX_RETRIES:
                log.warning("%s; trying again in %.0fs", problem, delay)
                self.sleep(delay)
        raise LLMError(
            f"{problem[0].upper()}{problem[1:]} after {MAX_RETRIES} retries. Finished work is "
            "saved; re-run later."
        )

    def _fail(self, status: int, response: Any) -> None:
        """A request that won't succeed by retrying."""
        try:
            error = response.json().get("error") or {}
        except ValueError:
            error = {}
        code = error.get("code")
        if code == "json_validate_failed" and not error.get("failed_generation", "-"):
            raise Truncated("the model used its whole allowance before replying")
        if code == "json_validate_failed" or status == 422:
            raise InvalidReply("the model's reply didn't match the schema")
        if status in (401, 403):
            raise LLMError(f"Groq rejected the API key ({status}). {KEY_HINT}")
        if status == 404:
            raise LLMError(
                f"Groq has no model '{self.model}'. If it was retired, update [llm] model in "
                "config/settings.toml."
            )
        if status == 413:
            raise LLMError(
                "Groq says the request is too large for your plan's per-minute limit. Lower "
                "[llm] classify_batch_size or quote_candidates."
            )
        # Only the code: a message could echo part of the request.
        raise LLMError(f"Groq rejected the request ({status}, {code or 'no error code'}).")

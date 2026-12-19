"""Anthropic client wrapper: effort per stage, refusals, retries, usage (architecture §8.7).

Used when `[llm] provider = "anthropic"`; `groq_client.py` has the same interface for Groq.
Every Claude call goes through `LLMClient`:

- Structured output: each call sends `output_config.format` built from a Pydantic model
  (via `anthropic.transform_schema`), and the reply is validated with that model.
- `stop_reason` is checked before content is read: `refusal` raises `Refused` (CLS-06)
  and `max_tokens` raises `Truncated` (CLS-05). A cut-off reply is never used.
- Synchronous calls opt into server-side refusal fallbacks. Message Batches can't carry
  `fallbacks`, so callers retry refused batch items synchronously.
- The SDK retries rate limits, 5xx and connection errors (`max_retries`). Whatever is
  still failing after that becomes `LLMError`, which stops the run.
- Token usage is added up per client, so commands can report tokens and cost.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_RETRIES = 4
Effort = Literal["low", "medium", "high", "xhigh", "max"]
M = TypeVar("M", bound=BaseModel)
T = TypeVar("T")

# USD per million tokens: input, output, cache read, cache write (5-minute TTL).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
BATCH_DISCOUNT = 0.5

CREDENTIALS_HINT = (
    "Sign in with `ant auth login`, or set ANTHROPIC_API_KEY in .env or the environment."
)


class LLMError(Exception):
    """An LLM call failed in a way that should stop the run. Never carries review text."""


class LimitReached(LLMError):
    """The provider's daily limit is used up. Finished work is saved; continue later."""


class Refused(LLMError):
    """The model declined, even after the server-side fallback."""


class Truncated(LLMError):
    """The reply hit max_tokens, so it is incomplete."""


class InvalidReply(LLMError):
    """The reply had no text or didn't match the schema."""


@dataclass
class Usage:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    priced: bool = True
    free: bool = False  # on a provider's free plan: no cost to work out

    def add(self, model: str, usage: Any, *, batch: bool = False) -> None:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        read = getattr(usage, "cache_read_input_tokens", 0) or 0
        write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.add_tokens(model, inp=inp, out=out, read=read, write=write, batch=batch)

    def add_tokens(
        self, model: str, *, inp: int, out: int, read: int = 0, write: int = 0, batch: bool = False
    ) -> None:
        self.requests += 1
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read_tokens += read
        self.cache_write_tokens += write
        if self.free:
            return
        prices = PRICES.get(model)
        if prices is None:
            self.priced = False
            return
        p_in, p_out, p_read, p_write = prices
        cost = (inp * p_in + out * p_out + read * p_read + write * p_write) / 1_000_000
        self.cost_usd += cost * (BATCH_DISCOUNT if batch else 1.0)

    def summary(self) -> str:
        cost = f"about ${self.cost_usd:.2f}" if self.priced else "cost unknown for this model"
        if self.free:
            cost = "no cost on the free plan"
        return (
            f"{self.requests} request(s), {self.input_tokens:,} input + "
            f"{self.cache_read_tokens:,} cached + {self.output_tokens:,} output tokens, "
            f"{cost}"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cost_usd": round(self.cost_usd, 4) if self.priced else None,
        }


@dataclass(frozen=True)
class BatchItem:
    custom_id: str
    system: str
    user: str
    effort: Effort
    max_tokens: int = 16_000


BatchStatus = Literal["ok", "refused", "truncated", "invalid", "errored", "expired", "canceled"]


@dataclass(frozen=True)
class BatchOutcome:
    custom_id: str
    status: BatchStatus
    value: BaseModel | None = None


def schema_of(schema: type[BaseModel]) -> dict[str, Any]:
    """A strict JSON schema: no extra properties, every field required."""
    result = anthropic.transform_schema(schema.model_json_schema())
    for obj in (result, *result.get("$defs", {}).values()):
        if "properties" in obj:
            obj["required"] = list(obj["properties"])  # fields with a default too
    return result


def json_format(schema: type[BaseModel]) -> dict[str, Any]:
    """The `output_config.format` value that asks for replies matching `schema`."""
    return {"type": "json_schema", "schema": schema_of(schema)}


def reply_error(exc: ValidationError) -> InvalidReply:
    """Field names only: pydantic errors would echo values."""
    fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})[:5]
    return InvalidReply(f"the reply didn't match the schema ({', '.join(fields)})")


def _system(text: str) -> list[dict[str, Any]]:
    # The stable prefix (instructions + taxonomy) is marked for caching (§8.2).
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _text_of(message: Any) -> str:
    for block in message.content:
        if getattr(block, "type", None) == "text":
            return block.text
    raise InvalidReply("the reply had no text block")


@dataclass
class LLMClient:
    model: str
    client: Any = None
    usage: Usage = field(default_factory=Usage)
    supports_batches = True

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = anthropic.Anthropic(max_retries=MAX_RETRIES)

    # --- startup ---------------------------------------------------------------------------

    def check(self) -> None:
        """Fail fast on missing credentials (CLS-12) or an unknown model id (CLS-13)."""
        self._guard(lambda: self.client.models.retrieve(self.model))

    # --- synchronous -----------------------------------------------------------------------

    def call(
        self,
        *,
        system: str,
        user: str,
        schema: type[M],
        effort: Effort,
        max_tokens: int = 16_000,
    ) -> M:
        message = self._guard(
            lambda: self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=_system(system),
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort, "format": json_format(schema)},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        )
        self.usage.add(self.model, message.usage)
        return self._read(message, schema)

    # --- Message Batches -------------------------------------------------------------------

    def submit_batch(self, items: list[BatchItem], schema: type[BaseModel]) -> str:
        fmt = json_format(schema)
        requests = [
            {
                "custom_id": item.custom_id,
                "params": {
                    "model": self.model,
                    "max_tokens": item.max_tokens,
                    "system": _system(item.system),
                    "messages": [{"role": "user", "content": item.user}],
                    "output_config": {"effort": item.effort, "format": fmt},
                },
            }
            for item in items
        ]
        batch = self._guard(lambda: self.client.messages.batches.create(requests=requests))
        return batch.id

    def batch_status(self, batch_id: str) -> str:
        """`in_progress`, `canceling` or `ended`."""
        return self._guard(
            lambda: self.client.messages.batches.retrieve(batch_id)
        ).processing_status

    def batch_results(self, batch_id: str, schema: type[M]) -> Iterator[BatchOutcome]:
        """Results keyed by custom_id, in whatever order the API returns them (CLS-07)."""
        results = self._guard(lambda: list(self.client.messages.batches.results(batch_id)))
        for entry in results:
            kind = entry.result.type
            if kind != "succeeded":
                yield BatchOutcome(entry.custom_id, kind)
                continue
            message = entry.result.message
            self.usage.add(self.model, message.usage, batch=True)
            try:
                yield BatchOutcome(entry.custom_id, "ok", self._read(message, schema))
            except Refused:
                yield BatchOutcome(entry.custom_id, "refused")
            except Truncated:
                yield BatchOutcome(entry.custom_id, "truncated")
            except InvalidReply:
                yield BatchOutcome(entry.custom_id, "invalid")

    # --- helpers ---------------------------------------------------------------------------

    def _read(self, message: Any, schema: type[M]) -> M:
        if message.stop_reason == "refusal":
            raise Refused("the model declined the request")
        if message.stop_reason == "max_tokens":
            raise Truncated("the reply hit max_tokens")
        try:
            return schema.model_validate_json(_text_of(message))
        except ValidationError as exc:
            raise reply_error(exc) from None

    def _guard(self, fn: Callable[[], T]) -> T:
        try:
            return fn()
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise LLMError(
                f"Anthropic rejected the credentials ({exc.status_code}). {CREDENTIALS_HINT}"
            ) from None
        except anthropic.NotFoundError:
            raise LLMError(
                f"Model '{self.model}' (or the requested object) wasn't found. If the model "
                "was retired, update [llm] model in config/settings.toml."
            ) from None
        except anthropic.BadRequestError as exc:
            raise LLMError(f"Claude API rejected the request: {exc.message}") from None
        except anthropic.APIStatusError as exc:
            raise LLMError(
                f"Claude API error {exc.status_code} after {MAX_RETRIES} retries. Nothing "
                "was lost; re-run later."
            ) from None
        except (anthropic.APIConnectionError, anthropic.APITimeoutError):
            raise LLMError(
                "Couldn't reach the Claude API after retries. Check the network and re-run."
            ) from None
        except TypeError as exc:
            if "authentication" in str(exc):
                raise LLMError(f"No Anthropic credentials found. {CREDENTIALS_HINT}") from None
            raise

"""A stand-in for LLMClient with scripted replies, so tests never call the Claude API.

Classification replies come from a keyword rule over the review text, the same way a
recorded response would, and faults can be queued to exercise the guards.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from groww_pulse.analyze.classify import ClassifyResult, ReviewResult
from groww_pulse.analyze.discover import DiscoveryResult
from groww_pulse.llm.client import BatchItem, BatchOutcome, InvalidReply, Refused, Truncated, Usage

# Synthetic keyword rules: theme_id -> words that put a review in it.
KEYWORDS = {
    "kyc_onboarding": ("kyc", "verification", "account opening"),
    "money_movement": ("withdraw", "upi", "add money", "refund"),
    "app_stability": ("crash", "login", "otp", "slow"),
    "customer_support": ("support", "customer care", "agent"),
}


def parse_user(user: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in user.splitlines()[1:] if line.strip()]


def rule_reply(user: str, keywords: dict[str, tuple[str, ...]] = KEYWORDS) -> ClassifyResult:
    results = []
    for review in parse_user(user):
        text = review["text"].lower()
        theme = next(
            (tid for tid, words in keywords.items() if any(w in text for w in words)), None
        )
        rating = review["rating"]
        sentiment = "negative" if rating <= 2 else "positive" if rating >= 4 else "neutral"
        results.append(
            ReviewResult(id=review["id"], theme_id=theme, sentiment=sentiment, confidence=0.9)
        )
    return ClassifyResult(results=results)


Fault = Callable[[str, ClassifyResult], ClassifyResult]


@dataclass
class FakeLLM:
    model: str = "claude-opus-5-5"
    discovery: DiscoveryResult | None = None
    keywords: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(KEYWORDS))
    faults: list[Any] = field(default_factory=list)  # consumed one per classify call
    refuse_texts: tuple[str, ...] = ()  # any request holding one of these is refused
    usage: Usage = field(default_factory=Usage)
    calls: list[dict[str, Any]] = field(default_factory=list)
    # batches
    batches: dict[str, list[BatchItem]] = field(default_factory=dict)
    pending_polls: int = 0  # how many status checks report in_progress first
    batch_failures: dict[str, str] = field(default_factory=dict)  # custom_id -> status
    status_checks: int = 0
    checked: bool = False

    def check(self) -> None:
        self.checked = True

    def call(self, *, system, user, schema, effort, max_tokens=16_000):
        self.calls.append({"system": system, "user": user, "schema": schema, "effort": effort})
        self.usage.add(self.model, _FakeUsage())
        if schema is DiscoveryResult:
            assert self.discovery is not None, "no scripted discovery reply"
            return self.discovery
        return self._classify(user)

    def _classify(self, user: str) -> ClassifyResult:
        if any(t in user for t in self.refuse_texts):
            raise Refused("refused")
        fault = self.faults.pop(0) if self.faults else None
        if fault == "truncate":
            raise Truncated("cut off")
        if fault == "invalid":
            raise InvalidReply("bad json")
        result = rule_reply(user, self.keywords)
        return fault(user, result) if callable(fault) else result

    # --- batches ----------------------------------------------------------------------------

    def submit_batch(self, items, schema):
        batch_id = f"msgbatch_fake{len(self.batches) + 1}"
        self.batches[batch_id] = list(items)
        return batch_id

    def batch_status(self, batch_id):
        self.status_checks += 1
        if self.pending_polls:
            self.pending_polls -= 1
            return "in_progress"
        return "ended"

    def batch_results(self, batch_id, schema):
        # Reversed, so anything matching by position would break (CLS-07).
        for item in reversed(self.batches[batch_id]):
            status = self.batch_failures.get(item.custom_id)
            if status:
                yield BatchOutcome(item.custom_id, status)
                continue
            self.usage.add(self.model, _FakeUsage(), batch=True)
            yield BatchOutcome(item.custom_id, "ok", rule_reply(item.user, self.keywords))


@dataclass
class _FakeUsage:
    input_tokens: int = 1000
    output_tokens: int = 200
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


# --- fault helpers ---------------------------------------------------------------------------


def drop(short_id: str) -> Fault:
    def fault(user: str, result: ClassifyResult) -> ClassifyResult:
        return ClassifyResult(results=[r for r in result.results if r.id != short_id])

    return fault


def with_extra(extra: ReviewResult) -> Fault:
    def fault(user: str, result: ClassifyResult) -> ClassifyResult:
        return ClassifyResult(results=[*result.results, extra])

    return fault


def retheme(short_id: str, theme_id: str | None) -> Fault:
    def fault(user: str, result: ClassifyResult) -> ClassifyResult:
        return ClassifyResult(
            results=[
                r.model_copy(update={"theme_id": theme_id}) if r.id == short_id else r
                for r in result.results
            ]
        )

    return fault

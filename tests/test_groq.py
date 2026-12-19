"""The Groq client, its token budget and resumable classification. No network, no real key."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError

import groww_pulse.cli as cli
from groww_pulse.analyze.classify import ClassifyResult, classify
from groww_pulse.config import Settings
from groww_pulse.llm.budget import DailyBudget
from groww_pulse.llm.client import (
    InvalidReply,
    LimitReached,
    LLMClient,
    LLMError,
    Truncated,
)
from groww_pulse.llm.groq_client import GroqClient, parse_duration
from tests.llm_fakes import FakeLLM
from tests.test_run import project  # noqa: F401 (fixture)
from tests.test_themes_classify import (  # noqa: F401 (approved is a fixture)
    TODAY,
    approved,
    assignments,
    seed,
    settings_for,
)

MODEL = "openai/gpt-oss-120b"
REPLY = '{"results":[{"id":"r1","theme_id":null}]}'


def reply(content: str = REPLY, *, finish: str = "stop", prompt=900, out=100, cached=0, **headers):
    body = {
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": out,
            "prompt_tokens_details": {"cached_tokens": cached},
        },
    }
    names = {k.replace("_", "-"): v for k, v in headers.items()}
    return httpx2.Response(200, json=body, headers=names)


def error(status: int, code: str = "x", **headers: str) -> httpx2.Response:
    names = {k.replace("_", "-"): v for k, v in headers.items()}
    body = {"error": {"message": "echoes SECRET review text", "code": code}}
    return httpx2.Response(status, json=body, headers=names)


class Http:
    def __init__(self, *replies: Any) -> None:
        self.replies, self.sent = list(replies), []

    def request(self, method: str, url: str, json: Any = None) -> httpx2.Response:
        self.sent.append(SimpleNamespace(method=method, url=url, body=json))
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Time:
    def __init__(self) -> None:
        self.now, self.sleeps = 0.0, []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def client(*replies: Any, budget: DailyBudget | None = None) -> tuple[GroqClient, Http, Time]:
    http, t = Http(*replies), Time()
    llm = GroqClient(MODEL, budget, http=http, sleep=t.sleep, clock=lambda: t.now)
    return llm, http, t


def call(llm: GroqClient, user: str = "one review", effort: str = "low"):
    return llm.call(system="s", user=user, schema=ClassifyResult, effort=effort)


# --- requests and replies --------------------------------------------------------------------


def test_request_is_strict_json_with_small_output_and_no_reasoning_text():
    llm, http, _ = client(reply(cached=400))
    assert call(llm).results[0].id == "r1"
    body = http.sent[0].body
    fmt = body["response_format"]["json_schema"]
    assert fmt["strict"] is True and fmt["schema"]["additionalProperties"] is False
    item = fmt["schema"]["$defs"]["ReviewResult"]
    assert set(item["required"]) == set(item["properties"]) == {"id", "theme_id"}
    assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
    assert body["max_completion_tokens"] <= 2_500
    usage = llm.usage
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (500, 400, 100)
    assert usage.cost_usd == 0 and "no cost on the free plan" in usage.summary()


def test_high_effort_is_lowered_to_save_tokens():
    llm, http, _ = client(reply())
    call(llm, effort="high")
    assert http.sent[0].body["reasoning_effort"] == "low"


def test_empty_failed_generation_means_the_reply_was_cut_off():
    body = {"error": {"code": "json_validate_failed", "failed_generation": ""}}
    llm, _, _ = client(httpx2.Response(400, json=body))
    with pytest.raises(Truncated):
        call(llm)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (reply(finish="length"), Truncated),
        (reply(""), InvalidReply),
        (reply('{"oops": 1}'), InvalidReply),
        (error(400, "json_validate_failed"), InvalidReply),
        (error(401), LLMError),
        (error(404), LLMError),
        (error(413), LLMError),
        (error(400), LLMError),
    ],
)
def test_bad_replies_and_errors_never_echo_text(response, expected):
    llm, http, _ = client(response)
    with pytest.raises(expected) as exc:
        call(llm)
    assert "SECRET" not in str(exc.value) and len(http.sent) == 1


def test_CLS_12_missing_key_names_the_setting(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMError, match="GROQ_API_KEY in .env"):
        GroqClient(MODEL).check()


def test_prompt_too_big_for_a_minute_is_never_sent():
    llm, http, _ = client()
    with pytest.raises(LLMError, match="themes.reference.yaml"):
        call(llm, "x" * 30_000)
    assert http.sent == []


# --- limits ------------------------------------------------------------------------------------


def test_waits_for_the_per_minute_tokens_shown_in_the_headers():
    llm, _, t = client(
        reply(x_ratelimit_limit_tokens="8000", x_ratelimit_remaining_tokens="0"), reply()
    )
    call(llm)
    assert t.sleeps == []
    call(llm)
    assert len(t.sleeps) == 1 and 15 < t.sleeps[0] < 60


def test_never_more_than_ten_requests_a_minute():
    plenty = {"x_ratelimit_limit_tokens": "900000", "x_ratelimit_remaining_tokens": "900000"}
    llm, _, t = client(*[reply(**plenty) for _ in range(3)])
    for _ in range(3):
        call(llm)
    assert t.sleeps == [pytest.approx(6), pytest.approx(6)]


def test_short_rate_limit_waits_and_retries():
    llm, http, t = client(error(429, retry_after="7"), httpx2.ConnectError("x"), reply())
    call(llm)
    assert t.sleeps == [7, 2] and len(http.sent) == 3


def test_daily_limit_stops_instead_of_sleeping():
    llm, http, t = client(error(429, retry_after="5400"))
    with pytest.raises(LimitReached, match="about 90 minutes"):
        call(llm)
    assert t.sleeps == [] and len(http.sent) == 1


def test_server_errors_give_up_after_retries():
    llm, http, _ = client(*[error(503)] * 5)
    with pytest.raises(LLMError, match="Groq error 503 after 4 retries"):
        call(llm)
    assert len(http.sent) == 5


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("7.66s", 7.66), ("2m59.5s", 179.5), ("120ms", 0.12), ("30", 30), (None, 0), ("?", 0)],
)
def test_parse_duration(text, seconds):
    assert parse_duration(text) == pytest.approx(seconds)


# --- our own daily budget ----------------------------------------------------------------------


def test_budget_blocks_the_request_before_it_is_sent_and_resets_next_day(tmp_path):
    day = ["2026-12-19"]
    budget = DailyBudget(tmp_path / "data" / "llm_usage.json", 10_000, lambda: day[0])
    llm, http, _ = client(reply(prompt=7_000, out=500), reply(), budget=budget)
    call(llm)
    assert budget.used == 7_500
    with pytest.raises(LimitReached, match="7,500 of 10,000"):
        call(llm)
    assert len(http.sent) == 1
    day[0] = "2026-12-20"
    call(llm)
    assert budget.used == 1_000


def test_budget_counts_replies_groq_rejects_without_reporting_usage(tmp_path):
    budget = DailyBudget(tmp_path / "llm_usage.json", 50_000)
    llm, _, _ = client(error(400, "json_validate_failed"), budget=budget)
    with pytest.raises(InvalidReply):
        call(llm)
    assert budget.used > 2_500  # the whole output allowance, plus the prompt


def test_budget_holds_across_commands_and_fails_closed(tmp_path):
    path = tmp_path / "llm_usage.json"
    DailyBudget(path, 50_000).spend(40_000)
    assert DailyBudget(path, 50_000).used == 40_000
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(LimitReached):
        DailyBudget(path, 50_000).require(1)


def test_budget_setting_cannot_pass_the_free_plan():
    assert Settings().llm.daily_token_budget == 180_000
    with pytest.raises(ValidationError):
        Settings.model_validate({"llm": {"daily_token_budget": 200_001}})


# --- settings ------------------------------------------------------------------------------------


def test_groq_is_the_default_and_claude_only_when_asked(tmp_path):
    groq = Settings()
    claude = Settings.model_validate({"llm": {"provider": "anthropic"}})
    assert (groq.llm.model, groq.llm.quote_candidates) == (MODEL, 5)
    assert (claude.llm.model, claude.llm.classify_batch_size) == ("claude-opus-5-5", 50)
    llm = cli._make_llm(groq)
    assert isinstance(llm, GroqClient) and llm.budget.tokens == 180_000
    assert isinstance(cli._make_llm(claude), LLMClient)
    with pytest.raises(ValidationError, match="isn't a groq model"):
        Settings.model_validate({"llm": {"model": "claude-opus-5-5"}})


# --- classification across a limit ---------------------------------------------------------------


class Limited(FakeLLM):
    """No batches, and a limit after `allowed` classification requests."""

    allowed = 2

    def _classify(self, user: str):
        if len(self.calls) > self.allowed:
            raise LimitReached("limit reached.")
        return super()._classify(user)


def test_limit_keeps_finished_requests_newest_first_and_resumes(tmp_path, db, approved):  # noqa: F811
    rows = seed(db, 30)
    settings = settings_for(tmp_path, classify_batch_size=10, sync_threshold=0)
    llm = Limited(supports_batches=False)
    stats = classify(db, llm, settings, today=TODAY)
    assert (stats.stored, stats.left) == (20, 10) and stats.limit_reached
    assert llm.batches == {}  # never a batch, whatever sync_threshold says
    done = assignments(db)
    dates = {r.review_key: r.review_date for r in rows[:30]}  # the eligible ones
    assert min(dates[k] for k in done) >= max(d for k, d in dates.items() if k not in done)

    again = FakeLLM(supports_batches=False)
    stats = classify(db, again, settings, today=TODAY)
    assert (stats.pending, stats.left) == (10, 0) and len(again.calls) == 1


def test_run_stops_with_try_later_at_the_limit_then_finishes(project):  # noqa: F811
    with (project.config / "settings.toml").open("a", encoding="utf-8") as fh:
        fh.write("[llm]\nclassify_batch_size = 20\n")
    project.make_llm = lambda: Limited(supports_batches=False)
    result = project.run()
    assert result.exit_code == cli.TRY_LATER, result.output
    assert "not finished at classify" in result.output and project.stub.calls == []
    project.make_llm = FakeLLM
    assert project.run().exit_code == 0


def test_run_classifies_only_the_weeks_the_pulse_uses(project):  # noqa: F811
    path = project.root / "imports" / "reviews.csv"
    header, *lines = path.read_text(encoding="utf-8").splitlines()
    old = (project.week.start - timedelta(weeks=6)).isoformat()
    extra = [",".join([f"old-{i}", *lines[i].split(",")[1:4], old, "5.12.3"]) for i in range(9)]
    path.write_text("\n".join([header, *lines, *extra]), encoding="utf-8")
    assert project.run().exit_code == 0
    end = next(e for e in project.log() if e["stage"] == "classify" and e["event"] == "end")
    assert end["sent"] == 124
    assert json.loads(json.dumps(end))["status"] == "ok"

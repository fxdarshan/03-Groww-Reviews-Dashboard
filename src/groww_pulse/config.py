"""Load and validate config/settings.toml, config/themes.yaml and config/mcp.toml.

Committed `*.example.*` files show the expected shape. The real settings.toml and
mcp.toml are git-ignored because they can hold a personal email alias and local
MCP server paths. Google credentials never live here: they stay in the MCP servers.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

CONFIG_DIR = Path("config")

REQUIRED_OPERATIONS = ("docs.create", "docs.update", "gmail.create_draft")
OPTIONAL_OPERATIONS = ("docs.search",)


class ConfigError(Exception):
    """A config file is missing or invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- settings.toml -----------------------------------------------------------------------


class AppSettings(_Strict):
    play_package_id: str = "com.nextbillion.groww"
    locale: str = "en_IN"
    country: str = "in"


def _check_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone '{name}'") from exc
    return name


TimeZoneName = Annotated[str, AfterValidator(_check_timezone)]


class WindowSettings(_Strict):
    corpus_weeks: int = Field(12, ge=8, le=12)
    timezone: TimeZoneName = "Asia/Kolkata"
    min_weekly_reviews: int = Field(30, ge=1)


class ColumnMapping(_Strict):
    """Maps our field names to the column names in the export file."""

    rating: str = "rating"
    text: str = "text"
    date: str = "date"
    title: str | None = "title"
    app_version: str | None = "app_version"
    review_id: str | None = "review_id"
    app_id: str | None = None


class PlayPublicSettings(_Strict):
    """The public Play Store listing reader (architecture §5.2, Decision 1)."""

    max_reviews: int = Field(30_000, ge=1)  # safety cap per run (edge case ING-28)
    page_size: int = Field(200, ge=10, le=500)
    request_delay_seconds: float = Field(1.0, ge=0.5)  # pause between pages


class IngestSettings(_Strict):
    # "file" reads exports from imports_dir; "play_public" reads the public listing.
    source: Literal["file", "play_public"] = "file"
    imports_dir: Path = Path("data/imports/play")
    date_format: str | None = None  # None means ISO 8601 only (edge case ING-08)
    source_timezone: TimeZoneName = "UTC"  # for timestamps with no offset (edge case ING-09)
    columns: ColumnMapping = ColumnMapping()
    play_public: PlayPublicSettings = PlayPublicSettings()


# Per provider: model, reviews per classification request, quote candidates per theme and
# reviews sampled for theme discovery.
# Groq's are small because its free plan allows only a few thousand tokens a minute.
LLM_DEFAULTS: dict[str, dict[str, Any]] = {
    "groq": {
        "model": "openai/gpt-oss-120b",
        "classify_batch_size": 40,
        "quote_candidates": 5,
        "discover_sample_size": 60,
    },
    "anthropic": {
        "model": "claude-opus-5-5",
        "classify_batch_size": 50,
        "quote_candidates": 8,
        "discover_sample_size": 400,
    },
}


class LLMSettings(_Strict):
    provider: Literal["groq", "anthropic"] = "groq"
    model: str = ""  # empty means the provider's default, filled in below
    max_reviews_per_run: int = Field(5000, ge=1)  # pulse classify cap (ING-24)
    discover_sample_size: int = Field(60, ge=50, le=2000)
    classify_batch_size: int = Field(40, ge=5, le=100)  # reviews per request
    # groq only: our own cap per UTC day, never above the free plan's 200,000
    daily_token_budget: int = Field(180_000, ge=10_000, le=200_000)
    quote_candidates: int = Field(5, ge=3, le=8)  # per top theme, sent to the note writer
    sync_threshold: int = Field(200, ge=0)  # below this, no Message Batch
    batch_wait_minutes: int = Field(60, ge=0)  # then exit; the next run resumes (CLS-08)

    @model_validator(mode="before")
    @classmethod
    def _provider_defaults(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        defaults = LLM_DEFAULTS.get(data.get("provider", "groq"), {})
        return {**defaults, **{k: v for k, v in data.items() if v != ""}}

    @model_validator(mode="after")
    def _model_matches_provider(self) -> LLMSettings:
        if self.model.startswith("claude") != (self.provider == "anthropic"):
            raise ValueError(
                f"model '{self.model}' isn't a {self.provider} model. Set provider to match, or "
                "remove model to use the provider's default."
            )
        return self


Language = Literal["en", "hi", "hinglish", "unknown"]


class AnalysisSettings(_Strict):
    """Which stored reviews themes and classification look at (architecture §8.0)."""

    min_words: int = Field(9, ge=1)  # "more than 8 words"
    languages: list[Language] = Field(default_factory=lambda: ["en"], min_length=1)
    min_latin_share: float = Field(0.9, ge=0, le=1)  # of letters, for "en" reviews


class PathSettings(_Strict):
    data_dir: Path = Path("data")
    out_dir: Path = Path("out")
    db_path: Path = Path("data/pulse.db")


class PublishSettings(_Strict):
    draft_recipient: str = Field(min_length=3, pattern=r"^[^@\s]+@[^@\s]+$")
    drive_folder_id: str | None = None
    index_doc: bool = False  # keep one doc linking to every week's pulse
    site_repo: str | None = Field(default=None, min_length=1)  # repo that hosts the web page


class Settings(_Strict):
    app: AppSettings = AppSettings()
    window: WindowSettings = WindowSettings()
    ingest: IngestSettings = IngestSettings()
    llm: LLMSettings = LLMSettings()
    analysis: AnalysisSettings = AnalysisSettings()
    paths: PathSettings = PathSettings()
    # Optional until Phase 4: ingest and compose don't need a recipient. The publish
    # pre-flight (architecture §10.1, G12) requires it.
    publish: PublishSettings | None = None


# --- themes.yaml ---------------------------------------------------------------------------


def _not_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


NonBlank = Annotated[str, AfterValidator(_not_blank)]


class Theme(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    name: NonBlank
    description: NonBlank
    inclusion_rules: list[NonBlank] = []


class Taxonomy(_Strict):
    """An approved taxonomy: 3-5 themes with unique ids (architecture §8.1, G5).

    A discovery proposal has no version yet; `pulse themes approve` assigns one.
    """

    taxonomy_ver: int | None = Field(default=None, ge=1)
    themes: list[Theme] = Field(min_length=3, max_length=5)

    @field_validator("themes")
    @classmethod
    def _unique_ids(cls, themes: list[Theme]) -> list[Theme]:
        ids = [t.id for t in themes]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate theme ids: {', '.join(duplicates)}")
        return themes


# --- mcp.toml ------------------------------------------------------------------------------


class McpServer(_Strict):
    transport: Literal["stdio", "http"]
    command: str | None = None
    args: list[str] = []
    url: str | None = None
    # http only: the NAME of the environment variable (usually set in .env) that holds the
    # server's bearer token. The token itself never goes in mcp.toml.
    bearer_token_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    # http only: connect and connect-read timeout; a free Render service can take about a
    # minute to wake up.
    timeout_seconds: float = Field(default=120, gt=0, le=600)

    @model_validator(mode="after")
    def _transport_fields(self) -> McpServer:
        if self.transport == "stdio" and not self.command:
            raise ValueError("stdio servers need a 'command'")
        if self.transport == "http" and not self.url:
            raise ValueError("http servers need a 'url'")
        if self.transport == "stdio" and self.bearer_token_env:
            raise ValueError("bearer_token_env only applies to http servers")
        if self.url and self.bearer_token_env and not self.url.startswith("https://"):
            host = self.url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
            if host not in ("localhost", "127.0.0.1", "[::1]"):
                raise ValueError("a bearer token must only be sent over https (or to localhost)")
        return self


# Values the publisher can put into a tool's arguments (architecture §10.1). An argument
# template is either one of these placeholders, verbatim, or a literal string.
PLACEHOLDERS = (
    "$title",  # Groww Review Pulse — 2026-W48 (doc title and email subject)
    "$markdown",  # the validated pulse.md
    "$html",  # the HTML email body: week, counts and doc link
    "$text",  # the same email body as plain text
    "$doc_id",
    "$doc_url",
    "$to",  # [publish] draft_recipient
    "$folder_id",  # [publish] drive_folder_id; the argument is left out when unset
)


class ToolBinding(_Strict):
    server: str
    tool: str = Field(min_length=1)
    # Server argument name -> placeholder or literal. Empty: the publisher's defaults.
    args: dict[str, str] = {}
    # Our result field (doc_id, doc_url, draft_id) -> dotted path in the tool's JSON result.
    # Empty: common names are tried (documentId, id, url, draftId, ...).
    result: dict[str, str] = {}

    @model_validator(mode="after")
    def _known_placeholders(self) -> ToolBinding:
        bad = sorted(v for v in self.args.values() if v.startswith("$") and v not in PLACEHOLDERS)
        if bad:
            raise ValueError(
                f"unknown placeholders {', '.join(bad)}; use one of {', '.join(PLACEHOLDERS)}"
            )
        return self


class McpConfig(_Strict):
    """Maps our logical operations to real MCP tool names (architecture §10.1)."""

    servers: dict[str, McpServer]
    tools: dict[str, ToolBinding]

    @model_validator(mode="after")
    def _check_mapping(self) -> McpConfig:
        missing = [op for op in REQUIRED_OPERATIONS if op not in self.tools]
        if missing:
            raise ValueError(f"missing tool mappings: {', '.join(missing)}")
        known = set(REQUIRED_OPERATIONS) | set(OPTIONAL_OPERATIONS)
        unknown = sorted(set(self.tools) - known)
        if unknown:
            raise ValueError(f"unknown operations: {', '.join(unknown)}")
        for op, binding in self.tools.items():
            if binding.server not in self.servers:
                raise ValueError(f"{op} uses unknown server '{binding.server}'")
            # Draft only: never map an operation to a send-type tool (edge case PUB-06).
            if "send" in binding.tool.lower():
                raise ValueError(f"{op} maps to '{binding.tool}', which looks like a send tool")
        return self


# --- loaders -------------------------------------------------------------------------------


def _read(path: Path, missing_hint: str) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"{path} not found. {missing_hint}")
    try:
        if path.suffix == ".toml":
            with path.open("rb") as f:
                return tomllib.load(f)
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (tomllib.TOMLDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path} could not be parsed: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def _validate[M: BaseModel](model: type[M], data: dict[str, Any], path: Path) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path} is invalid:\n{exc}") from exc


def load_settings(path: Path = CONFIG_DIR / "settings.toml") -> Settings:
    data = _read(path, "Copy config/settings.example.toml to it and fill it in.")
    return _validate(Settings, data, path)


def load_taxonomy(path: Path = CONFIG_DIR / "themes.yaml") -> Taxonomy:
    data = _read(
        path, "No approved taxonomy yet: run `pulse themes discover`, then `pulse themes approve`."
    )
    return _validate(Taxonomy, data, path)


def load_mcp_config(path: Path = CONFIG_DIR / "mcp.toml") -> McpConfig:
    data = _read(path, "Copy config/mcp.example.toml to it and set your MCP servers.")
    return _validate(McpConfig, data, path)

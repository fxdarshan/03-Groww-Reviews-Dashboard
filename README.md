# Groww Weekly Review Pulse

Turns public Groww **Play Store** reviews into a one-page weekly pulse: the top 3 themes, 3 verbatim user quotes and 3 action ideas, in 250 words or fewer. The pulse goes to a **Google Doc**, with a **Gmail draft** pointing to it, both created through MCP servers.

> **Status:** Phases 0 and 1 are built: `pulse ingest` and `pulse audit` work. The other commands print "not implemented yet" until their phase lands. See the [implementation plan](Docs/implementation-plan.md).

## Docs

| Doc | What it covers |
| --- | --- |
| [Problem statement](Docs/problem-statement.md) | The brief: what to build and the rules |
| [Architecture](Docs/architecture.md) | How it's built: components, data model, privacy, MCP publishing |
| [Implementation plan](Docs/implementation-plan.md) | Phases, tasks and exit criteria |
| [Edge cases](Docs/edge-cases.md) | Corner cases and the expected behaviour for each |

## Setup

Needs Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
```

Then create your local config (these copies are git-ignored):

1. Copy `config/settings.example.toml` to `config/settings.toml` and set `draft_recipient`.
2. Copy `config/mcp.example.toml` to `config/mcp.toml` and point it at your Google Docs and Gmail MCP servers (from Phase 4).
3. Copy `.env.example` to `.env` and set `PULSE_SALT` to a long random string. Never change it afterwards.
4. Anthropic credentials come from `ANTHROPIC_API_KEY` or an `ant auth login` profile.

## Commands

| Command | What it does | Phase |
| --- | --- | --- |
| `pulse ingest [--since] [--until]` | Import the Play Store export from `data/imports/play/`, strip PII, store in SQLite | 1 ✅ |
| `pulse audit` | Check the database and `out/` for PII, and test fixtures for the synthetic marker | 1 ✅ |
| `pulse themes discover \| approve \| show` | Propose, approve and show the 3–5 themes | 2 |
| `pulse classify [--allow-large]` | Assign new reviews to themes | 2 |
| `pulse compose --week 2026-W48` | Rank, pick quotes, write and validate the note | 3 |
| `pulse publish --week 2026-W48 [--dry-run]` | Google Doc and Gmail draft through MCP | 4 |
| `pulse run [--until validate]` | The whole pipeline for one week | 5 |

Run any of them with `uv run pulse ...`. Global options: `--config-dir` (default `config`) and `-v` for progress logs.

### Importing reviews

Put the Play Store export (CSV, JSON or JSON Lines) in `data/imports/play/`, then map its column names under `[ingest.columns]` in `config/settings.toml`. Only the mapped columns are read; author names, avatars and developer replies are never touched. Dates without a time zone are read as `ingest.source_timezone` and stored as IST dates.

```
uv run pulse ingest
uv run pulse audit
```

`pulse ingest` prints counts only (read, kept, redacted, skipped by reason), never review text. Re-running it is safe.

### Test data

`tests/fixtures/play_reviews_synthetic.csv` is invented data with planted fake PII. Regenerate it with `uv run python scripts/make_synthetic_fixtures.py`. Every CSV fixture must start with `# SYNTHETIC`, and CI runs `pulse audit` to enforce it.

## Development

```
uv run ruff check
uv run ruff format --check
uv run pytest
```

Tests never call the Claude API or real MCP servers, so they need no secrets.

## Ground rules

- Public review exports only. Real review files live in `data/` (git-ignored) and are never committed. Test fixtures are synthetic.
- No reviewer PII in any output, log or commit.
- Google auth lives in the MCP servers, never in this repo.
- The pipeline creates Gmail **drafts** only. It never sends.

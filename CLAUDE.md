# Groww Reviews Dashboard — Project Context

The full brief is in [Docs/problem-statement.md](Docs/problem-statement.md) and is imported below. It is the source of truth for scope; read it before designing or changing anything.

@Docs/problem-statement.md

The technical design (components, data model, LLM stages, MCP publishing, privacy layers, open decisions) is in [Docs/architecture.md](Docs/architecture.md). Read it before implementing a component, and keep it updated when the design changes.

The phase-by-phase build order, exit criteria and decision gates are in [Docs/implementation-plan.md](Docs/implementation-plan.md). Work one phase at a time, and update its Status column when a phase starts or finishes.

Corner cases and the expected behaviour for each are in [Docs/edge-cases.md](Docs/edge-cases.md). When building a module, cover its cases with tests named after their IDs (for example `test_ING_03_...`). When in doubt, fail closed.

## What this project is

A pipeline that turns public app-store reviews of **Groww** (Play Store id `com.nextbillion.groww`; App Store reviews are out of scope for now) into a **weekly one-page pulse** for Product/Growth, Support and Leadership, published to **Google Docs** with a **Gmail draft** pointing to it.

Pipeline: import reviews (last 8–12 weeks) → cluster into ≤5 themes → write the weekly note → create/update the Google Doc → create a Gmail draft to self/alias.

## Hard rules (check every change against these)

- **Public reviews only.** Use public review exports; no scraping behind store logins, no ToS-violating automation.
- **≤ 5 themes** in clustering; the pulse shows the **top 3**.
- **Pulse content:** top 3 themes, exactly 3 **verbatim** user quotes (never paraphrased or invented), 3 concrete action ideas grounded in the themes.
- **≤ 250 words** for the note; keep it scannable.
- **No PII anywhere** — no usernames, emails, device IDs or other reviewer identifiers in data files, docs, emails, logs or commits. Strip these at import time.
- **MCP-first integrations.** Google Docs and Gmail go through MCP servers/connectors, not a hand-built OAuth + REST client.
- **Draft, don't send.** The Gmail step creates a draft only.

## Repo layout

- `Docs/` — project documents (`problem-statement.md`, `architecture.md`, `implementation-plan.md`, `edge-cases.md`).
- `src/groww_pulse/` — the Python package (`pulse` CLI). Modules follow architecture §4.
- `config/` — committed `*.example.*` files; the real `settings.toml` and `mcp.toml` are git-ignored.
- `tests/` — pytest suite. Never calls real APIs; fixtures are synthetic only.
- `data/`, `out/`, `.env` — git-ignored: review data, outputs and secrets.
- `graft/` — local tool cache, git-ignored; don't commit it.
- `google-workspace-mcp/` — a separate POC (Gmail send + Docs append MCP server) with its own brief, venv, tests and README. The Groww rules above do not apply to it, the Groww pipeline does not import it, and the root ruff config excludes it.

## Commands

- Install: `uv sync`
- Lint and format: `uv run ruff check` and `uv run ruff format --check`
- Tests: `uv run pytest`
- CLI: `uv run pulse --help`
- Fetch real reviews: `uv run pulse ingest --source play_public` (public Play listing, about 90 s for 12 weeks)
- Weekly run: `uv run pulse run` (`--until validate` publishes nothing); schedule with `scripts/schedule_weekly.ps1`
- Privacy audit: `uv run pulse audit`
- Regenerate test data: `uv run python scripts/make_synthetic_fixtures.py`
- `uv add` can fail on Windows with "Access is denied" in `.venv`; edit `pyproject.toml`, then `uv lock` and `uv sync`.

## Repository

GitHub: https://github.com/fxdarshan/03-Groww-Reviews-Dashboard (branch `main`).

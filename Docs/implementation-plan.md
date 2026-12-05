# Implementation Plan — Groww Weekly Review Pulse

> Built from [problem-statement.md](problem-statement.md) (what) and [architecture.md](architecture.md) (how). This file covers **in what order, and how we know each step is done**. If this plan and the architecture disagree, fix the architecture first, then this plan.

**Status:** Draft v1 · **Last updated:** 2026-11-30 · **Scope:** Play Store reviews only (App Store deferred)

---

## Phase overview

| Phase | Name | Milestone | Rough effort* | Status |
| --- | --- | --- | --- | --- |
| 0 | Project setup | — | 1 day | Done |
| 1 | Ingest, privacy and store | M1 | 3 days | Done (2026-12-05): 10,761 real reviews over 12 weeks, audit clean |
| 2 | Themes and classification | M2 | 4 days | Built and tested offline (2026-12-05); the real run waits on Anthropic credentials and theme approval |
| 3 | Rank, quotes, compose and validate | M3 | 4 days | Not started |
| 4 | Publish through MCP | M4 | 3 days | Not started |
| 5 | Schedule and hardening | M5 | 2 days | Not started |
| 6 | Later (optional) | — | — | Not planned for v1 |

\* Effort assumes one developer working with Claude Code. These are planning estimates, not commitments: about 3 weeks of focused work for v1.

Each phase ends with a **working, tested slice**, and a phase isn't started until the one before it meets its exit criteria. Update the Status column as work progresses.

```mermaid
flowchart LR
    P0[0. Setup] --> P1[1. Ingest + privacy] --> P2[2. Themes + classify] --> P3[3. Compose + validate] --> P4[4. Publish via MCP] --> P5[5. Schedule + harden]
    D1{{Decision 1: Play data source}} -.needed by.-> P1
    D3{{Decision 3: MCP servers}} -.needed by.-> P4
    D5{{Decision 5: draft recipient}} -.needed by.-> P4
```

---

## Decisions to settle, and when

These come from architecture §15. Each one has a phase that can't start, or can't finish, until it's settled.

| # | Decision | Needed before | Proposed default |
| --- | --- | --- | --- |
| 2 | Implementation language | Phase 0 | Python 3.12 |
| 1 | How to get Play Store reviews without owner access | Phase 1 (real data) | **Settled 2026-12-05:** the `play_public` listing reader (architecture §5.2); `file_import` stays available |
| 6 | Hindi and Hinglish handling | Phase 2 | **Settled 2026-12-05:** analyse English reviews with more than 8 words only (architecture §8.0) |
| 3 | Which Google Docs and Gmail MCP servers, Mode A or B | Phase 4 | Mode A for the demo, Mode B for scheduled runs |
| 4 | One doc per week or one living doc | Phase 4 | One doc per week |
| 5 | Draft recipient alias | Phase 4 | Personal alias in `settings.toml`, not committed if personal |
| 7 | When to add App Store reviews | After Phase 5 | Deferred |

Phase 1 can start on **synthetic fixtures** before Decision 1 is settled. Only its exit criteria need real data.

---

## Phase 0 — Project setup

**Goal:** an empty but runnable project, so every later phase only adds features.

### Tasks

1. Create `pyproject.toml` (Python 3.12) with dependencies `anthropic`, `mcp`, `pydantic`, `typer`, and dev dependencies `pytest` and `ruff`.
2. Create the `src/groww_pulse/` package layout from architecture §4, with empty modules.
3. In `cli.py`, add stub commands `ingest`, `themes`, `classify`, `compose`, `publish` and `run` that print "not implemented".
4. In `config.py`, add loaders for `config/settings.toml`, `config/themes.yaml` and `config/mcp.toml`, plus committed example files with placeholder values.
5. Add a `.env.example` listing `PULSE_SALT` and noting that Anthropic credentials come from `ANTHROPIC_API_KEY` or `ant auth login`.
6. Add `.env`, `data/` and `out/` to `.gitignore`, next to `graft/`.
7. Add a GitHub Actions workflow that runs `ruff` and `pytest` on push. It needs no secrets, because tests never call real APIs.
8. Add a short `README.md` covering setup, the commands, and a link to the Docs folder.

### Exit criteria

- `pulse --help` lists every command.
- `pytest` passes (smoke test) and CI is green on `main`.
- `git status` after a local run shows no files from `data/`, `out/` or `.env`.

---

## Phase 1 — Ingest, privacy and store (M1)

**Goal:** 12 weeks of Play Store reviews in SQLite, with PII removed before anything touches disk.

### Tasks

1. **Models** (`store/models.py`): `RawReview` (in memory only) and `Review`, `Theme`, `Assignment` and `Run` as Pydantic models.
2. **Database** (`store/db.py`): the schema from architecture §7 (including `text_hash`, `meta` and `jobs`), a versioned migration using `PRAGMA user_version` with a backup before each migration, and upsert by `review_key`. When an upsert changes `text_hash`, delete that review's assignments.
2a. **Salt guard:** save the salt fingerprint to `meta` on first ingest, and refuse to run when the salt is missing or doesn't match.
3. **Field allowlist** (`privacy/allowlist.py`): turn `RawReview` into a dict with only the allowlisted fields. Unknown or identity columns are dropped.
4. **Text scrub** (`privacy/scrub.py`): the regex patterns from architecture §6, applied to `title` and `text`. Set `was_redacted` when anything is redacted. Expose a `lint(text) -> list[Hit]` function for reuse in Phase 3.
5. **File import adapter** (`ingest/file_import.py`):
   - Read CSV or JSON from `data/imports/play/`, with a configurable column mapping.
   - Parse dates into `Asia/Kolkata` dates and filter to the `--since/--until` window.
   - Compute `review_key = sha256(store + source_review_id + SALT)`. If the export has no id, hash a stable fingerprint of date, rating and text instead.
   - Light language tagging: `en`, `hi` or `hinglish` (a simple heuristic is enough for v1).
6. **`pulse ingest`:** wire the adapter → allowlist → scrub → upsert chain, and print counts only (read, kept, redacted, inserted, updated).
7. **`pulse audit`:** run the PII lint over every row in the database and every file in `out/`. Exit non-zero on any hit. Later phases reuse this command.
8. **Synthetic fixtures** (`tests/fixtures/play_reviews_synthetic.csv`): about 200 made-up reviews covering the five seed themes, mixed ratings, some Hinglish, and planted fake PII (fake emails, UPI IDs, phone numbers, PAN and Aadhaar-shaped strings).
9. **Real data:** following Decision 1, place a public Play Store export covering 12 weeks in `data/imports/play/`. This folder is git-ignored.
10. **Public listing reader** (`ingest/play_public.py`, added under Decision 1): set `[ingest] source = "play_public"`, or run `pulse ingest --source play_public`, to read the public, logged-out listing instead of an export. It fails closed on network and format errors, never reads identity fields, and keeps TLS verification on (architecture §5.2).

**Result (2026-12-05).** The first real run fetched 10,800 reviews in 54 pages (about 90 seconds). It stored 10,761 reviews dated 13 Sep to 5 Dec 2026. 39 were outside the window, and 11 had text redacted. `pulse audit` found no PII, and a second run reported all 10,761 rows unchanged.

- **Volume:** about 760 to 1,050 reviews in each full week (W38 to W48). W37 and W49 are partial weeks at the edges of the window.
- **Ratings:** 78% are 5★ and 10% are 1★.
- **Language:** 94% English, about 3% Hinglish, about 1% Hindi, and 3% unknown (mostly emoji).
- **Text length:** the median review is only 9 characters long ("Good app"). Phase 3 quote selection needs a minimum length, and Phase 2 should expect many reviews to have no theme.

### Tests

- A table-driven test for each redaction pattern, including false-positive cases: "₹5000", "2 days", "Rs 10,000", version strings like "5.12.3".
- Allowlist test: an author or username column never reaches the database.
- Idempotency test: running `ingest` twice on the same file gives the same row count and the same keys.
- Log test: captured logs contain no review text.

### Exit criteria (M1)

- 12 weeks of real Play Store reviews in `data/pulse.db`.
- `pulse audit` reports zero PII hits in the database.
- All Phase 1 tests are green, and re-running ingest is idempotent.

---

## Phase 2 — Themes and classification (M2)

**Goal:** a human-approved taxonomy of at most 5 themes, with every review in the window assigned to a theme or left unassigned.

**Scope decision (2026-12-05):** Phase 2 works on the **analysis corpus** only: English reviews with more than 8 words (architecture §8.0). On the current data that's 1,387 of 10,761 reviews. Shorter, emoji-only, Hindi and Hinglish reviews stay stored but aren't themed. "Every review" and the 80% target below refer to this corpus.

### Tasks

1. **LLM client** (`llm/client.py`):
   - Use the `anthropic` SDK with model `claude-opus-5-5`.
   - Set effort explicitly for each call.
   - Use structured outputs through `client.messages.parse()` with Pydantic schemas.
   - Check `stop_reason` before reading content, and enable server-side refusal fallbacks.
   - Retry on rate limits and 5xx, and fail fast on 4xx.
   - Record usage (tokens) for each call.
2. **Prompts** (`llm/prompts/`): `discover-v1` and `classify-v1`, each with a version string.
3. **Theme discovery** (`analyze/discover.py`, `pulse themes discover`):
   - Draw a stratified sample of about 400 reviews, balanced by star rating.
   - Use effort `high`, with a schema capped at `maxItems: 5`.
   - Write the result to `config/themes.proposed.yaml`.
4. **Human gate** (`pulse themes approve` and `pulse themes show`): a person edits the proposal. `approve` validates it (3–5 themes, unique ids, non-empty descriptions), writes `config/themes.yaml`, and inserts the themes with a new `taxonomy_ver`.
5. **Classification** (`analyze/classify.py`, `pulse classify`):
   - Process only reviews with no assignment for the current `taxonomy_ver`.
   - Under about 200 reviews, use synchronous calls. Otherwise use the **Message Batches API**, about 50 reviews per request.
   - Keep the system prompt and taxonomy as a stable cached prefix.
   - Guards: unknown `theme_id` becomes `null`, stray `review_key` values are dropped, and results are matched by `custom_id`.
   - Save each batch to the `jobs` table (architecture §7) before waiting on it, so a crashed run can resume.
   - Stop before any LLM call when more than `max_reviews_per_run` reviews need classifying, unless `--allow-large` is passed.
   - Warn when more than 20% of the reporting week is unassigned.
6. **Eval set** (`tests/eval/classify_labeled.csv`, `pulse eval classify`): about 100 synthetic or hand-labeled scrubbed reviews. The command reports accuracy, unassigned rate and a per-theme confusion table.

### Tests

- Unit tests use **recorded** LLM responses, so CI never calls the API.
- Guard tests: an invented theme id, a missing key, and results returned out of order.
- `approve` rejects a taxonomy with 2 or 6 themes, or with duplicate ids.

### Exit criteria (M2)

- `config/themes.yaml` is approved, with 3–5 themes.
- At least 80% of reviews in the 12-week window are assigned.
- The eval baseline is recorded in `Docs/` or the README (accuracy, unassigned rate). Aim for at least 85% agreement on the labeled set, then tune prompts if it's lower.
- Re-running `pulse classify` makes no new LLM calls for reviews that are already assigned.
- The token cost of a full classification run is recorded.

---

## Phase 3 — Rank, quotes, compose and validate (M3)

**Goal:** a validated one-page pulse for a real week, written to `out/<week>/`. Nothing is published yet.

### Tasks

1. **Ranking** (`analyze/rank.py`): for each theme, compute `count_W`, `share_W`, `avg_rating_W`, `negative_share_W`, `delta_wow` and a 4-week trend. Pick the top 3 by count, breaking ties by lower average rating and then by `theme_id`. Apply the not-enough-data fallbacks from architecture §8.3 (2 weeks, then 4 weeks, then fail with "insufficient data") and flag any widened window.
2. **Quote candidates** (`compose/quotes.py`): up to 8 for each top theme, using the rules in architecture §8.4 (40–300 characters, unredacted first, English or Hinglish, no near-duplicates, no personal names, profanity or instruction-like text, a spread of ratings), plus the relaxation order when fewer than 3 qualify.
3. **Composition** (`compose/note.py`, prompt `compose-v1`): effort `high`, with a structured output of 3 themes, 3 quotes (`review_key` plus `excerpt`) and 3 actions (each with a `theme_id`).
4. **Renderer:** code fills the fixed template from architecture §9 and writes `pulse.md` and `pulse.html`. Counts, ratings, arrows and attributions come from data, never from the model. Quotes are printed from the stored review span, not the model's string, and all model text is escaped.
5. **Validators** (`compose/validate.py`):
   - Structure: exactly 3 of each, themes in the top 3, and each action tied to one of them.
   - Verbatim: after NFC, whitespace and quote-character normalization, the excerpt is a substring of the stored text on word boundaries.
   - Attribution: store and rating only.
   - Word count: 250 or fewer, counting whitespace-separated tokens of the rendered body. Symbol-only tokens and the title line don't count.
   - Model text: no digits or `%`, English only, and no likely personal names.
   - PII lint, reusing the Phase 1 `lint`.
6. **Retry loop:** if a validator fails, send the specific errors back to the model, up to 2 retries. After that, mark the run `failed` and keep the draft in `out/` for inspection.
7. **Commands:** `pulse compose --week` writes `pulse.md`, `pulse.html` and `manifest.json`, and adds a row to `runs`. `pulse run --until validate` chains ingest, classify and compose.

### Tests

- Validators: crafted pass and fail cases, including a paraphrased quote that must fail, a 251-word note that must fail, and a planted email address that must fail.
- Ranking: fixtures with known counts, tie-break cases and the small-week fallback.
- Renderer: a golden-file test on a fixed JSON input.
- End to end: `pulse run --until validate --dry-run` on synthetic fixtures produces a valid pulse with no network calls (recorded LLM responses).

### Human quality check

Review the first **2–3 real pulses** against this rubric before moving on:

- Do the themes match what the raw reviews say?
- Are the quotes representative rather than cherry-picked?
- Are the actions concrete, and something Product or Support could act on this sprint?

Tune the `compose` prompt and bump its version if not.

### Exit criteria (M3)

- A valid pulse of 250 words or fewer for a real recent week, with all validators green.
- `pulse audit` is clean over `out/`.
- The human quality check passes.

---

## Phase 4 — Publish through MCP (M4)

**Goal:** the validated pulse becomes a Google Doc and a Gmail draft, created through MCP servers only.

### Tasks

1. **Choose and connect MCP servers** (Decision 3). Set up Google auth **inside the servers' own config**, outside this repo. Document the setup steps in `README.md`, with no secrets.
2. **Tool mapping** (`config/mcp.toml`): map our logical operations `docs.create`, `docs.update` and `gmail.create_draft` to the server's real tool names and argument shapes.
3. **MCP client** (`publish/mcp_client.py`):
   - Connect over stdio or streamable HTTP.
   - At startup, call `list_tools` and **fail fast** if a mapped tool is missing.
   - Refuse to call any tool that isn't in the mapping.
   - Reject any mapping that points at a send-type tool.
4. **Docs publisher** (`publish/docs.py`): create the week's doc (`Groww Review Pulse — <week>`), or update it if the manifest already has a `doc_id`. Save the `doc_id` and URL to the manifest.
5. **Gmail publisher** (`publish/gmail.py`): create a draft to the configured alias, with the subject from architecture §10.3 and a body containing the full note plus the doc link. Skip it if the manifest already has a `draft_id`, unless `--force-new-draft` is passed. The publisher has **no send code path**.
6. **`pulse publish --week [--dry-run]`:** run the pre-flight check first (settings, recipient, tool mapping, PII lint on the doc and email bodies). Then publish in order: the doc first (searching by exact title before creating, when the server has a search tool), then the draft.
7. **Mode A runbook** (README section): how to run `pulse run --until validate` and then have Claude Code publish `out/<week>/pulse.md` with its own connected Docs and Gmail connectors.

### Tests

- A stub MCP server, built with the `mcp` SDK, that records tool calls. Assert that:
  - the first publish creates a doc and a draft
  - a re-run updates the same doc and creates no second draft
  - the draft body contains the doc URL
  - no send tool is ever called
- A missing mapped tool makes publishing fail before any call is made.
- A search of the repo finds no Google client ids, secrets or tokens.

### Exit criteria (M4)

- For one real week, a Google Doc and a Gmail draft were created through MCP, and the draft links to the doc.
- Re-running `pulse publish` for that week changes nothing (idempotent).
- PII lint is clean on the doc and email bodies.

---

## Phase 5 — Schedule and hardening (M5)

**Goal:** the pulse runs every Monday with minimal attention, and fails safely when something breaks.

### Tasks

1. **`pulse run`:** the full pipeline for the last complete ISO week (`Asia/Kolkata`), guarded by the `data/.lock` lock file so overlapping runs exit cleanly (architecture §11).
2. **Schedule:** every Monday at 09:00 IST using Windows Task Scheduler (this machine), cron, or a Claude Code scheduled task.
   - **Operational note:** with `file_import`, the week's Play Store export must be in `data/imports/play/` before the run. Add a Sunday reminder. With `play_public` (the current choice) the run fetches the reviews itself.
3. **Failure paths:** implement and test every row of the failure table in architecture §11:
   - a missing import
   - LLM rate limits and 5xx
   - refusals
   - a validation failure after retries
   - a failed Docs call
   - a failed Gmail call
4. **Observability:** add structured logs (counts, ids, timings, no text) and token usage and cost for each stage in the manifest. Print a one-line run summary at the end.
5. **Docs:** finish the README runbook (setup, weekly operation, how to re-run a week, how to re-discover themes) and mark the milestones done in architecture §13.

### Exit criteria (M5)

- **Two consecutive weekly runs** complete on schedule. The only manual step allowed is dropping the export file.
- Every failure path has a test, and a failed run publishes nothing.
- `pulse audit` is clean across the database and all of `out/`.

---

## Phase 6 — Later (optional, not v1)

- **Dashboard:** a read-only view over `pulse.db` (theme trends, rating by app version), to match the repo name.
- **App Store reviews:** add an `app_store` adapter behind `SourceAdapter`, as described in architecture §5.1.
- **Living index doc:** one Google Doc linking to every weekly pulse.
- **Taxonomy refresh:** a periodic re-discovery with a diff against the current themes.

---

## Cross-cutting rules (every phase)

- **Privacy checks:**
  - No real review exports or reviewer data in git; fixtures are synthetic only.
  - `pulse audit` stays clean.
  - Logs never include review text.
- **No live API calls in CI:** LLM and MCP calls use recorded responses or the stub server.
- **Prompt changes:** bump the prompt version and re-run `pulse eval classify`, plus the Phase 3 human check for `compose` changes.
- **Docs stay current:** if a phase changes the design (for example the `jobs` table), update `architecture.md` in the same commit.
- **Commits:** one logical change each, with tests passing before every push.

---

## Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| No reliable public Play Store export | Blocks real data in Phase 1 | Build and test on synthetic fixtures. Settle Decision 1 early, with `file_import` as the safe default. |
| Names or other PII inside review text that regex can't catch | A privacy breach in a quote | Prefer short, unredacted excerpts. Instruct the model not to choose quotes with names. Review the first pulses by hand. |
| MCP server tools differ from what we expect | Phase 4 slips | Tool mapping in `mcp.toml`, plus a `list_tools` check at startup. Try the chosen server early, at the end of Phase 3. |
| The model paraphrases quotes or runs past 250 words | Failed runs | Code-selected candidates, the verbatim validator, word-count feedback and up to 2 retries. |
| Theme drift as user complaints change | Misleading trends | Frozen taxonomy, the 20% unassigned warning, and deliberate re-discovery. |
| Low weekly review volume | Noisy rankings | The 2-week fallback below 30 reviews, labeled in the note. |
| LLM cost grows | Budget | Classify only new reviews, use the Batches API, cache the stable prompt prefix, and track cost in the manifest. |

---

## Definition of done (v1)

- [ ] Every weekly pulse has the top 3 themes, 3 verbatim quotes and 3 action ideas, in 250 words or fewer.
- [ ] Themes come from an approved taxonomy of 3–5 themes.
- [ ] The pulse is in a Google Doc, and a Gmail draft to self or an alias links to it, both created **through MCP**.
- [ ] No PII in the database, outputs, docs, email, logs or git history.
- [ ] Reviews come from public exports only.
- [ ] The pipeline runs weekly on a schedule, is idempotent per week, and fails closed.

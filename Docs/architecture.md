# Architecture — Groww Weekly Review Pulse

> Source brief: [problem-statement.md](problem-statement.md). This document describes **how** we build it. Where this file and the brief disagree, the brief wins and this file gets updated.

**Status:** Draft v1 · **Last updated:** 2026-11-29

---

## 1. Goals and non-goals

### Goals

1. Import public Groww reviews from the **Google Play Store** and the **Apple App Store** covering the last **8–12 weeks**.
2. Group them into **at most 5 themes** using a stable taxonomy.
3. Every week, produce a **one-page pulse of 250 words or fewer** with the **top 3 themes**, **3 verbatim user quotes** and **3 action ideas**.
4. Publish the pulse to **Google Docs** and create a **Gmail draft** to self or an alias, **through MCP servers only**.
5. Keep reviewer PII out of every artifact: database, docs, email, logs and git history.

### Non-goals (v1)

- Sending email. The pipeline only creates **drafts**.
- Scraping behind logins, or any automation that breaks store ToS.
- Writing our own Google OAuth or REST client. Auth belongs to the MCP server.
- A live web dashboard. That is possible later (§14), but v1 ships the pulse.
- Replying to reviews or writing anything back to the stores.

---

## 2. System overview

```mermaid
flowchart LR
    subgraph Sources["Public review sources"]
        A1[Apple App Store<br/>public RSS feed]
        A2[Google Play<br/>public export / file drop]
    end

    subgraph Pipeline["groww_pulse (local Python pipeline)"]
        I[1. Ingest<br/>source adapters] --> P[2. Privacy scrub<br/>field allowlist + text redaction]
        P --> S[(3. Store<br/>SQLite)]
        S --> T[4. Theme discovery<br/>≤5 themes, human-approved]
        T --> C[5. Classify<br/>review → theme]
        C --> R[6. Rank & stats<br/>weekly window]
        R --> Q[7. Quote candidates<br/>code-selected]
        Q --> N[8. Compose note<br/>LLM, structured output]
        N --> V[9. Validate<br/>≤250 words, verbatim, PII lint]
    end

    subgraph Publish["Publish via MCP"]
        D[Google Docs MCP<br/>create / update doc]
        G[Gmail MCP<br/>create draft]
    end

    A1 --> I
    A2 --> I
    V -->|pass| D
    D -->|doc URL| G
    V -->|fail| X[Stop run,<br/>nothing published]

    LLM[[Claude API<br/>claude-opus-5-5]] -.-> T
    LLM -.-> C
    LLM -.-> N
```

The design rests on three principles:

- **Deterministic code around a narrow LLM core.** Code handles fetching, scrubbing, counting, ranking, picking quote candidates, validating and publishing. The LLM does only the three jobs that need language understanding: naming themes, assigning reviews to themes, and writing the note.
- **No side effects from the model.** The model never decides to create a doc or a draft. Publishing is plain code that calls MCP tools after validation passes.
- **Fail closed.** If any validator fails (word count, verbatim quotes, PII), the run stops and nothing is published.

---

## 3. Technology choices

| Concern | Choice | Why |
| --- | --- | --- |
| Language | **Python 3.12** (proposed, see §15) | Mature Anthropic and MCP SDKs, good text tooling |
| LLM | **Claude API**, model `claude-opus-5-5`, official `anthropic` SDK | Strong classification and summarization; structured outputs give typed JSON |
| LLM output format | Structured outputs (`client.messages.parse()` / `output_config.format`) with Pydantic models | Schema-valid JSON with no parsing heuristics |
| Bulk classification | **Message Batches API** | Weekly and not latency-sensitive; roughly 50% cheaper |
| MCP client | Official `mcp` Python SDK (stdio or streamable HTTP) | MCP-first integration as the brief requires |
| Storage | **SQLite** (`data/pulse.db`) | Zero-ops, a single file, git-ignored |
| HTTP (public feeds) | `httpx` | Only for the public Apple RSS feed; no credentials |
| Config | TOML + YAML in `config/` | Human-editable taxonomy and settings |
| CLI | `typer` | One command per stage, plus `run` for the whole pipeline |
| Tests | `pytest` and a stub MCP server built with the `mcp` SDK | Publishing can be tested without touching Google |

---

## 4. Repository layout

```
.
├── CLAUDE.md                      # project context for Claude Code
├── Docs/
│   ├── problem-statement.md       # the brief (source of truth)
│   └── architecture.md            # this file
├── config/
│   ├── settings.toml              # app ids, window, timezone, draft recipient alias
│   ├── themes.yaml                # frozen taxonomy (≤5 themes), human-approved
│   └── mcp.toml                   # MCP server launch config + tool-name mapping
├── src/groww_pulse/
│   ├── cli.py                     # `pulse ingest | themes | classify | compose | publish | run`
│   ├── config.py
│   ├── ingest/
│   │   ├── base.py                # SourceAdapter protocol
│   │   ├── apple_rss.py           # App Store public RSS feed
│   │   └── file_import.py         # CSV/JSON public export drop (Play Store default)
│   ├── privacy/
│   │   ├── allowlist.py           # field allowlist applied at the adapter boundary
│   │   └── scrub.py               # regex redaction + PII lint
│   ├── store/
│   │   ├── db.py                  # SQLite schema + migrations
│   │   └── models.py              # Pydantic models (Review, Theme, Assignment, Run)
│   ├── analyze/
│   │   ├── discover.py            # theme discovery (LLM)
│   │   ├── classify.py            # review → theme (LLM, batched)
│   │   └── rank.py                # weekly counts, ratings, WoW deltas
│   ├── compose/
│   │   ├── quotes.py              # candidate quote selection (code)
│   │   ├── note.py                # note generation (LLM) + Markdown/HTML rendering
│   │   └── validate.py            # word count, verbatim check, structure, PII lint
│   ├── publish/
│   │   ├── mcp_client.py          # generic MCP session + tool call wrapper
│   │   ├── docs.py                # Google Docs publisher
│   │   └── gmail.py               # Gmail draft publisher
│   └── llm/
│       ├── client.py              # Anthropic client, retries, refusal handling, usage logging
│       └── prompts/               # versioned prompt templates
├── tests/
│   ├── fixtures/                  # synthetic reviews only, never real reviewer data
│   └── ...
├── data/                          # git-ignored: imports, SQLite DB
└── out/                           # git-ignored: per-week pulse.md + manifest.json
```

---

## 5. Data sources and ingestion

All sources implement one interface:

```python
class SourceAdapter(Protocol):
    store: Literal["play", "app_store"]
    def fetch(self, since: date, until: date) -> Iterable[RawReview]: ...
```

`RawReview` exists only in memory. The privacy layer (§6) turns it into a `Review` before anything touches disk.

### 5.1 Apple App Store: public RSS feed

- Apple publishes a public customer-reviews feed per app and country, in JSON, sorted by most recent:
  `https://itunes.apple.com/in/rss/customerreviews/page={n}/id={APP_STORE_ID}/sortby=mostrecent/json`
- It needs no login or key, and it is an official public surface.
- The feed is paginated (about 10 pages of about 50 reviews). We fetch pages until we pass the `since` date or run out of pages.
- Fields used: rating, title, content, updated date, app version. We drop author name and author URI at the boundary.
- `APP_STORE_ID` goes in `config/settings.toml`. **Confirm it from Groww's App Store listing URL.** Confirm the exact feed shape during M1 (§13).

### 5.2 Google Play Store: public export

Google Play has no official review export for anyone who isn't the app's developer: the Play Console and the Reviews API are owner-only. To stay within the brief ("public review exports only"):

- **Default adapter: `file_import`.** It reads CSV or JSON files placed in `data/imports/play/`. Expected columns are `rating, title, text, date, app_version` (extra columns are ignored, and identity columns are dropped). This keeps the pipeline independent of how the export is produced.
- **Optional adapter: public listing reader.** A library that reads only the public, logged-out review listing, with low request rates. **This is behind a flag and stays off until the ToS question in §15 is settled.**

For Groww the Play package id is `com.nextbillion.groww`, the locale is `en_IN` and the country is `in`.

### 5.3 Ingestion rules

- **Window:** keep a rolling **12-week** corpus. Each pulse reports on the **most recent complete ISO week** (Mon–Sun, `Asia/Kolkata`).
- **Dedup key:** `review_key = sha256(store + source_review_id + SALT)`. The raw source id is never stored. The salt lives in `.env`, so keys can't be reversed into store ids.
- **Edits:** if a review reappears with changed text or rating, we update the row in place (same key).
- **Idempotent:** re-running `pulse ingest` for the same window gives the same rows.

---

## 6. Privacy layer

Privacy is enforced in five places, so no single mistake leaks PII.

| # | Where | What it does |
| --- | --- | --- |
| 1 | **Adapter boundary** (`allowlist.py`) | Only allowlisted fields pass: `rating, title, text, review_date, app_version, store, language`. Author name, profile URL, avatar, device, raw review id and developer reply are **dropped**, not stored. |
| 2 | **Text scrub before persistence** (`scrub.py`) | Regex redaction in `title` and `text`. Matches become `[redacted]`. |
| 3 | **Date coarsening** | Store `review_date` as a date with no timestamp. |
| 4 | **LLM instructions** | Prompts tell the model never to output names, handles or identifiers, and to select quotes only from the candidate list (§8). |
| 5 | **Output PII lint** (`validate.py`) | Re-runs every pattern on the final note, the doc body and the email body. Any hit **fails the run**. |

Redaction patterns, tuned for Indian fintech reviews:

| Pattern | Example shape |
| --- | --- |
| Email address | `name@example.com` |
| UPI ID | `name@okbank` |
| Indian mobile number | `+91 98xxxxxxxx`, ten digits starting with 6–9 |
| PAN | `ABCDE1234F` |
| Aadhaar-like | `1234 5678 9012` |
| Long digit runs (account, folio, order, ticket numbers) | 9–18 consecutive digits |
| `@handles` and URLs | `@someone`, `http…` |

**Quotes and redaction:** the quote selector (§8) **prefers reviews that needed no redaction**. A quote that contains `[redacted]` is allowed only as a last resort, and is still verbatim apart from that marker.

**Logs:** logs record counts, ids and timings, never review text. Debug logging of text is off by default and only writes to the git-ignored `out/` folder.

---

## 7. Data model (SQLite)

```sql
CREATE TABLE reviews (
  review_key   TEXT PRIMARY KEY,            -- salted hash, not the store id
  store        TEXT NOT NULL CHECK (store IN ('play','app_store')),
  rating       INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  title        TEXT,                         -- scrubbed
  text         TEXT NOT NULL,                -- scrubbed
  review_date  DATE NOT NULL,
  app_version  TEXT,
  language     TEXT,                         -- e.g. 'en', 'hi', 'hinglish'
  was_redacted INTEGER NOT NULL DEFAULT 0,
  ingested_at  TIMESTAMP NOT NULL
);

CREATE TABLE themes (
  theme_id     TEXT PRIMARY KEY,             -- e.g. 'kyc_onboarding'
  name         TEXT NOT NULL,
  description  TEXT NOT NULL,
  taxonomy_ver INTEGER NOT NULL,
  active       INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE assignments (
  review_key   TEXT REFERENCES reviews(review_key),
  taxonomy_ver INTEGER NOT NULL,
  theme_id     TEXT,                         -- NULL = unassigned / other
  sentiment    TEXT CHECK (sentiment IN ('negative','neutral','positive')),
  confidence   REAL,
  model        TEXT NOT NULL,
  prompt_ver   TEXT NOT NULL,
  PRIMARY KEY (review_key, taxonomy_ver)
);

CREATE TABLE runs (
  run_id       TEXT PRIMARY KEY,
  iso_week     TEXT NOT NULL,                -- e.g. '2026-W48'
  status       TEXT NOT NULL,                -- composed | validated | published | failed
  doc_id       TEXT,
  doc_url      TEXT,
  draft_id     TEXT,
  manifest     TEXT NOT NULL,                -- JSON (see §11)
  created_at   TIMESTAMP NOT NULL
);
```

---

## 8. Analysis pipeline

### 8.1 Theme discovery (run once, then rarely)

- **Input:** a stratified sample of about 400 scrubbed reviews from the 12-week corpus, balanced by store and star rating.
- **LLM call:** `claude-opus-5-5`, effort `high`, structured output:
  `{ themes: [{ theme_id, name, description, inclusion_rules, example_review_keys[] }] }` with `maxItems: 5`.
- **Human gate:** the result goes to `config/themes.yaml` as a **proposal**. Someone reviews and edits it, then runs `pulse themes approve`, which freezes it as `taxonomy_ver = N`.
- **Why freeze it:** a stable taxonomy makes week-over-week trends meaningful. If themes changed every week, trend arrows would mean nothing.
- **When to re-discover:** manually, or the pipeline warns when more than 20% of the week's reviews are unassigned.

Candidate themes for Groww. These are seeds for discovery, not a fixed list:
*KYC & onboarding · Add money / withdrawals & UPI · App stability, login & OTP · Trading & order execution (charges, F&O) · Customer support responsiveness.*

> "Other" (unassigned) is a residual bucket, **not a theme**. It never appears in the pulse and does not count toward the five-theme limit.

### 8.2 Classification (weekly, new reviews only)

- **Input:** reviews with no assignment for the current `taxonomy_ver`.
- **LLM call:** `claude-opus-5-5`, effort `low`, sent through the **Message Batches API**. Each request holds about 50 reviews and returns:
  `[{ review_key, theme_id | null, sentiment, confidence }]`.
- **Prompt caching:** the system prompt and frozen taxonomy are the stable prefix. Only the review payload changes between requests.
- **Guards:**
  - Any `theme_id` outside the active taxonomy is treated as `null`.
  - Any `review_key` that wasn't in the request is discarded.
  - Batch results are matched by `custom_id`, never by position.
- **Small runs:** under about 200 reviews, use normal synchronous calls instead of a batch.

### 8.3 Ranking and weekly stats (code)

For the reporting week `W`, compute for each theme:

- `count_W` and `share_W` (percentage of the week's classified reviews)
- `avg_rating_W` and `negative_share_W`
- `delta_wow` = `share_W − share_{W−1}`, plus a 4-week trend

**Top 3 themes:** order by `count_W` descending, break ties by lower `avg_rating_W`. If the week has fewer than 30 reviews, rank on a trailing 2-week window instead and label it in the note.

### 8.4 Quote candidates (code, before any LLM call)

For each of the top 3 themes, choose up to 8 candidates that meet all of these:

- the review is assigned to that theme, ideally from week `W` (fall back to the last 4 weeks)
- text is 40–300 characters
- `was_redacted = 0` if possible
- English or readable Hinglish (§15)
- not a near-duplicate of another candidate
- the set spans star ratings and does not include only one-star reviews

Candidates are passed to the LLM as `{ review_key, store, rating, text }`.

### 8.5 Note composition (LLM)

- **LLM call:** `claude-opus-5-5`, effort `high`, structured output:

```json
{
  "themes":  [{ "theme_id": "...", "headline": "...", "summary": "..." }],
  "quotes":  [{ "review_key": "...", "excerpt": "..." }],
  "actions": [{ "title": "...", "rationale": "...", "theme_id": "..." }]
}
```

  Each array has exactly 3 items. `excerpt` must be a contiguous substring of that candidate's text.
- **Input:** the stats table from §8.3, the candidates from §8.4 and the brief's audience (Product/Growth, Support, Leadership).
- **Rendering:** code, not the model, turns the JSON into Markdown and HTML using a fixed template (§9). Headings, counts, ratings and attributions all come from data, so the model can't get them wrong.

### 8.6 Validation (code, fail-closed)

| Check | Rule |
| --- | --- |
| Structure | Exactly 3 themes, 3 quotes and 3 actions. Every theme is in the top 3 from §8.3, and every action names one of those themes. |
| Verbatim | `normalize_ws(excerpt)` is a substring of `normalize_ws(reviews[review_key].text)`. Only whitespace normalization is allowed; no other edits. |
| Quote attribution | Shows only store, star rating and week, never names. |
| Length | The rendered note is **250 words or fewer** (title line excluded). |
| PII lint | Every §6 pattern returns zero hits on the note, the doc body and the email body. |

If a check fails, the validator gives the specific error back to the model for up to **2 retries**. After that the run is marked `failed`, and the note is written to `out/` for inspection. **Nothing is published.**

### 8.7 LLM client conventions

- One client wrapper (`llm/client.py`) for every call, using the official `anthropic` SDK.
- Model `claude-opus-5-5`. Effort is set explicitly for each stage, because this model defaults to `medium`.
- Check `stop_reason` before reading content. Enable server-side fallbacks for refusals (`fallbacks: "default"` with beta `server-side-fallback-2026-07-01`).
- Typed SDK exceptions: retry on `RateLimitError` and 5xx, fail fast on 4xx.
- Each prompt template has a version string (`prompt_ver`). The model id, prompt version and token usage for every stage are written to the run manifest.

---

## 9. The weekly pulse: output template

The renderer fills this skeleton. Only the italic parts come from the model.

```
Groww Review Pulse — 2026-W48 (24–30 Nov 2026)
412 reviews (Play 371 · App Store 41) · Avg ★3.6 (▼0.2 WoW)

Top themes
1. Withdrawals & UPI — 31% (▲6 pts) · ★2.4
   _One-line summary of what users are saying._
2. App stability & login — 22% (▼2 pts) · ★2.9
   _..._
3. KYC & onboarding — 14% (=) · ★3.1
   _..._

What users said
• "<verbatim excerpt>" — ★1, Play Store
• "<verbatim excerpt>" — ★2, App Store
• "<verbatim excerpt>" — ★4, Play Store

Action ideas
1. _Concrete action_ — _why, tied to theme 1_
2. ...
3. ...

Full data: <doc link> · Generated <date> · taxonomy v1
```

The numbers above are placeholders that only show the format.

---

## 10. Publishing through MCP

### 10.1 Integration pattern

```mermaid
sequenceDiagram
    participant O as Orchestrator (pulse publish)
    participant M as MCP client (mcp SDK)
    participant GD as Google Docs MCP server
    participant GM as Gmail MCP server
    O->>O: load validated note + manifest for week W
    alt manifest has doc_id
        O->>M: call docs "update" tool(doc_id, body)
    else no doc yet
        O->>M: call docs "create" tool(title, body)
    end
    M->>GD: tools/call
    GD-->>M: doc_id, url
    M-->>O: doc_id, url → save to manifest
    alt manifest has draft_id
        O->>O: skip (unless --force-new-draft)
    else
        O->>M: call gmail "create_draft" tool(to=alias, subject, body + doc url)
        M->>GM: tools/call
        GM-->>M: draft_id
        M-->>O: draft_id → save to manifest
    end
```

- **MCP-first:** the code talks only to MCP servers through the `mcp` Python SDK. The servers own Google OAuth, tokens and HTTP. **The repo contains no Google client ids, secrets or tokens.**
- **Tool-name mapping:** MCP servers name their tools differently, so `config/mcp.toml` maps our logical operations (`docs.create`, `docs.update`, `gmail.create_draft`) to the actual tool names and argument shapes of whichever server is configured.
- **No model in the loop:** publishing calls tools directly from code. The LLM never sees these tools, so it can't send mail or create a doc on its own.

### 10.2 Run modes

| Mode | Who calls MCP | Use when |
| --- | --- | --- |
| **A. Agent-assisted** | Claude Code or Claude Desktop runs `pulse run --until validate`, then uses its own connected Google Docs and Gmail MCP connectors to publish `out/<week>/pulse.md` | Course and demo setting; no extra server setup |
| **B. Headless** | `pulse publish` starts or connects to the configured MCP servers (stdio or streamable HTTP) and calls the tools itself | Scheduled weekly runs |

Both modes publish the same validated `pulse.md`, so the content is identical either way.

### 10.3 Document and draft conventions

- **Google Doc:** one doc per week, titled `Groww Review Pulse — 2026-W48`, optionally in a configured Drive folder. Re-running a week **updates** the same doc (its `doc_id` is in the manifest) rather than creating a duplicate.
- **Gmail draft:**
  - To: the alias in `settings.toml`
  - Subject: `Groww Review Pulse — 2026-W48`
  - Body: the full note (HTML and plain-text parts) plus the doc link
  - **Draft only.** The publisher has no code path that sends.

---

## 11. Orchestration, scheduling and idempotency

### CLI

```
pulse ingest   [--since DATE] [--until DATE]
pulse themes   discover | approve | show
pulse classify
pulse compose  --week 2026-W48
pulse publish  --week 2026-W48 [--dry-run] [--force-new-draft]
pulse run      --week 2026-W48 [--until validate] [--dry-run]
```

Without `--week`, commands use the last complete ISO week in `Asia/Kolkata`.

### Schedule

Every **Monday at 09:00 IST** for the previous week, using Windows Task Scheduler, cron or a Claude Code scheduled task.

### Run manifest (`out/<week>/manifest.json`, also stored in `runs.manifest`)

```json
{
  "iso_week": "2026-W48",
  "window": { "from": "2026-11-23", "to": "2026-11-29" },
  "counts": { "play": 0, "app_store": 0, "classified": 0, "unassigned": 0 },
  "taxonomy_ver": 1,
  "top_themes": ["...", "...", "..."],
  "quote_review_keys": ["...", "...", "..."],
  "word_count": 0,
  "llm": [{ "stage": "compose", "model": "claude-opus-5-5", "prompt_ver": "compose-v1",
            "input_tokens": 0, "output_tokens": 0 }],
  "publish": { "doc_id": null, "doc_url": null, "draft_id": null },
  "status": "validated"
}
```

### Failure handling

| Failure | Behaviour |
| --- | --- |
| A source is unreachable | Continue with the other source. The pulse notes "App Store data unavailable this week". Fail if **both** sources are empty. |
| LLM rate limit or 5xx | SDK retries, then the stage retries. Batches are resumable by batch id. |
| LLM refusal | Server-side fallback. If it still fails, those reviews stay unassigned. |
| Validation fails after retries | Status `failed`, nothing published, note saved to `out/` for review. |
| Docs MCP call fails | Stop. No draft without a doc link. A re-run is safe. |
| Gmail MCP call fails | The doc is already saved in the manifest. A re-run creates only the draft. |

---

## 12. Security and configuration

- **Secrets:**
  - Anthropic credentials come from `ANTHROPIC_API_KEY` or an `ant auth login` profile.
  - The dedup salt comes from `.env`.
  - Google credentials stay inside the MCP servers' own config, outside this repo.
- **Git-ignored:** `.env`, `data/`, `out/`, `graft/`.
- **Test fixtures:** synthetic reviews only. **Never commit real review exports.**
- **Least privilege:** configure the Gmail MCP server with draft-only scopes where it supports that.

---

## 13. Testing strategy and milestones

### Tests

| Layer | Approach |
| --- | --- |
| Privacy | Table-driven tests for each redaction pattern, including false-positive checks such as "₹5000" and "2 days" |
| Validators | Verbatim, word count and structure checks against crafted pass and fail cases |
| Ranking | Deterministic fixtures with known counts |
| LLM stages | Recorded structured responses for unit tests, plus a small **labeled eval set** (about 100 synthetic or hand-labeled scrubbed reviews) for classification accuracy, re-run whenever prompts change |
| Publishing | A stub MCP server built with the `mcp` SDK that records tool calls. Checks: one doc per week, an update on re-run, draft only, the doc URL is in the draft. |
| End to end | `pulse run --dry-run` on fixtures produces `pulse.md` and the manifest with no MCP calls |

### Milestones

| Milestone | Scope | Done when |
| --- | --- | --- |
| **M1** | Ingest, privacy and store | 12 weeks of reviews in SQLite, PII tests green |
| **M2** | Themes and classification | Approved taxonomy of 5 or fewer, at least 80% of reviews assigned, eval accuracy recorded |
| **M3** | Compose and validate | A valid note of 250 words or fewer for a real week, verbatim check green |
| **M4** | Publish through MCP | A doc and a draft created through MCP, re-run is idempotent |
| **M5** | Schedule and hardening | Weekly schedule live, failure paths tested |

---

## 14. Requirements traceability

| Brief requirement | Where it's met |
| --- | --- |
| Reviews from the last 8–12 weeks (rating, title, text, date) | §5 ingestion, 12-week rolling corpus |
| Public exports only, no ToS-violating automation | §5.1 public RSS, §5.2 file import by default, public reader off by default |
| At most 5 themes | §8.1 discovery with `maxItems: 5` and a human gate |
| Top 3 themes in the note | §8.3 ranking, §8.6 structure check |
| 3 real, verbatim quotes | §8.4 candidates, §8.6 verbatim validator |
| 3 action ideas grounded in themes | §8.5 schema (`theme_id` on each action), §8.6 check |
| Scannable, 250 words or fewer | §9 template, §8.6 length check |
| No PII in any artifact | §6 five-layer privacy, §8.6 PII lint |
| Google Docs through MCP | §10 publisher, tool mapping in `mcp.toml` |
| Gmail draft through MCP | §10 publisher, draft only |
| No bespoke OAuth or REST for Google | §10.1, auth lives in the MCP servers |

**Possible later work (not v1):** a small read-only dashboard over `pulse.db` (theme trends, rating by app version) to match the repo's "Reviews Dashboard" name.

---

## 15. Open decisions

| # | Decision | Proposed default |
| --- | --- | --- |
| 1 | How to obtain Play Store reviews without owner access | `file_import` of a public export. The public-listing reader stays off until its ToS status is checked. |
| 2 | Implementation language | Python 3.12 |
| 3 | Which Google Docs and Gmail MCP servers to use, and run mode A or B | Mode A for the course demo, Mode B for scheduled runs |
| 4 | One doc per week, or one living doc | One doc per week |
| 5 | Draft recipient | A personal alias, set in `settings.toml` and never committed if personal |
| 6 | Hindi and Hinglish reviews | Classify all of them. Quotes in v1 are English or readable Hinglish only, kept verbatim and never translated. |
| 7 | Groww's App Store id | Read from the public App Store listing URL in M1 |

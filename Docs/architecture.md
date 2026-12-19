# Architecture — Groww Weekly Review Pulse

> Source brief: [problem-statement.md](problem-statement.md). This document describes **how** we build it. Where this file and the brief disagree, the brief wins and this file gets updated.

**Status:** Draft v1.2 · **Last updated:** 2026-12-05 · v1.1 added the design decisions G1–G14 from [edge-cases.md](edge-cases.md) §12; v1.2 adds the analysis corpus (§8.0) and the Phase 2 details in §8.1–§8.2

> **Scope:** v1 uses **Google Play Store reviews only**. Apple App Store reviews are deferred (see §5.1).

---

## 1. Goals and non-goals

### Goals

1. Import public Groww reviews from the **Google Play Store** covering the last **8–12 weeks**.
2. Group them into **at most 5 themes** using a stable taxonomy.
3. Every week, produce a **one-page pulse of 250 words or fewer** with the **top 3 themes**, **3 verbatim user quotes** and **3 action ideas**.
4. Publish the pulse to **Google Docs** and create a **Gmail draft** to self or an alias, **through MCP servers only**.
5. Keep reviewer PII out of every artifact: database, docs, email, logs and git history.

### Non-goals (v1)

- Apple App Store reviews. Deferred; the adapter interface (§5) leaves room to add them later.
- Sending email. The pipeline only creates **drafts**.
- Scraping behind logins, or any automation that breaks store ToS.
- Writing our own Google OAuth or REST client. Auth belongs to the MCP server.
- A server-backed dashboard. `pulse dashboard` writes a static local page, and `pulse site` a static interactive page that can be hosted (§14).
- Replying to reviews or writing anything back to the stores.

---

## 2. System overview

```mermaid
flowchart LR
    subgraph Sources["Public review source"]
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

    A2 --> I
    V -->|pass| D
    D -->|doc URL| G
    V -->|fail| X[Stop run,<br/>nothing published]

    LLM[[Groq free plan<br/>openai/gpt-oss-120b]] -.-> T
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
│   ├── themes.proposed.yaml       # discovery output, awaiting human review
│   ├── themes.yaml                # frozen taxonomy (3–5 themes), human-approved
│   └── mcp.toml                   # MCP server launch config + tool-name mapping
├── src/groww_pulse/
│   ├── cli.py                     # `pulse ingest | themes | classify | compose | publish | run`
│   ├── config.py
│   ├── ingest/
│   │   ├── base.py                # SourceAdapter protocol
│   │   ├── file_import.py         # CSV/JSON/JSONL public export drop + field parsers
│   │   ├── play_public.py         # public, logged-out Play listing reader (opt-in)
│   │   └── pipeline.py            # adapter → allowlist → parse → scrub → upsert, salt guard
│   ├── privacy/
│   │   ├── allowlist.py           # field allowlist applied at the adapter boundary
│   │   ├── scrub.py               # regex redaction + PII lint
│   │   └── audit.py               # `pulse audit`: database, outputs, fixture markers
│   ├── store/
│   │   ├── db.py                  # SQLite schema + migrations
│   │   ├── analysis.py            # themes, assignments and jobs queries
│   │   └── models.py              # Pydantic models (Review, Theme, Assignment, Run)
│   ├── analyze/
│   │   ├── corpus.py              # the analysis corpus filter (§8.0)
│   │   ├── weeks.py               # ISO weeks in Asia/Kolkata
│   │   ├── discover.py            # theme discovery (LLM) + approval gate
│   │   ├── classify.py            # review → theme (LLM, batched, resumable)
│   │   ├── evaluate.py            # `pulse eval classify`
│   │   ├── reference.py           # `pulse themes check` (shares vs reference)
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
│       └── prompts.py             # versioned prompt templates
├── scripts/
│   └── make_synthetic_fixtures.py # regenerates the synthetic test CSV
├── tests/
│   ├── fixtures/                  # synthetic reviews only, never real reviewer data
│   └── ...
├── data/                          # git-ignored: imports, SQLite DB, backups, run lock
└── out/                           # git-ignored: per-week pulse.md + manifest.json
```

---

## 5. Data sources and ingestion

All sources implement one interface:

```python
class SourceAdapter(Protocol):
    store: Literal["play"]   # "app_store" can be added when App Store support returns
    def fetch(self, since: date, until: date) -> Iterable[RawReview]: ...
```

`RawReview` exists only in memory. The privacy layer (§6) turns it into a `Review` before anything touches disk.

### 5.1 Apple App Store: deferred

App Store reviews are **out of scope for v1**. Nothing in the pipeline depends on them. If they come back later, add an `app_store` adapter behind the same `SourceAdapter` interface (Apple's public customer-reviews feed is the likely source) and extend the `store` values in §7. No other stage needs to change.

### 5.2 Google Play Store: public export

Google Play has no official review export for anyone who isn't the app's developer: the Play Console and the Reviews API are owner-only. To stay within the brief ("public review exports only"):

`[ingest] source` in `settings.toml` (or `pulse ingest --source`) picks the adapter. The code default is `file`, so the listing reader is never used by accident.

- **`file_import` (`source = "file"`).** It reads CSV or JSON files placed in `data/imports/play/`. Expected columns are `rating, title, text, date, app_version` (extra columns are ignored, and identity columns are dropped). This keeps the pipeline independent of how the export is produced.
- **`play_public` (`source = "play_public"`, chosen under Decision 1 on 2026-12-05).** It reads the public, logged-out review listing for the package, newest first, and stops once the oldest review on a page is older than the window start.
  - **Requests.** Pages of 200 reviews, a pause of `request_delay_seconds` (at least 0.5 s, default 1 s) between them, and a `max_reviews` cap (default 30,000). If the cap is hit before the window start, the run keeps what it fetched and warns with the oldest date reached (ING-28). A full 12-week Groww fetch is about 11,000 reviews in 54 pages, around 90 seconds.
  - **Fail closed.** It builds requests and parses responses with `google-play-scraper`'s page-level helpers, but not its `reviews()` function, which turns any network error into "no more reviews". Here a page that still fails after 3 attempts (with backoff), a rate-limit reply, or a response in an unexpected shape stops the run. Ingest is one transaction, so nothing from that run is stored (ING-26, ING-27).
  - **Allowlist at the source.** From each review it picks only the id, rating, text, timestamp and app version. Author name, avatar, thumbs-up count and developer reply are never read (ING-30). Timestamps are passed on as UTC ISO 8601, then stored as IST dates. Play reviews have no title.
  - **TLS.** Importing `google-play-scraper` switches off certificate checks for the whole process. The adapter restores the default and sends every request with a verifying TLS context (SEC-04).
  - **Language.** It requests the `en` listing for country `in` (from `[app] locale` and `country`). That listing still includes some Hindi and Hinglish reviews.
  - The version is pinned to `>=1.2.7,<1.3`, because the adapter relies on the library's internals.

For Groww the Play package id is `com.nextbillion.groww`, the locale is `en_IN` and the country is `in`.

### 5.3 Ingestion rules

- **Window:** keep a rolling **12-week** corpus. Each pulse reports on the **most recent complete ISO week** (Mon–Sun, `Asia/Kolkata`).
- **Dedup key:** `review_key = sha256(store + source_review_id + SALT)`. The raw source id is never stored. The salt lives in `.env`, so keys can't be reversed into store ids. If the export has no review id, hash a fingerprint of date, rating and normalized text instead.
- **Salt guard (G3):** the first ingest saves a fingerprint of the salt in the `meta` table (§7). A missing salt, or one whose fingerprint doesn't match, stops the run, because a changed salt would silently duplicate every row.
- **Edits (G1):** if a review reappears with changed text or rating, we update the row in place (same key). Each row stores a `text_hash`. When it changes, the review's assignments are deleted so it gets classified again.
- **Idempotent:** re-running `pulse ingest` for the same window gives the same rows.

---

## 6. Privacy layer

Privacy is enforced in six places, so no single mistake leaks PII.

| # | Where | What it does |
| --- | --- | --- |
| 1 | **Adapter boundary** (`allowlist.py`) | Only allowlisted fields pass: `rating, title, text, review_date, app_version, store, language`. Author name, profile URL, avatar, device, raw review id and developer reply are **dropped**, not stored. |
| 2 | **Text scrub before persistence** (`scrub.py`) | Regex redaction in `title` and `text`. Matches become `[redacted]`. |
| 3 | **Date coarsening** | Store `review_date` as a date with no timestamp. |
| 4 | **LLM instructions** | Prompts tell the model never to output names, handles or identifiers, and to select quotes only from the candidate list (§8). |
| 5 | **Name filter (G4)** (`scrub.py`) | A heuristic flags likely personal names: capitalized words after cues like "from support", "Mr/Ms/Sir", or sign-offs such as "– Priya". Flagged reviews are never quote candidates, and model-written text with a flagged name fails validation. Names of Groww staff count as PII too. |
| 6 | **Output PII lint** (`validate.py`) | Re-runs every pattern and the name filter on the final note, the doc body and the email body. Any hit **fails the run**. |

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
  store        TEXT NOT NULL CHECK (store IN ('play')),  -- v1: Play Store only
  rating       INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  title        TEXT,                         -- scrubbed
  text         TEXT NOT NULL,                -- scrubbed
  text_hash    TEXT NOT NULL,                -- hash of scrubbed title + text; a change means reclassify (G1)
  review_date  DATE NOT NULL,
  app_version  TEXT,
  language     TEXT,                         -- e.g. 'en', 'hi', 'hinglish'
  was_redacted INTEGER NOT NULL DEFAULT 0,
  ingested_at  TIMESTAMP NOT NULL
);

CREATE TABLE themes (
  theme_id     TEXT NOT NULL,                -- e.g. 'kyc_onboarding'
  name         TEXT NOT NULL,
  description  TEXT NOT NULL,
  taxonomy_ver INTEGER NOT NULL,
  active       INTEGER NOT NULL DEFAULT 1,
  inclusion_rules TEXT NOT NULL DEFAULT '[]', -- JSON list; added in schema v2
  PRIMARY KEY (theme_id, taxonomy_ver)       -- ids carry over between versions (THM-06)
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

CREATE TABLE meta (                           -- G3
  key          TEXT PRIMARY KEY,             -- e.g. 'salt_fingerprint'
  value        TEXT NOT NULL
);

CREATE TABLE jobs (                           -- G6: resumable LLM batches
  job_id       TEXT PRIMARY KEY,             -- Message Batches id
  kind         TEXT NOT NULL,                -- 'classify'
  taxonomy_ver INTEGER NOT NULL,
  status       TEXT NOT NULL,                -- submitted | ended | collected | failed
  request_map  TEXT NOT NULL,                -- JSON: custom_id -> review_keys
  created_at   TIMESTAMP NOT NULL
);
```

The schema version is tracked with `PRAGMA user_version`, and `pulse.db` is copied to `data/backups/` before each migration.

---

## 8. Analysis pipeline

### 8.0 The analysis corpus

Ingest keeps every public review in the 12-week window. Discovery, classification and (from Phase 3) ranking look only at the **analysis corpus**: reviews with enough text to have a topic. This was decided by the project owner on 2026-12-05. It is set under `[analysis]` in `settings.toml`:

- `languages = ["en"]`: English only. Hindi, Hinglish and emoji-only (`unknown`) reviews are left out.
- `min_words = 9`: **more than 8 words**. A word is a whitespace-separated token with at least one letter or digit, so emoji don't count.
- `min_latin_share = 0.9`: at least 90% of an English review's letters must be Latin. This catches other scripts the light language tagger labels `en`.

Reviews outside the corpus stay in the database and can be brought in later by changing the settings. On the first real corpus (2026-12-05), 1,387 of 10,761 reviews qualified, about 115 a week. They lean negative (581 are 1★ and 500 are 5★), because short reviews are mostly praise.

### 8.1 Theme discovery (run once, then rarely)

- **Input:** a sample of 400 reviews (`discover_sample_size`; 60 on Groq, to fit its free plan) from the analysis corpus, as even across star ratings as the corpus allows. A rating that runs out is made up by the others, and the seed is fixed, so a re-run picks the same sample. Reviews go in as JSON lines with short ids (`s001`...).
- **LLM call:** `claude-opus-5-5`, effort `high`, structured output:
  `{ themes: [{ theme_id, name, description, inclusion_rules, example_ids[] }] }`, with 3–5 themes enforced when the reply is validated. `example_ids` lists every sample review the model puts in each theme. That gives a rough coverage estimate for the person approving.
- **Human gate:** the result goes to `config/themes.proposed.yaml` as a **proposal**, with the sample coverage in a comment header and no review text. `discover` won't overwrite an existing proposal without `--force`, so edits aren't lost. Someone reviews and edits it, then runs `pulse themes approve`. That stores the themes (including inclusion rules) as `taxonomy_ver = N`, retires the older versions and writes `config/themes.yaml`. Re-approving an unchanged file creates no new version.
- **The database is the source of truth (THM-05):** classification reads the approved version from the database. `pulse themes show` warns when `config/themes.yaml` differs from it.
- **Reference check:** `config/themes.reference.yaml` holds the reference taxonomy (implementation plan, Phase 3 "Theme clustering strategy") plus keyword-proxy shares in a `reference` block that approval ignores. After classification, `pulse themes check` compares each theme's share of classified corpus reviews with it and exits 1 when a theme is more than 5 points off or unassigned falls outside 14–20%. It reads counts only, never review text.
- **Approve rules (G5):** `approve` rejects fewer than 3 or more than 5 themes, duplicate ids and empty descriptions. The pulse always shows 3 themes, so the taxonomy needs at least 3.
- **Why freeze it:** a stable taxonomy makes week-over-week trends meaningful. If themes changed every week, trend arrows would mean nothing.
- **When to re-discover:** manually, or the pipeline warns when more than 20% of the week's reviews are unassigned.

Candidate themes for Groww. These are seeds for discovery, not a fixed list:
*KYC & onboarding · Add money / withdrawals & UPI · App stability, login & OTP · Trading & order execution (charges, F&O) · Customer support responsiveness.*

> "Other" (unassigned) is a residual bucket, **not a theme**. It never appears in the pulse and does not count toward the five-theme limit.

### 8.2 Classification (weekly, new reviews only)

- **Input:** analysis-corpus reviews in the 12-week window with no assignment for the current `taxonomy_ver`. A new taxonomy version therefore reclassifies the whole corpus (THM-07).
- **LLM call:** `claude-opus-5-5`, effort `low`, sent through the **Message Batches API**. Each request holds 50 reviews (`classify_batch_size`) as JSON lines with short per-request ids (`r1`...`r50`), and returns:
  `[{ id, theme_id | null, sentiment, confidence }]`. Code maps the short ids back to `review_key`; the 64-character keys are never sent.
- **Prompt caching:** the system prompt and frozen taxonomy are the stable prefix. Only the review payload changes between requests.
- **Guards:**
  - Any `theme_id` outside the active taxonomy is treated as `null`.
  - Any `review_key` that wasn't in the request is discarded.
  - Batch results are matched by `custom_id`, never by position.
- **Small runs:** under 200 reviews (`sync_threshold`), use normal synchronous calls instead of a batch.
- **Failures inside a run:**
  - A missing review gets one more try, then is stored as unassigned (CLS-02).
  - A cut-off (`max_tokens`), refused or malformed reply is split in half and retried until single reviews are isolated (CLS-05, CLS-06). A single review that still fails is stored as unassigned.
  - Batch requests that errored, expired or came back refused are redone synchronously, where the server-side refusal fallback is available (Batches can't carry `fallbacks`).
  - A failed review's row has no sentiment or confidence. That tells it apart from a review the model judged to fit no theme.
  - API outages and credential errors stop the run. Results already stored stay, and a re-run sends only what's left.
- **Waiting:** `pulse classify` polls the batch for up to `batch_wait_minutes` (default 60). After that, or straight away with `--no-wait`, it exits and the next run collects the batch (CLS-08).
- **Run-size cap (G2):** if more than `max_reviews_per_run` (in `settings.toml`) reviews need classifying, stop before any LLM call unless `--allow-large` is passed. This prevents a surprise cost spike from an oversized import.
- **Crash recovery (G6):** each batch is written to the `jobs` table before the pipeline waits on it. The next run collects finished batches by id instead of submitting them again.

### 8.3 Ranking and weekly stats (code)

For the reporting week `W`, compute for each theme, over the week's assigned analysis-corpus reviews (§8.0):

- `count_W` and `share_W` (percentage of the week's classified reviews)
- `avg_rating_W` and `negative_share_W` (1–2★)
- `delta_wow` = `share_W − share_{W−1}`, plus a 4-week trend. The note shows "new" when the theme had no reviews last week, "=" when the change is under 3 points, and otherwise ▲ or ▼ in whole points. Real themes hold 10–50 reviews a week, so smaller moves are noise.
- `spike` when `share_W` is at least 2× the 4-week average **and** `count_W` is at least 10.

**Header stats:** the week's total Play Store reviews and their average rating, then the number of detailed reviews analysed and their average rating, each labelled. The corpus skews negative (all reviews average about ★4.4, detailed ones about ★2.9; measured 2026-12-06), so showing only one average would mislead.

**Top 3 themes:** order by `count_W` descending, then by lower `avg_rating_W`, then by `theme_id` alphabetically, so results are deterministic.

**Not enough data (G7):**

1. If the week has fewer than 30 reviews, or fewer than 3 themes have any reviews, rank on a trailing 2-week window.
2. If fewer than 3 themes still have reviews, widen to 4 weeks.
3. If that still leaves fewer than 3, the run **fails** with "insufficient data".

The note labels any widened window. Themes are never padded or invented.

### 8.4 Quote candidates (code, before any LLM call)

For each of the top 3 themes, choose up to 8 candidates that meet all of these:

- the review is assigned to that theme, ideally from week `W` (fall back to the last 4 weeks)
- text is 40–500 characters. Longer reviews are allowed, but the chosen excerpt is 6–25 words.
- `was_redacted = 0` if possible
- in the analysis corpus (§8.0), so English only. Hinglish and Devanagari are excluded by construction. A short Hinglish-word check also drops the about 1.8% of corpus reviews that the tagger labelled `en`.
- the excerpt contains no `[redacted]` placeholder
- not a near-duplicate of another candidate
- no likely personal names (§6, G4). The filter matches honorific and "named" patterns, plus capitalised-word pairs that aren't on an allowlist of product and domain terms ("Mutual Fund", "Groww Team", "Customer Support", competitor names). Without the allowlist, about 8% of real candidates would be dropped wrongly.
- no profanity or abuse (G9). Words are never masked, because masking would break the verbatim rule; these reviews just aren't candidates.
- no instruction-like text such as "ignore previous instructions" (prompt-injection guard)
- the set spans star ratings and does not include only one-star reviews
- at most one review built around "fraud", "scam", "rigged", "manipulate", "stole" or similar accusations per pulse, ranked below reviews that describe a specific problem

If fewer than 3 candidates qualify across the top themes, relax the rules in this order: allow redacted text, then widen to 4 weeks. If there are still fewer than 3, the run fails. Quotes are never invented. On real data, 67–125 reviews a week qualify before any relaxation.

Candidates are passed to the LLM as JSON lines with short ids (`q1…`) mapped back to `review_key` in code: `{ id, rating, text }`.

### 8.5 Note composition (LLM)

- **LLM call:** `claude-opus-5-5`, effort `high`, structured output:

```json
{
  "themes":  [{ "theme_id": "...", "summary": "..." }],
  "quotes":  [{ "id": "q1", "excerpt": "..." }],
  "actions": [{ "title": "...", "rationale": "...", "theme_id": "..." }]
}
```

  Each array has exactly 3 items. `excerpt` must be a contiguous substring of that candidate's text, 6–25 words. Word budgets: each `summary` ≤ 15 words and each action's title plus rationale ≤ 18 words, so the rendered note lands near 227 words.
- **Input:** the stats table from §8.3, the candidates from §8.4 and the brief's audience (Product/Growth, Support, Leadership).
- **Rendering:** code, not the model, turns the JSON into Markdown and HTML using a fixed template (§9). Headings, counts, ratings and attributions all come from data, so the model can't get them wrong.
  - **Quotes (G8):** printed from the **stored review text** (the span the excerpt matched), never from the model's `excerpt` string. A span that starts or ends mid-sentence gets "…" outside the quote marks.
  - **Numbers (G11):** model-written fields (summaries, action titles and rationales) contain no digits or `%`. Every number in the note comes from the renderer.
  - **Escaping:** quotes and model text are escaped for Markdown and HTML, and links are stripped from model text.

### 8.6 Validation (code, fail-closed)

| Check | Rule |
| --- | --- |
| Structure | Exactly 3 themes, 3 quotes and 3 actions. Every theme is in the top 3 from §8.3, and every action names one of those themes. The 3 quotes come from 3 different reviews in the candidate list, and no two actions share a title. |
| Verbatim (G8) | After NFC and whitespace normalization, with typographic and straight quotes and apostrophes treated as equal, the excerpt is a substring of the stored text and starts and ends on word boundaries. No other edits are allowed. The renderer then prints the stored span. |
| Quote attribution | Shows only store, star rating and week, never names. |
| Length (G10) | The rendered note is **250 words or fewer**. A word is a whitespace-separated token. Tokens made only of symbols or punctuation (`—`, `•`, `·`, `▲`, `★`) don't count, and the title line is excluded. |
| Model text (G11) | Model-written fields contain no digits or `%`, are in English, and pass the name filter (§6). |
| PII lint | Every §6 pattern and the name filter return zero hits on the note, the doc body and the email body. |

If a check fails, the validator gives the specific error back to the model for up to **2 retries**. After that the run is marked `failed`, and the note is written to `out/` for inspection. **Nothing is published.**

### 8.7 LLM client conventions

**Provider (changed 2026-12-19): Groq by default**, model `openai/gpt-oss-120b` on the free plan (`llm/groq_client.py`), because the project must not cost anything. Claude stays available with `[llm] provider = "anthropic"` (`llm/client.py`, paid). Both clients have the same interface. Where §8.1–§8.5 name Claude settings, they apply to the Claude client; Groq differs like this:

- **Token budget:** `DailyBudget` refuses a request before it is sent if it could pass `daily_token_budget` (default 180,000 a UTC day; `pulse` is a weekly job, so this leaves room to redo a note; the setting can't go above the free plan's 200,000). The count persists in `data/llm_usage.json`; an unreadable file blocks calls for the day.
- **Fewer tokens:** replies hold only `id` and `theme_id` (`classify-v2`); 40 reviews share one system prompt; compact JSON; 5 quote candidates per theme instead of 8, plus 18 short review openings per theme, which the writer must cite for each point in a summary; code rejects a point backed by only one review (CMP-11, `compose-v2`); reasoning effort is always `low`, because reasoning shares the output allowance; reasoning isn't returned; `pulse run` classifies only the reporting week and the 4 before it.
- **Pacing:** at most 10 requests a minute, and it waits for the per-minute tokens shown in the `x-ratelimit-*` headers. A `retry-after` over 2 minutes counts as a daily limit.
- **Limit reached:** exit code 3. Each classification request is saved as it finishes, newest reviews first, so the next run continues.
- **Not available:** batches, server-side refusal fallback. Theme discovery uses a sample of 60 reviews instead of 400.
- **Privacy:** Groq receives the same scrubbed, public review text Claude would; never names or review ids.

For the Claude client:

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
760 Play Store reviews, avg ★4.5 · 104 detailed reviews analysed, avg ★3.0

Top themes
1. Withdrawals & UPI — 31% (▲6 pts) · ★2.4
   _One-line summary of what users are saying._
2. App stability & login — 22% (▼2 pts) · ★2.9
   _..._
3. KYC & onboarding — 14% (=) · ★3.1
   _..._

What users said
• "<verbatim excerpt>" — ★1, Play Store
• "<verbatim excerpt>" — ★2, Play Store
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
    O->>O: pre-flight (G12): settings, recipient, PII lint on doc + email bodies
    O->>M: list_tools → every mapped tool exists?
    alt manifest has doc_id
        O->>M: call docs "update" tool(doc_id, body)
    else no doc_id and server has a search tool (G13)
        O->>M: search docs by exact title
        Note over O,M: found → update that doc · not found → create
    else no doc_id and no search tool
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
- **Pre-flight (G12):** before the first side effect, check the settings (recipient alias, Drive folder if set), the tool mapping against `list_tools`, and the PII lint on both bodies. Any failure stops publishing before anything is created, so a config mistake can't leave a doc with no draft.
- **Duplicate guard (G13):** if a doc was created but the response was lost, a re-run would create it again. When the server offers a search tool, look up the exact title first. Without one, this risk is accepted.
- **Send-type tools:** the client refuses to start if the mapping points at any tool whose name contains `send`.
- **Argument and result mapping:** each `[tools."<op>"]` entry may add `args` (server argument name → a placeholder such as `$title`, `$markdown`, `$html`, `$text`, `$doc_id`, `$to`, `$folder_id`, or a literal) and `result` (where the doc id, URL or draft id sits in the tool's JSON reply). Without them, defaults and common field names are used. Unknown placeholders are a config error.
- **Built (Phase 4):** `publish/mcp_client.py` (`McpTools`: one `mcp.Client` per server over stdio or streamable HTTP, `list_tools` check, retries on rate limits and 5xx with 1/2/4 s backoff, an auth hint on 401/403-style errors), `publish/docs.py`, `publish/gmail.py` and `publish/pipeline.py` (pre-flight, then doc, then draft). The PII lint covers the note in the doc and in both email parts; the doc link is added by code afterwards, since URLs count as PII in review text. After the doc step the ids go to `manifest.json` and to the `runs` row (`doc_id`, `doc_url`, `draft_id`); after the draft the status becomes `published`. A re-compose keeps the week's ids, so publishing again updates the same doc.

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
  - Body: a short pointer (HTML and plain-text parts) with the week's end date, the review counts and the full doc link. The note itself stays in the Doc (owner's choice, 2026-12-19)
  - **Draft only.** The publisher has no code path that sends.

---

## 11. Orchestration, scheduling and idempotency

### CLI

```
pulse [--config-dir DIR] [-v] <command>
pulse ingest   [--since DATE] [--until DATE] [--source file|play_public]
pulse audit    [--fixtures-dir DIR ...]
pulse themes   discover [--sample-size N] [--seed N] [--force] | approve [--file PATH] | show | check [--reference PATH]
pulse classify [--allow-large] [--no-wait]
pulse eval     classify [--file tests/eval/classify_labeled.csv]
pulse compose  [--week 2026-W48]
pulse publish  --week 2026-W48 [--dry-run] [--force-new-draft]
pulse run      [--week 2026-W48] [--until ingest|classify|validate] [--dry-run] [--recompose]
```

Without `--week`, commands use the last complete ISO week in `Asia/Kolkata`.

### Schedule

Every **Monday at 09:00 IST** for the previous week. On Windows, `scripts/schedule_weekly.ps1` registers a Task Scheduler task that calls `scripts/run_weekly.ps1`; a missed start runs as soon as the PC is available. Elsewhere, use cron (README).

The pipeline runs on this machine, next to its database. Only the Google Workspace MCP server is hosted (Render), and `pulse publish` connects to it as an MCP client.

### What `pulse run` does, in order

1. Checks everything that could fail later, before fetching or paying for anything: publish settings, MCP mapping, bearer token, approved taxonomy, LLM credentials.
2. Looks at the week's note. Already published: stops, nothing to do. Already validated (a person checked it, or publishing failed last time): publishes that note unchanged. `--recompose` writes a new one instead.
3. Ingest, then refuses to go on if the week isn't fully stored. Warns if a stored review is dated in the future (RNK-09).
4. Classify. If a limit is reached or a batch is still processing, stops with exit code 3 instead of composing from partial data.
5. Compose and validate, then publish.

It ends with one `Run summary:` line: outcome, time per stage, review counts, words, tokens and cost, doc and draft actions. Exit codes: 0 done, 1 failed, 3 try again later (lock held, token limit reached, or batch still processing).

### Run log

Every writing command appends JSON lines to `data/logs/runs.jsonl`: start and end of each stage with status, seconds, counts, ids, token usage and cost. Never review text; error messages are PII-scrubbed first.

### Concurrency (G14)

Every command that writes takes an operating-system lock on `data/.lock` (`lock.py`). A second command exits straight away with code 3 and names the running one. The system releases the lock when the process ends, even after a crash, so there are no stale locks to detect. The file stays behind with the last holder's process id, command and start time; its presence means nothing by itself.

### Run manifest (`out/<week>/manifest.json`, also stored in `runs.manifest`)

```json
{
  "iso_week": "2026-W48",
  "window": { "from": "2026-11-23", "to": "2026-11-29" },
  "counts": { "play": 0, "classified": 0, "unassigned": 0 },
  "taxonomy_ver": 1,
  "top_themes": ["...", "...", "..."],
  "quote_review_keys": ["...", "...", "..."],
  "word_count": 0,
  "llm": [{ "stage": "classify", "...": "usage and cost, when pulse run did both" },
          { "stage": "compose", "model": "claude-opus-5-5", "prompt_ver": "compose-v1",
            "input_tokens": 0, "output_tokens": 0 }],
  "publish": { "doc_id": null, "doc_url": null, "draft_id": null },
  "status": "validated"
}
```

### Failure handling

| Failure | Behaviour |
| --- | --- |
| Another run is already in progress | Exit straight away without changing anything (G14). |
| No Play Store reviews for the window (missing or empty import) | Fail the run before any LLM call, with a clear message about which import is missing. |
| Salt missing or changed | Fail before ingesting anything (G3). |
| Too many reviews to classify | Stop before any LLM call unless `--allow-large` is passed (G2). |
| Not enough data for 3 themes or 3 quotes | Fail with "insufficient data" after the fallbacks in §8.3 and §8.4 (G7). |
| LLM rate limit or 5xx | SDK retries, then the stage retries. Batches are resumable by batch id. |
| LLM refusal | Server-side fallback. If it still fails, those reviews stay unassigned. |
| Validation fails after retries | Status `failed`, nothing published, note saved to `out/` for review. |
| Docs MCP call fails | Stop. No draft without a doc link. A re-run publishes the same validated note. |
| Gmail MCP call fails | The doc is already saved in the manifest. A re-run keeps that doc and adds the draft. |
| Disk full or database locked | Fail with the reason. The note, HTML and manifest are replaced together or not at all (OPS-06). |

---

## 12. Security and configuration

- **Secrets:**
  - The Groq key comes from `GROQ_API_KEY` in `.env`.
  - Anthropic credentials, when that provider is chosen, come from `ANTHROPIC_API_KEY` or an `ant auth login` profile.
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
| **M2** | Themes and classification | Approved taxonomy of 3–5 themes, at least 80% of reviews assigned, eval accuracy recorded |
| **M3** | Compose and validate | A valid note of 250 words or fewer for a real week, verbatim check green |
| **M4** | Publish through MCP | A doc and a draft created through MCP, re-run is idempotent |
| **M5** | Schedule and hardening | Weekly schedule live, failure paths tested |

---

## 14. Requirements traceability

| Brief requirement | Where it's met |
| --- | --- |
| Reviews from the last 8–12 weeks (rating, title, text, date) | §5 ingestion, 12-week rolling corpus |
| Public exports only, no ToS-violating automation | §5.2 file import by default, public reader off by default |
| At most 5 themes | §8.1 discovery with `minItems: 3`, `maxItems: 5` and a human gate |
| Top 3 themes in the note | §8.3 ranking, §8.6 structure check |
| 3 real, verbatim quotes | §8.4 candidates, §8.6 verbatim validator, quotes printed from stored text (§8.5) |
| 3 action ideas grounded in themes | §8.5 schema (`theme_id` on each action), §8.6 check |
| Scannable, 250 words or fewer | §9 template, §8.6 length check |
| No PII in any artifact | §6 six-layer privacy, §8.6 PII lint |
| Google Docs through MCP | §10 publisher, tool mapping in `mcp.toml` |
| Gmail draft through MCP | §10 publisher, draft only |
| No bespoke OAuth or REST for Google | §10.1, auth lives in the MCP servers |

**Added after v1 (Phase 6, 2026-12-19):**
- `analyze/trends.py` and `dashboard.py`: `pulse dashboard` writes a static, self-contained `out/dashboard.html` from a read-only connection. Counts and averages only.
- `site.py` and `web/site.html`: `pulse site` writes `out/site.html`, one interactive page for the web with the weekly note, filters and the text of detailed reviews. Every text must pass the PII lint, the name check and a stricter web-only rule (titles, common first names, numbers of 7 or more digits); one that fails keeps its stars and theme but loses its text. Review keys and tokens are never in the page. It can't publish: "Draft in Gmail" only opens a compose window in the visitor's own Gmail, and MCP publishing stays in `pulse run`. The hosted copy is a snapshot on GitHub Pages. `publish/site.py` refreshes it after a published run when `[publish] site_repo` is set: it audits the page (a finding blocks the push), resets its own clone in `data/site-repo`, changes only `docs/index.html` and pushes. This plain `git push` is the one publishing step outside MCP; Docs and Gmail stay MCP-only. Motion (spring hovers, squash and stretch, the mascot Pip) is decoration: nothing waits for it to be readable, and it is off when the visitor's system asks for reduced motion.
- `publish/index.py`: `pulse index` keeps one Google Doc linking to every published week. Its doc id is in the `meta` table (`index_doc_id`), so its link never changes. Updated after each publish when `[publish] index_doc = true`; a failure only warns.
- `analyze/refresh.py`: `pulse themes refresh` compares a new proposal with the approved taxonomy by review, not by theme name.

---

## 15. Open decisions

| # | Decision | Proposed default |
| --- | --- | --- |
| 1 | How to obtain Play Store reviews without owner access | **Settled 2026-12-05:** the `play_public` listing reader (§5.2), chosen by the project owner. `file_import` stays available for exports. |
| 2 | Implementation language | Python 3.12 |
| 3 | Which Google Docs and Gmail MCP servers to use, and run mode A or B | Mode A for the course demo, Mode B for scheduled runs |
| 4 | One doc per week, or one living doc | One doc per week |
| 5 | Draft recipient | A personal alias, set in `settings.toml` and never committed if personal |
| 6 | Hindi and Hinglish reviews | **Settled 2026-12-05:** analysis uses English reviews with more than 8 words only (§8.0). Hindi, Hinglish and emoji-only reviews are stored but not themed or quoted. |
| 7 | When to add App Store reviews | Deferred; revisit after M5 (§5.1) |

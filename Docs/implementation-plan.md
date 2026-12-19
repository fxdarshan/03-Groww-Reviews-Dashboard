# Implementation Plan — Groww Weekly Review Pulse

> Built from [problem-statement.md](problem-statement.md) (what) and [architecture.md](architecture.md) (how). This file covers **in what order, and how we know each step is done**. If this plan and the architecture disagree, fix the architecture first, then this plan.

**Status:** Draft v1 · **Last updated:** 2026-12-19 · **Scope:** Play Store reviews only (App Store deferred)

---

## Phase overview

| Phase | Name | Milestone | Rough effort* | Status |
| --- | --- | --- | --- | --- |
| 0 | Project setup | — | 1 day | Done |
| 1 | Ingest, privacy and store | M1 | 3 days | Done (2026-12-05): 10,761 real reviews over 12 weeks, audit clean |
| 2 | Themes and classification | M2 | 4 days | Done (2026-12-19): themes approved, 99% on the labelled set, 92% of W46–W50 assigned. Weeks W39–W45 still to classify with `pulse classify` |
| 3 | Rank, quotes, compose and validate | M3 | 4 days | Done (2026-12-19): first real pulse (2026-W50) validated at 167 words; the human check of the first 2–3 pulses is under way |
| 4 | Publish through MCP | M4 | 3 days | Done (2026-12-19): the W50 Doc and Gmail draft were created through MCP, and a re-run changed nothing |
| 5 | Schedule and hardening | M5 | 2 days | Built and scheduled (2026-12-19); finishes after two Monday runs (2026-12-21 and 2026-12-28) |
| 6 | Dashboard, index doc, theme refresh | — | — | Built (2026-12-19); App Store reviews stay deferred (out of scope in the brief) |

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
| 3 | Which Google Docs and Gmail MCP servers, Mode A or B | Phase 4 | **Settled 2026-12-19:** this repo's `google-workspace-mcp` (v2) hosted on Render, Mode B (`pulse publish`); Mode A stays available for demos |
| 4 | One doc per week or one living doc | Phase 4 | One doc per week |
| 5 | Draft recipient alias | Phase 4 | Personal alias in `settings.toml`, not committed if personal |
| 8 | LLM provider | First real run | **Settled 2026-12-19:** Groq `openai/gpt-oss-120b` on the free plan, capped at 180,000 tokens a day; Claude stays as an option |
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
6. **Eval set** (`tests/eval/classify_labeled.csv`, `pulse eval classify`): 113 synthetic reviews from `scripts/make_eval_set.py`, labelled with the reference ids (Phase 3 "Theme clustering strategy"), 13 of them overlap cases for the inclusion rules and 12 that should stay unassigned. Relabel it if the approved ids differ. The command reports accuracy, unassigned rate and a per-theme confusion table.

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

**Depends on:** the Phase 2 real run (approved themes plus `pulse classify`). Phase 3 can be built and tested offline before that, with synthetic fixtures and the `FakeLLM` from Phase 2. Only the exit criteria need the real run.

**How the reviews were cleaned (input to Phase 3).**

| Step | Reviews left |
| --- | --- |
| Fetched from the public Play listing (12 weeks, 13 Sep – 5 Dec 2026), PII scrubbed at ingest (11 redacted) | 10,761 |
| Tagged English (drops 325 emoji-only or unknown, 275 Hinglish, 97 Hindi) | 10,064 |
| More than 8 words (drops 8,673 short reviews; 4,491 are a single word) | 1,391 |
| At least 90% Latin letters | **1,387**: the analysis corpus that Phase 3 ranks and quotes from |

**What reading the cleaned reviews shows (a sample of 30 from `2026-W48`, read 2026-12-06).** These problems come from real text, so the quote rules below handle them. No review text is copied here.

- **Some Hinglish passes the English tag.** About 1.8% of the corpus uses common Hindi words in Latin script. The tagger labels these `en`. Quote candidates get a stricter Hinglish-word check, so every quote reads as English (QTE-09).
- **Some reviews name a real person**, for example a person in a news story. The name filter must catch capitalised name pairs that aren't product terms. Honorific patterns alone would miss these (QTE-11).
- **Serious accusations against the company are common in 1★ reviews.** These include "rigged", "manipulates prices", "stole money" and "scammers", beyond "fraud" and "scam". All of them count toward the one-per-pulse cap (QTE-14).
- **Redaction placeholders appear inside text** (for example a ticket number shown as `[redacted]`). An excerpt must not include a placeholder.
- **Many reviews are run-on.** 34% have no sentence punctuation, 8.6% have repeated punctuation ("......", "!!!"), and typos are common. Quotes keep the typos (QTE-03). When an excerpt starts or ends mid-sentence, the renderer adds "…" outside the quote marks, taken from data and never from the model.
- **Generic praise is common.** 236 corpus reviews are 5★ with fewer than 15 words ("awesome, runs smoothly"). They are valid but say little. Candidate order prefers reviews that name a feature, flow or problem.
- **Off-topic reviews exist**, such as advice to avoid the stock market or a request for a city office. These should come back unassigned from Phase 2, so they never become candidates.
- **Topics seen in the sample:** delays on US-stock and forex transfers, F&O and MCX chart glitches during expiry, brokerage and hidden charges, support that doesn't respond, privacy and data-sharing worries, update fatigue, and praise for ease of use and mutual fund SIPs. These are a sanity check for the approved taxonomy, not the taxonomy itself.
- **Amounts and durations appear in quotes** ("13 days", "1000 dollars") in 3.2% of reviews. Digits are allowed inside quotes. The no-digits rule (CMP-03) applies only to model-written text.

**What the stored reviews say in numbers (analysed 2026-12-06 from `data/pulse.db`).** These are aggregate numbers only. Real review text stays in `data/`.

| Finding | Number | What it means for Phase 3 |
| --- | --- | --- |
| Analysis-corpus reviews per full week, W38–W48 | 82–151, median 110 | Above the 30-review fallback in every full week. The 2- and 4-week fallbacks only fire for partial weeks (W37 has 12 corpus reviews), so tests cover them but real runs rarely use them. |
| Average rating, all reviews vs the analysis corpus | ★4.35–4.49 vs ★2.68–3.10 | Short reviews are mostly 5★ ("good app"), so the detailed reviews skew negative. A header showing only the corpus average would mislead Leadership. The header shows both numbers, each labelled (task 1). |
| 1–2★ share of the corpus, per week | 41–55% | Complaints lead the themes. The quote rating-spread rule (one non-negative quote where one exists) keeps the page from reading as all complaints. |
| Corpus reviews that are 40–300 characters, unredacted | 1,172 of 1,387 (85%), 67–125 a week | Plenty of quote candidates. The QTE-01 relaxation path is a fallback for unusual weeks, not the normal path. |
| Corpus reviews longer than 300 characters | 203 (15%), max 500 | These are often the most specific reviews. They become candidates with an excerpt cap instead of being dropped (task 2). |
| Words in a 40–300 character review | median 18, p75 28, max 57 | Three whole long reviews would use about 170 of the 250 words. Excerpts are capped at 25 words, and 70% of candidates fit whole. |
| Redacted reviews in the corpus | 8 | "Unredacted first" almost never removes a candidate. |
| Exact duplicates / near-duplicate pairs (3-word-shingle Jaccard ≥ 0.6) among candidates | 0 / 1 | Near-duplicate filtering is cheap. Keep it as a guard. |
| Profanity or abuse among candidates | 6 (0.5%), all 1★ | Excluding them costs nothing (QTE-08). |
| "Fraud", "scam", "cheat" or "loot" among candidates | 44 (3.8%), almost all 1★ | Product-level complaints are allowed (QTE-11), but at most one per pulse, ranked below candidates that describe a specific problem. |
| Instruction-like text, URLs | 0, 0 | Keep the guards, but they don't shape the candidate pool. |
| Two capitalised words in a row ("Mutual Fund", "Groww Team", "Customer Support") | 92 (7.8%) | A naive capitalised-name filter would drop many good candidates. The name filter uses an allowlist of product and domain terms plus honorific patterns ("Mr", "sir", "named"), which match only 3 candidates (task 2). |
| Candidates containing emoji | 103 (8.8%), mostly 5★ | Quotes stay verbatim, emoji included. Emoji-only tokens don't count as words (CMP-02). |
| Keyword proxy for theme size (not the real taxonomy) | 5–37% of a week; week-over-week change median 1–3.5 pts, max 12.6 pts | At 10–50 reviews per theme per week, small moves are noise. Show "=" when the change is under 3 points, and flag a spike only when the theme also has at least 10 reviews (task 1). |
| App version present | 86% of the corpus | Not used in the v1 note. |

**First real target week:** `2026-W48` (23–29 Nov 2026), the last complete week as of 2026-12-06 in Asia/Kolkata. It has 760 reviews, 104 in the analysis corpus, and 91 quote-length candidates. W49 is partial until the next ingest.

### Theme clustering strategy (analysed 2026-12-12 from `data/reviews_clean.json`)

Ranking can only be as good as the themes behind it. This section sets the reference taxonomy that the Phase 2 discovery output is judged against at the approval gate.

**Input.** `data/reviews_clean.json` is the analysis corpus exported from `data/pulse.db`: 1,387 English reviews with more than 8 words, PII scrubbed at ingest, dated 13 Sep – 5 Dec 2026. Each entry has `review_key`, `date`, `week`, `rating`, `text` and `was_redacted`. The file is git-ignored and is never committed. The analysis used keyword rules, not Claude, so its numbers are a **proxy** to check the real classification against, not the classification itself.

**What reviewers talk about.** These are keyword hits; one review can hit several areas.

| Area | Signals | Reviews | Avg ★ | 1–2★ |
| --- | --- | --- | --- | --- |
| Trading and execution | orders, charts, F&O, expiry, stop loss, square-off, glitches while trading | 513 (37%) | 2.7 | 51% |
| Ease of use (praise) | "user friendly", "easy to use", "easy to understand", clean interface, beginners | 371 (27%) | 4.3 | 12% |
| App stability and login | crashes, login, OTP, slow, loading, "not working", bad updates | 318 (23%) | 2.3 | 62% |
| Customer support | "customer support / care / service", no response, tickets, chat | 224 (16%) | **1.7** | **79%** |
| Money movement | add money, withdrawals, refunds, bank, US-stock and forex transfers | 186 (13%) | 2.2 | 66% |
| Charges and fees | brokerage, "charges high", hidden charges, AMC, GST | 186 (13%) | 2.4 | 61% |
| Mutual funds and SIP | mutual funds, SIPs, NAV, redemption | 166 (12%) | 3.2 | 37% |
| Trust and privacy | fraud, scam, rigged, data leaks, privacy | 121 (9%) | 1.9 | 77% |
| KYC and account | KYC, verification, PAN, Aadhaar, demat or bank account linking | 71 (5%) | 2.0 | 70% |

- **Overlap is the norm.** 56% of reviews touch two or more areas. The biggest overlaps are stability with trading (139 reviews), ease of use with trading (125), and charges or support with trading (80 each). Classification is single-label, so the inclusion rules must say which area wins (below).
- **About 14% fit no area.** That's 201 reviews, mostly generic 5★ praise (96) and vague 1★ anger (65, for example "worst app ever"). These should stay unassigned rather than force a theme.
- **Nine areas must become at most five.** The brief caps themes at 5, and three areas are too small to stand alone: KYC (5%), trust (9%) and mutual funds (12%).

**Three ways to cut it to five**, compared on the proxy:

| Option | Themes | Assigned | Weekly top 3 (11 full weeks, W38–W48) |
| --- | --- | --- | --- |
| A. Problems only | reliability · trading and investing · money and account · charges · support | 75%: fails the 80% target | trading 11, money 10, support 9, reliability 3 |
| B. Praise in, charges merged with support | ease of use · reliability · trading and investing · money and account · charges and support | 86% | money 11, trading 11, charges-and-support 10 |
| **C. Praise in, support kept separate (recommended)** | ease of use · app and trading reliability · money and account · customer support · charges and fees | **84%** | reliability 11, money 10, support 9, ease of use 2, charges 1 |

**Recommendation: option C**, as the reference for the approval gate:

1. **`app_trading_reliability`** — the app or a trade fails: crashes, login and OTP, slowness, glitches, orders or charts that fail, problems during F&O expiry, broken updates.
2. **`money_account`** — money and account access: adding money, withdrawals, refunds, US-stock and forex transfers, bank linking, KYC and account opening. Money-related "fraud" claims go here.
3. **`customer_support`** — the support experience itself: no response, canned replies, closed tickets. This is the most negative area (★1.7, 79% 1–2★) and the one the Support audience owns.
4. **`charges_fees`** — brokerage, hidden or high charges, AMC, GST, pricing compared with other brokers.
5. **`ease_of_use`** — what users value: a simple interface, beginner friendly, a smooth mutual fund and SIP experience. This is the only positive theme. Without it the corpus can't reach 80% assigned, and the note loses its balance.

Why not A or B: A leaves a quarter of reviews unassigned. B mixes two owners (Product for charges, Support for service) in one theme, which makes its action ideas vague.

**Inclusion rules for overlaps** (these go into the approved `themes.yaml`):
- A technical failure wins over the feature it happened in: an order that failed because the app hung → `app_trading_reliability`.
- The root problem wins over the follow-up: money stuck plus no reply from support → `money_account`. A review goes to `customer_support` only when the support experience is the main complaint.
- Praise that names a specific problem area goes to that area. Pure praise → `ease_of_use`. Vague anger with no topic → unassigned.
- Feature requests (more chart tools, more watchlist capacity) → `app_trading_reliability`, as trading-screen gaps.

**Built (2026-12-12).**
- `config/themes.reference.yaml`: option C with descriptions and inclusion rules, plus a `reference` block with the proxy shares, a 5-point tolerance and the 14–20% unassigned range. `pulse themes approve` ignores the block, so the file can be approved as is: `pulse themes approve --file config/themes.reference.yaml`.
- `pulse themes check [--reference PATH]` (`analyze/reference.py`): after `pulse classify`, prints each theme's count and share next to its reference share, flags gaps over 5 points (with direction) and unassigned outside 14–20%, and exits 1 if anything is flagged. Counts only, never review text.
- `tests/eval/classify_labeled.csv`: the eval set described in Phase 2, labelled with these ids.
- 17 tests in `tests/test_reference.py`; the suite is at 260.

**How this feeds the pipeline.**
- **Phase 2 (real run):**
  - Run `pulse themes discover` as built.
  - At the approval gate, compare the proposal with option C. Accept it, or edit `themes.proposed.yaml` toward C (ids, descriptions and the inclusion rules above) before `pulse themes approve`.
  - Changing the seed areas in the prompt instead would mean `discover-v2`. That's not needed unless the proposal is far off.
- **Classification check:**
  - After `pulse classify`, run `pulse themes check` to compare each theme's share with the proxy shares. They should land within about 5 points, with 14–20% unassigned.
  - A large gap means the inclusion rules are unclear. Read 20 reviews from that theme before tuning.
  - The 113-review synthetic eval set (`tests/eval/classify_labeled.csv`) is labelled with the option C ids; relabel it if the approved ids differ.
- **Ranking (task 1):**
  - Applying the inclusion rules in order (root problem first), the proxy shares are reliability 31%, money and account 24%, ease of use 14%, charges 10%, customer support 7%, unassigned 14.5%. Support shrinks because most support complaints follow a money or app problem and go to that root theme.
  - So the weekly top 3 (W38–W48) is reliability and money every week, then ease of use in 8 of 11 weeks, charges in 2 and support in 1. The table above (support counted first) overstated support. Week-over-week change and the spike flag carry most of the weekly news.
  - The positive voice reaches the page through `ease_of_use` in most weeks and through the quote rating spread (task 2).
  - If Support needs its own line every week, that's a scope decision (rank support separately, or loosen the root-problem rule), not a classifier fix.
  - Keep ranking by count for v1, since the brief asks what users talk about most. A "biggest mover" call-out is a candidate for later, not v1.
- **Taxonomy drift:** with a frozen taxonomy, a new issue (an outage, a policy change) first shows up as a rise in unassigned reviews. The existing 20% unassigned warning is the trigger to re-run discovery.

### Word budget

The template must leave room under 250 words. These budgets are enforced by the validators with specific error messages, and the prompt states them:

| Part | Budget (words) |
| --- | --- |
| Header line (counts, ratings, basis) | about 12 |
| Section headings | 7 |
| 3 theme lines (name, share, change, rating) | about 18 |
| 3 theme summaries | ≤ 15 each, 45 |
| 3 quotes plus attribution | ≤ 25 + 3 each, 84 |
| 3 actions (title plus rationale) | ≤ 18 each, 54 |
| Footer | about 7 |
| **Total** | **about 227**, leaving about 20 words of slack |

### Tasks

1. **Ranking** (`analyze/rank.py`):
   - Weekly stats come from the **assigned analysis-corpus reviews** in the active taxonomy. For each theme, compute `count_W`, `share_W` (of classified corpus reviews), `avg_rating_W`, `negative_share_W` (1–2★), `delta_wow` and a 4-week trend.
   - Pick the top 3 by count, breaking ties by lower average rating and then by `theme_id` (RNK-05).
   - Apply the not-enough-data fallbacks from architecture §8.3: 2 weeks, then 4 weeks, then fail with "insufficient data" (RNK-03, RNK-04). Flag any widened window.
   - Week-over-week change: "new" when the theme had no reviews last week (RNK-01, RNK-02), "=" when the change is under 3 points, otherwise ▲ or ▼ with whole points.
   - Spike flag (RNK-11): the share is at least 2× the 4-week average **and** the theme has at least 10 reviews this week.
   - Header stats: the week's total Play Store reviews and their average rating, then the number of detailed reviews analysed and their average rating, each labelled. This keeps the note honest about the corpus skew (RNK-10).
   - Use the ISO year and week, computed in Asia/Kolkata (RNK-06..08).
2. **Quote candidates** (`compose/quotes.py`): up to 8 for each top theme, from the analysis corpus. Because the corpus is English only, Hindi, Hinglish and Devanagari are excluded by construction (QTE-09).
   - Eligible: 40–500 characters, unredacted first, not a near-duplicate of another candidate (3-word-shingle Jaccard ≥ 0.6), no profanity, abuse or instruction-like text, and no common Hinglish words (a short word list such as "hai", "nahi", "bhi", "kya").
   - Reviews over 300 characters, or over 25 words, are allowed, but the excerpt the model picks must fit the quote cap.
   - **Name filter:** honorific and "named" patterns, plus capitalised-word pairs that aren't on an allowlist of product and domain terms (Groww, Mutual Fund, Customer Support, F&O, SIP, IPO, Zerodha and others; kept in code and extended as needed). A hit excludes the review (QTE-11, PII-05).
   - Order: specific, detailed reviews first (ones that name a feature, flow or problem), and generic praise under 15 words last. At most one accusation-style review per pulse ("fraud", "scam", "rigged", "manipulate", "stole", "cheat", "loot"). The set spans ratings where possible, with at least one non-1★ candidate if the theme has one (QTE-02).
   - Relaxation order when fewer than 3 qualify (QTE-01): allow redacted text, then widen to 4 weeks. Still fewer than 3 means the run fails.
3. **Composition** (`compose/note.py`, prompt `compose-v2`): effort `high`, structured output of 3 themes (`theme_id`, `summary`), 3 quotes (candidate `id` plus `excerpt`) and 3 actions (`title`, `rationale`, `theme_id`). The theme's name on the page comes from the taxonomy, so the model writes no headline.
   - The prompt gets the stats table, the candidates as JSON lines with short ids (`q1…q24`, mapped back in code, as in Phase 2), the audiences, and the word budgets above. Review text is marked as data, never instructions.
   - Refusals and cut-off replies are handled as in CLS-05 and CLS-06 (CMP-08).
4. **Renderer** (`compose/render.py`): code fills the fixed template from architecture §9 and writes `pulse.md` and `pulse.html`.
   - Counts, ratings, arrows, the window label and attributions (★ rating, Play Store, week) come from data, never from the model.
   - Quotes are printed from the **stored review span** the excerpt matched, not the model's string (QTE-05). When the span starts or ends mid-sentence, the renderer adds "…" outside the quote marks.
   - All model text is escaped for Markdown and HTML, and links are stripped (QTE-10, CMP-06).
5. **Validators** (`compose/validate.py`), each returning a specific, actionable message:
   - Structure: exactly 3 of each, themes in the top 3, each action tied to one of them, 3 different reviews, no repeated action titles (CMP-04, CMP-05, QTE-06, QTE-07).
   - Verbatim: after NFC, whitespace and quote-character normalization, the excerpt is a substring of the stored text on word boundaries (QTE-03..05). An excerpt is 6–25 words and contains no `[redacted]` placeholder.
   - Field budgets: summary ≤ 15 words, action title plus rationale ≤ 18 words.
   - Attribution: store, rating and week only.
   - Word count: 250 or fewer, counting whitespace-separated tokens of the rendered body. Symbol-only tokens and the title line don't count (CMP-01, CMP-02).
   - Model text: no digits or `%`, English only, and no likely personal names (CMP-03, CMP-07).
   - PII lint, reusing the Phase 1 `lint`.
6. **Retry loop:** if a validator fails, send the specific errors back to the model, up to 2 retries. After that, mark the run `failed` and keep the draft in `out/` for inspection.
7. **Runs and manifest:** each compose adds a row to `runs` with its status (`validated` or `failed`). `manifest.json` records the week and window (and whether it was widened), the taxonomy version, the corpus filter settings, the model, `compose-v1`, the retries used, token usage and cost, and the candidate keys. It never records review text.
8. **Commands:** `pulse compose [--week 2026-W48]` (default: the last complete week; an incomplete week is refused) writes `pulse.md`, `pulse.html` and `manifest.json` to `out/<week>/`. A failed run writes `draft.json` (and `pulse.failed.md` when it got as far as rendering) and deletes any stale `pulse.md`. `pulse run --until validate` chains ingest, classify and compose. `--dry-run` makes no MCP calls; tests swap in recorded LLM responses, so CI makes no network calls.

### Tests

Named after their edge-case IDs (`test_RNK_..`, `test_QTE_..`, `test_CMP_..`), on synthetic fixtures only.

- Validators: crafted pass and fail cases, including a paraphrased quote that must fail, a 251-word note that must fail, a planted email address that must fail, an excerpt cut mid-word, a 26-word excerpt, and a summary with a digit.
- Ranking: fixtures with known counts, tie-break cases, the small-week fallback, the "new" and "=" cases, a spike under and over 10 reviews, and ISO week 53.
- Quote candidates: the product-term allowlist (no false "name" hits on "Mutual Fund" or "Customer Support"), a made-up capitalised person name excluded, honorific names excluded, profanity excluded, a Hinglish review tagged `en` excluded, at most one accusation-style quote, generic praise ranked last, and the relaxation order.
- Renderer and validator: an excerpt holding `[redacted]` fails, and a mid-sentence span gets "…" outside the quote marks.
- Renderer: a golden-file test on a fixed JSON input, plus escaping of Markdown and HTML in quotes.
- End to end: `pulse run --until validate --dry-run` on synthetic fixtures produces a valid pulse with no network calls (recorded LLM responses).

**Build result (2026-12-06).**
- **Modules:** `analyze/rank.py`, `compose/quotes.py`, `compose/note.py`, `compose/render.py`, `compose/validate.py` and `compose/pipeline.py`, plus the `name_hits` heuristic in `privacy/scrub.py`.
- **Tests:** 56 new tests in `tests/test_compose.py`, including a golden file at `tests/golden/pulse_2026-W48.md` (153 words), bringing the suite to 243. All pass offline.
- **Real-data check:** on `2026-W48`, 100 of 104 analysis-corpus reviews pass the candidate filters. The rest are 2 Hinglish, 1 too long and 1 name.
- **Still to do:** the first real pulse, the human check and the cost record all need the Phase 2 real run first (credentials, approved themes, `pulse classify`).

### Human quality check

Review the first **2–3 real pulses** (starting with `2026-W48`) against this rubric before moving on:

- Do the themes match what the raw reviews say?
- Are the quotes representative rather than cherry-picked?
- Are the actions concrete, and something Product or Support could act on this sprint?
- Does the header make the corpus skew clear? (All reviews average about ★4.4, while detailed reviews average about ★2.9.)

Tune the `compose` prompt and bump its version if not.

### Exit criteria (M3)

- A valid pulse of 250 words or fewer for `2026-W48` (or a later complete week), with all validators green.
- `pulse audit` is clean over `out/`.
- The human quality check passes.
- The compose cost for one week is recorded (expected to be well under $0.50: one call of about 10k input tokens, plus any retries).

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
5. **Gmail publisher** (`publish/gmail.py`): create a draft to the configured alias, with the subject from architecture §10.3 and a short body with the review counts and the full doc link (until 2026-12-19 it held the full note). Skip it if the manifest already has a `draft_id`, unless `--force-new-draft` is passed. The publisher has **no send code path**.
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

**Build result (2026-12-13).**
- **Modules:** `publish/mcp_client.py` (`McpTools`), `publish/docs.py`, `publish/gmail.py`, `publish/pipeline.py`; `pulse publish` and the full `pulse run` in `cli.py`. `config/mcp.toml` bindings gained optional `args` (placeholders such as `$title`, `$markdown`, `$to`) and `result` (paths to ids in the reply), so any server's argument shapes can be mapped without code.
- **Behaviour:**
  - Pre-flight before any MCP call: a validated compose for the week, a recipient, a Drive folder when the mapping uses `$folder_id`, and the PII lint on the note in the doc and both email parts.
  - Then the doc (update by manifest id, else search by exact title when mapped, else create; deleted docs are recreated with a warning), saved to the manifest and `runs` straight away, then the draft (skipped when one exists unless `--force-new-draft`). The status becomes `published`.
  - Rate limits and 5xx get 3 retries with backoff; auth-style errors get a re-authenticate hint and no retry.
  - A re-compose keeps the week's doc and draft ids.
- **Tests:** 28 in `tests/test_publish.py` against in-memory stub MCP servers built with the `mcp` SDK (PUB-01..12, the Gmail-failure re-run, custom mappings, and a scan for Google secrets), plus the CLI and an end-to-end `pulse run --dry-run`. The suite is at 288.
- **Server chosen (2026-12-19, Decision 3):** this repo's `google-workspace-mcp/`, upgraded to v2 with `create_google_doc`, `replace_google_doc_content`, `find_google_docs` and `create_gmail_draft` (Markdown becomes Docs headings and bold), and hosted on Render. `config/mcp.example.toml` maps all four operations to it. `[servers.x] bearer_token_env` names the `.env` variable holding the server's token (sent as `Authorization: Bearer`, https or localhost only), `timeout_seconds` (default 120) covers Render's cold start, and a 401 gets a "check the token" hint. Checked live against the server running locally in HTTP mode: the right token connects and finds every mapped tool; a wrong one is refused with the hint.
- **Still to do (exit criteria):** (server v2 is live on Render with the new Google sign-in since 2026-12-19, checked with a read-only title search) `PULSE_MCP_TOKEN` is in `.env`; what's left is one real publish once the first real pulse is validated (Phases 2–3 real run, blocked on `GROQ_API_KEY`).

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

**Build result (2026-12-19).**
- **`pulse run`:** checks settings, token, taxonomy and credentials before fetching or paying; never composes from a half-finished batch; does nothing for a published week; and publishes an already validated note unchanged (`--recompose` to rewrite). Details in architecture §11.
- **Publishing** goes through this repo's Google Workspace MCP server on Render: `find_google_docs`, `create_google_doc`, `replace_google_doc_content` and `create_gmail_draft`. The pipeline is the MCP client and stays on this machine with its database.
- **Lock (`lock.py`):** an operating-system lock on `data/.lock` for every writing command, released automatically on a crash. This replaces the 2-hour stale-lock rule.
- **Observability (`runlog.py`):** `data/logs/runs.jsonl`, classify and compose usage in the manifest, and the `Run summary:` line.
- **Schedule:** `scripts/schedule_weekly.ps1` (register, `-Preview`, `-Status`, `-Remove`) and `scripts/run_weekly.ps1`. **Registered 2026-12-19** for Mondays at 09:00 IST; the first run is 2026-12-21.
- **Tests:** 31 in `tests/test_run.py`, covering every row of the failure table, plus the lock (including a killed process), a full disk and a wrong clock. The suite is at 378 with the Groq and Phase 6 tests.
- **Groq (2026-12-19):** free-plan client with a daily token budget, pacing from the rate-limit headers, and classification that saves each request and resumes after a limit (architecture §8.7). Covered by `tests/test_groq.py`.
- **First real run (2026-12-19), published as a Google Doc and Gmail draft the same day:**
  - `pulse eval classify` on Groq: **99%** (112 of 113 synthetic labelled reviews; target 85%).
  - 2026-W50 composed and validated: 831 reviews, 108 analysed, 167 words, audit clean.
  - Tokens: about 55,000 to classify 542 reviews, then 7,500 to 23,000 to write a note. Expect 20,000 to 35,000 in a normal week.
  - `pulse themes check` flags three rows against the 12-week reference (which used a keyword proxy): `ease_of_use` 29% (reference 14%), `money_account` 12% (24%), unassigned 8% (14%). Reading the W50 reviews showed some short generic praise counted as `ease_of_use`, so that share is probably a little high. Open: tighten that rule in a taxonomy v2.
  - Fixed on the way: a crash when Windows output is piped, empty replies caused by reasoning using the whole output allowance, summaries built on one unusual review (CMP-11), and quotes cut mid-sentence (QTE-17).
- **Still to do (exit criteria):** the human check of the first published Doc and draft, then watch two Monday runs.

### Exit criteria (M5)

- **Two consecutive weekly runs** complete on schedule. The only manual step allowed is dropping the export file.
- Every failure path has a test, and a failed run publishes nothing.
- `pulse audit` is clean across the database and all of `out/`.

---

## Phase 6 — Dashboard, index doc and theme refresh

**Build result (2026-12-19).** Three of the four items below are built, with 13 tests in `tests/test_phase6.py`.

- **Dashboard (`pulse dashboard`):** writes `out/dashboard.html`, one page with weekly volume, ratings, theme shares and 1–2★ share by app version. It opens the database read-only, loads nothing from the network and holds no review text. `pulse run` refreshes it after publishing, and a dashboard error never fails the run. Weeks that aren't fully classified are gaps, not zeros.
- **Living index doc (`pulse index`):** one Google Doc linking to every published week, rebuilt from the database each time. Off by default; `[publish] index_doc = true` updates it after every publish. Needs the MCP server's `[text](https://...)` link support, added the same day. **Created for real on 2026-12-19**; a second run updated the same doc.
- **Taxonomy refresh (`pulse themes refresh`):** samples reviews again, proposes themes and compares them with the approved ones by where the reviews sit today (matches, new, missing, split). It changes nothing until `pulse themes approve`. Groq samples 60 reviews so the request fits its free plan; `pulse themes discover` now works on Groq too. **Not yet run against the real API.**
- **Public web dashboard (`pulse site`):** an interactive page with a Weekly pulse tab and an Explore tab, live at https://fxdarshan.github.io/groww-review-pulse-site/. `[publish] site_repo` makes every published run update it; a page that fails the PII audit is never pushed. Tests in `tests/test_site.py`.
- **App Store reviews:** not built. The brief puts them out of scope for now (Decision 7).

The original list:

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
| LLM cost grows | Budget | Groq's free plan, a daily token cap in code, only new reviews classified, and usage tracked in the manifest. |

---

## Definition of done (v1)

- [x] Every weekly pulse has the top 3 themes, 3 verbatim quotes and 3 action ideas, in 250 words or fewer.
- [x] Themes come from an approved taxonomy of 3–5 themes.
- [x] The pulse is in a Google Doc, and a Gmail draft to self or an alias links to it, both created **through MCP**.
- [x] No PII in the database, outputs, docs, email, logs or git history.
- [x] Reviews come from public sources only (the logged-out Play listing, Decision 1).
- [ ] The pipeline runs weekly on a schedule (first two Monday runs pending), is idempotent per week, and fails closed.

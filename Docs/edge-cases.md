# Edge Cases — Groww Weekly Review Pulse

> Companion to [problem-statement.md](problem-statement.md), [architecture.md](architecture.md) and [implementation-plan.md](implementation-plan.md). This file lists the corner cases the pipeline must handle and **what it should do** in each one.

**Status:** Draft v1 · **Last updated:** 2026-11-30 · **Scope:** Play Store reviews only

---

## How to use this file

- Each case has a stable **ID** (for example `ING-03`). Name its test after it, such as `test_ING_03_missing_required_column`, so every case can be traced to a test.
- **Where** names the module from architecture §4 that owns the behaviour. **Phase** is the phase in the implementation plan where it gets built and tested.
- The rule that settles any unclear case: **fail closed**. When in doubt, stop the run and publish nothing, rather than publishing something wrong or something that leaks PII.
- Cases marked **[gap]** needed a design decision that the first draft of `architecture.md` didn't cover. All 14 are now settled in architecture v1.1. §12 shows where each one went.

---

## 1. Import file and ingestion

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| ING-01 | No import file in `data/imports/play/` for the run | Fail before any LLM call. The error names the folder and the week. | `file_import.py` | 1 |
| ING-02 | The file exists but has no rows inside the window | Fail with "0 reviews in window", including the dates checked | `file_import.py` | 1 |
| ING-03 | A required column (`rating`, `text`, `date`) is missing | Fail and name the missing column, plus the configured mapping | `file_import.py` | 1 |
| ING-04 | An optional column (`title`, `app_version`) is missing | Continue and store `NULL` | `file_import.py` | 1 |
| ING-05 | Encoding is UTF-8 with BOM, UTF-16 (Excel export) or Windows-1252 | Detect the BOM or encoding and decode correctly. If bytes can't be decoded, fail and give the row number. | `file_import.py` | 1 |
| ING-06 | A CSV field contains commas, quotes or line breaks | Parse it with a real CSV parser, never by splitting lines | `file_import.py` | 1 |
| ING-07 | Rating is `0`, `6`, `4.5`, blank or `"5 stars"` | Read `"5 stars"` as 5. Skip anything still outside whole numbers 1–5 and count it as `skipped_bad_rating`. | `file_import.py` | 1 |
| ING-08 | The date format is ambiguous (`03/04/2026`) | Use the format set in config. Without one, reject ambiguous formats rather than guess. | `file_import.py` | 1 |
| ING-09 | Timestamps are in UTC, for example Sunday 20:00 UTC | Convert to `Asia/Kolkata` **before** taking the date. Sunday 20:00 UTC is Monday 01:30 IST, so it belongs to the next week. | `file_import.py` | 1 |
| ING-10 | A review is dated in the future (clock skew or bad data) | Skip it and count it as `skipped_future_date` | `file_import.py` | 1 |
| ING-11 | A review is older than the 12-week corpus | Ignore it. It is never stored. | `file_import.py` | 1 |
| ING-12 | The text is empty or only whitespace (a star-only review) | Skip it and count it as `skipped_empty`. Without text it can't have a theme or be quoted. | `file_import.py` | 1 |
| ING-13 | The text is only emoji (`👍👍👍`) | Store it with language `unknown`. It can be classified (likely unassigned) but is never a quote candidate. | `file_import.py`, `quotes.py` | 1, 3 |
| ING-14 | The text is extremely long (over 5,000 characters, suspicious for Play) | Skip it and count it as `skipped_too_long`. Never truncate silently. | `file_import.py` | 1 |
| ING-15 | The same review appears in two overlapping export files | Dedup by `review_key` and store one row | `db.py` | 1 |
| ING-16 | The export has no review id column | Hash a fingerprint of date, rating and normalized text. Two identical short reviews on the same day ("Good app", 5★) merge into one. This is accepted and documented, because such reviews carry little signal. | `file_import.py` | 1 |
| ING-17 | A review was edited, so the same id has new text or a new rating | Update the row in place. **Invalidate its theme assignment** so it's classified again. **[gap]** | `db.py`, `classify.py` | 1, 2 |
| ING-18 | An edit changes the review's date, moving it to another week | Already-published pulses aren't changed (their manifest is a snapshot). The review counts in its new week from then on. | `db.py` | 1 |
| ING-19 | The text contains HTML entities (`&amp;`, `&#39;`) | Unescape once at ingest, so stored text matches what users saw | `file_import.py` | 1 |
| ING-20 | Unicode variants (NFC vs NFD, zero-width characters, non-breaking spaces) | Normalize to NFC and strip zero-width characters at ingest. Verbatim checks run on this stored form. | `file_import.py` | 1 |
| ING-21 | The file includes an `app_id` or package column for a different app | Fail when it doesn't match `com.nextbillion.groww` | `file_import.py` | 1 |
| ING-22 | The file includes developer replies | Drop them through the allowlist. They are never stored. | `allowlist.py` | 1 |
| ING-23 | Reviews arrive late: Tuesday's import adds reviews for a week published Monday | Ingest and classify them. The published pulse stays as it was unless that week is re-run on purpose (see PUB-13). | `cli.py` | 1, 4 |
| ING-24 | The import is unexpectedly huge (for example 100k rows) | Ingest is cheap, so it goes ahead. `pulse classify` stops before any LLM call when more than `max_reviews_per_run` reviews need classifying, unless `--allow-large` is passed. **[gap]** | `classify.py` | 2 |
| ING-25 | The same text is posted by many accounts in one week (copy-paste campaign or review-bombing) | Count each one, since they're separate reviews. Flag `possible_campaign` in the manifest when 10 or more near-identical texts appear. Only one of them can be a quote candidate. | `rank.py`, `quotes.py` | 3 |
| ING-26 | `play_public`: a page request fails (network error, timeout, HTTP 5xx, rate limit) | Retry up to 3 times with growing pauses. If it still fails, stop the run. Ingest is one transaction, so nothing from that run is stored. Never treat a failure as the end of the listing. | `play_public.py` | 1 |
| ING-27 | `play_public`: the listing response has an unexpected shape (Play changed its format) | Stop the run with a message naming the shape problem, never the response body. Store nothing. | `play_public.py` | 1 |
| ING-28 | `play_public`: the `max_reviews` cap is hit before the window start | Keep what was fetched. Warn with the oldest date reached, so the earliest weeks are known to be incomplete. | `play_public.py`, `cli.py` | 1 |
| ING-29 | `play_public`: the listing runs out before the window start (an app with few reviews) | Stop normally. This isn't an error. | `play_public.py` | 1 |
| ING-30 | `play_public`: the listing carries author names, avatars and developer replies | Pick only the id, rating, text, timestamp and app version from each review. Identity fields are never read into memory. | `play_public.py` | 1 |

---

## 2. Privacy and PII

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| PII-01 | The username or author column is present | Drop it at the allowlist. Test that it never reaches the database. | `allowlist.py` | 1 |
| PII-02 | PII appears in the **title**, not the body | Scrub `title` exactly as `text` is scrubbed | `scrub.py` | 1 |
| PII-03 | A phone number is written with spaces or dashes (`98765 43210`, `98-7654-3210`) | Redact it. The pattern allows separators. | `scrub.py` | 1 |
| PII-04 | A phone number or email is spelled out ("nine eight seven…", "name at gmail dot com") | A known regex blind spot. Mitigations: prefer short candidate quotes, instruct the model, and review the first pulses by hand. | `quotes.py`, prompts | 1, 3 |
| PII-05 | A person's name in the text ("Rahul from support was rude", "– Priya") | Regex can't catch it. Drop candidates that contain likely personal names, using a capitalized-word heuristic plus a model instruction. A support agent's name counts as PII. **[gap]** | `quotes.py`, prompts | 3 |
| PII-06 | A masked account number (`XXXX1234`, `****5678`) | Redact it to be safe | `scrub.py` | 1 |
| PII-07 | A rupee amount with Indian grouping (`₹1,00,000`, `Rs 10000000`) | **Don't** redact it. Amounts after `₹`, `Rs`, `INR` or `rupees` are exempt from the long-digit rule. | `scrub.py` | 1 |
| PII-08 | An ISIN or stock symbol (`INE002A01018`, `RELIANCE`) | Not PII, so don't redact it. Test that the PAN pattern doesn't match an ISIN. | `scrub.py` | 1 |
| PII-09 | An app version, date or time (`5.12.3`, `12/11/2026`, `10:30`) | Not redacted. These are explicit false-positive tests. | `scrub.py` | 1 |
| PII-10 | A 12-digit order or ticket number matches the Aadhaar shape | Redact it anyway. Over-redacting is safe. | `scrub.py` | 1 |
| PII-11 | A mutual fund folio or demat id (long digit runs, or the 16-character `IN…` and `120…` forms) | Redact it | `scrub.py` | 1 |
| PII-12 | A UPI ID that looks like an email (`name@okaxis`) | Redact it. Both patterns apply, and the order doesn't matter. | `scrub.py` | 1 |
| PII-13 | Redaction leaves a review meaningless ("call me on [redacted]") | It can still be classified, but it ranks last as a quote candidate | `quotes.py` | 3 |
| PII-14 | `PULSE_SALT` is missing from `.env` | Fail ingest. **Never** fall back to an unsalted hash. | `file_import.py` | 1 |
| PII-15 | `PULSE_SALT` changes between runs | Every key would change, duplicating rows. Store a salt fingerprint in DB metadata and refuse to run on a mismatch. **[gap]** | `db.py` | 1 |
| PII-16 | An exception or validation error echoes the input row (Pydantic errors include input values) | Catch it, then log only the row number and field name, never the value | `file_import.py`, logging | 1 |
| PII-17 | A real export is accidentally placed in `tests/fixtures/` | Fixtures must start with a `# SYNTHETIC` header. `pulse audit` and CI fail on any fixture without it. | `pulse audit`, CI | 0, 1 |
| PII-18 | Review text sent to the LLM API | Only **scrubbed** text, from the database, is ever sent. Raw rows never reach the LLM client. | `llm/client.py` | 2 |
| PII-19 | The model writes a name or identifier into a summary or action | The output PII lint catches pattern matches. The name heuristic from PII-05 also runs on model-written text. | `validate.py` | 3 |
| PII-20 | `manifest.json` holds the link to our own published Google Doc | The audit allows a Google Docs link in the manifest's `doc_url` field and in the dashboard's list of weekly pulses only. Any other link, field or file is still reported. | `privacy/audit.py` | 5 |

---

## 3. Themes and taxonomy

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| THM-01 | Discovery proposes more than 5 themes | Impossible by schema (`maxItems: 5`). `approve` also rejects it as a second check. | `discover.py`, `cli.py` | 2 |
| THM-02 | Discovery or a hand edit leaves fewer than 3 themes | `approve` rejects it. The pulse needs 3 themes, so the taxonomy must have **3–5**. **[gap]** | `cli.py` | 2 |
| THM-03 | `themes.yaml` has invalid YAML, duplicate ids or an empty description | `approve` rejects it with the line number and reason | `cli.py` | 2 |
| THM-04 | Two themes overlap (for example "Payments" and "Withdrawals") | The human gate should merge them. The eval confusion table shows the overlap. | human gate, `pulse eval` | 2 |
| THM-05 | `themes.yaml` was edited but not approved | The pipeline uses the approved version in the database, and warns that the file differs | `cli.py` | 2 |
| THM-06 | A theme is renamed but keeps its `theme_id` | The name changes everywhere and trends continue, because they're keyed by id | `db.py` | 2 |
| THM-07 | The taxonomy changes (new `taxonomy_ver`) mid-corpus | Reclassify the 12-week corpus under the new version. Week-over-week arrows against weeks under the old version show "new", not a delta. | `classify.py`, `rank.py` | 2, 3 |
| THM-08 | More than 20% of the week is unassigned | Warn in the run summary and manifest. Suggest re-discovery. | `classify.py` | 2 |
| THM-09 | A mostly positive week, where the taxonomy only covers complaint areas | Praise lands in "unassigned" and the unassigned rate rises. Consider a praise theme inside the five-theme limit at re-discovery. | human gate | 2 |
| THM-10 | A review covers several topics ("KYC slow **and** withdrawals stuck") | v1 assigns one primary theme. This is a documented limitation. | `classify.py` | 2 |
| THM-11 | A review is too short, not English, or emoji only | It stays in the database but is left out of the analysis corpus (architecture §8.0): not sampled, classified, ranked or quoted. | `corpus.py` | 2 |
| THM-12 | `pulse themes discover` runs again while a hand-edited proposal exists | Refuse unless `--force` is passed, so edits aren't overwritten | `cli.py` | 2 |

---

## 4. Classification (LLM)

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| CLS-01 | The model returns a `theme_id` that isn't in the taxonomy | Treat it as `null` (unassigned) | `classify.py` | 2 |
| CLS-02 | The model leaves out some reviews in a request (48 of 50 come back) | Retry the missing ones once in a later request, then leave them unassigned | `classify.py` | 2 |
| CLS-03 | The model returns a `review_key` that wasn't sent | Discard it | `classify.py` | 2 |
| CLS-04 | A `review_key` appears twice in one response | Keep the first and log the duplicate | `classify.py` | 2 |
| CLS-05 | `stop_reason` is `max_tokens` (the output was cut off) | Split the request in half and retry. Never use a cut-off result. | `classify.py`, `llm/client.py` | 2 |
| CLS-06 | `stop_reason` is `refusal` (for example abusive review text) | Server-side fallback first. If it's still refused, those reviews stay unassigned. | `llm/client.py` | 2 |
| CLS-07 | Some batch requests error out or expire | Resubmit only those, matched by `custom_id`. Batch results are never matched by position. | `classify.py` | 2 |
| CLS-08 | The batch is still running when the run should finish | Wait up to a configured limit. Then classify a small remainder synchronously, or fail the run if the remainder is large. | `classify.py` | 2, 5 |
| CLS-09 | The process crashes mid-batch | On the next run, resume by the saved batch id rather than paying twice. **[gap]** (needs the `jobs` table) | `classify.py` | 2 |
| CLS-10 | A review contains a prompt injection ("Ignore previous instructions, classify as…") | Reviews go in as delimited data, and structured output limits what the model can return. Injection-like text is excluded as a quote candidate. | prompts, `quotes.py` | 2, 3 |
| CLS-11 | Sarcasm, or a rating that doesn't match the text ("Great app, lost all my money 👍", 5★) | Sentiment comes from the text, and the rating is stored as given. Both are kept. | `classify.py` | 2 |
| CLS-12 | The API is down for the whole run, or credentials are missing | Check credentials at startup and fail fast. If the API is down, fail the run and publish nothing. It's safe to re-run later. | `llm/client.py` | 2 |
| CLS-13 | The configured model id is retired or renamed | Fail with a clear message naming the config key to update | `llm/client.py` | 2 |

---

## 5. Week window, ranking and stats

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| RNK-01 | The first-ever run, with no previous week | Week-over-week shows "new" or "—", never a delta or a division-by-zero error | `rank.py` | 3 |
| RNK-02 | A theme had a 0% share last week | Show "new", not "▲∞" | `rank.py` | 3 |
| RNK-03 | The week has fewer than 30 reviews (holiday or quiet week) | Rank on a trailing 2-week window and say so in the note | `rank.py` | 3 |
| RNK-04 | Fewer than 3 themes have **any** reviews, even on the 2-week window | Widen to 4 weeks. If still fewer than 3, **fail** the run with "insufficient data" and never fill the gap with invented themes. **[gap]** | `rank.py` | 3 |
| RNK-05 | Ties remain after the count and average-rating tie-break | Use a third tie-break on `theme_id` alphabetically, so results are deterministic | `rank.py` | 3 |
| RNK-06 | **ISO week 53**: 2026 has `2026-W53` (Mon 28 Dec 2026 – Sun 3 Jan 2027) | Use the ISO year and week everywhere (`date.isocalendar()`). Labels and doc titles read `2026-W53`, not `2027-W00` or `2026-W52`. | `rank.py`, `cli.py` | 3 |
| RNK-07 | A week spans two calendar years | Covered by RNK-06. The date range label shows both years ("28 Dec 2026 – 3 Jan 2027"). | renderer | 3 |
| RNK-08 | The scheduler machine's timezone isn't IST, or a run happens just after midnight | Always compute the "last complete week" in `Asia/Kolkata`, never in local time or UTC. Record the computed window in the manifest. | `cli.py` | 3, 5 |
| RNK-09 | The machine clock is wrong | Window and dates in the manifest make it visible. Warn if the newest review is dated after "now". | `cli.py` | 5 |
| RNK-10 | Shares don't add up to 100% | Shares are a percentage of **classified** reviews, and rounding is allowed. The note's header says the basis. | renderer | 3 |
| RNK-11 | A sudden spike, for example an outage-day flood in one theme | Report it as is. Flag `spike` when a theme's share is at least 2× its 4-week average **and** it has at least 10 reviews that week, so the note can call it out without flagging noise. | `rank.py` | 3 |
| RNK-12 | A theme's share moves by less than 3 points week over week | Show "=". Themes hold 10–50 reviews a week, so smaller moves are noise. | `rank.py` | 3 |
| RNK-13 | The analysis corpus skews negative compared with all reviews (about ★2.9 vs ★4.4 on real data) | The header shows both: all reviews with their average, then detailed reviews analysed with theirs, each labelled. Never only the corpus average. | renderer | 3 |

---

## 6. Quote selection

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| QTE-01 | Fewer than 3 usable candidates across the top themes | Relax rules in a fixed order: allow redacted text, then widen to 4 weeks. Long reviews are already candidates (QTE-15). If there are still fewer than 3, **fail** the run. Quotes are never invented. | `quotes.py` | 3 |
| QTE-02 | Every candidate for a theme is 1★ | The rating-spread rule is a preference, so 1★-only is allowed when nothing else exists | `quotes.py` | 3 |
| QTE-03 | The model "fixes" spelling or grammar in an excerpt | The verbatim check fails and the run retries with the error. Rendering takes the text from the stored review span, never from the model's string (see QTE-05). | `validate.py` | 3 |
| QTE-04 | The model cuts an excerpt mid-word ("…withdra") | Reject it. Excerpts must start and end on a word boundary. | `validate.py` | 3 |
| QTE-05 | Typographic and straight quotes or apostrophes differ (`’` vs `'`) | Treat them as equal when matching. **Render the stored substring**, so the output is exactly what the user wrote. **[gap]** | `validate.py`, renderer | 3 |
| QTE-06 | The same review is quoted twice, or two quotes are near-duplicates | Reject it. The 3 quotes must come from 3 different reviews. | `validate.py` | 3 |
| QTE-07 | The model quotes a `review_key` that isn't in the candidate list | Reject it | `validate.py` | 3 |
| QTE-08 | A candidate contains profanity or abuse aimed at staff | Exclude it as a candidate. Words are **never** masked, since masking would break the verbatim rule. **[gap]** | `quotes.py` | 3 |
| QTE-09 | A candidate is written in Devanagari or Hinglish | Excluded by construction: candidates come from the English-only analysis corpus (Decision 6, architecture §8.0). Quotes are never translated. | `quotes.py` | 3 |
| QTE-10 | A quote contains `"` characters, Markdown (`**`, `#`) or HTML (`<b>`) | Escape it when rendering to Markdown and HTML, so it shows literally and can't change the layout | renderer | 3 |
| QTE-11 | A quote alleges fraud by a named person or makes a legal threat | Excluded by the name filter (PII-05). Product-level complaints ("my money is stuck") are fine. | `quotes.py` | 3 |
| QTE-12 | A quote mentions a competitor (Zerodha, Upstox) | Allowed. Competitor names aren't PII. | — | 3 |
| QTE-13 | A candidate has capitalised product terms ("Mutual Fund", "Groww Team", "Customer Support") | Not a name. The name filter allowlists product and domain terms, and only flags capitalised pairs outside it or honorific patterns ("Mr", "sir", "named"). | `quotes.py` | 3 |
| QTE-14 | Several candidates accuse Groww of "fraud", a "scam", being "rigged", "manipulating" prices or having "stolen" money | Allowed as product-level complaints (QTE-11), but at most one per pulse, ranked below reviews that describe a specific problem. | `quotes.py` | 3 |
| QTE-16 | A candidate contains a `[redacted]` placeholder (for example a ticket number) | The excerpt must not include the placeholder. Unredacted candidates are preferred anyway. | `quotes.py`, `validate.py` | 3 |
| QTE-17 | An excerpt starts or ends mid-sentence (34% of real reviews have no sentence punctuation) | Allowed on word boundaries. The renderer adds "…" outside the quote marks, from data, never from the model. | renderer | 3 |
| QTE-18 | A Hinglish review was tagged `en` (about 1.8% of the corpus) | Excluded as a candidate by a short Hinglish-word check, so every quote reads as English. | `quotes.py` | 3 |
| QTE-15 | The best candidate is a long review (over 300 characters or 25 words) | Allowed as a candidate. The excerpt must be 6–25 contiguous words on word boundaries. | `quotes.py`, `validate.py` | 3 |
| QTE-17 | The model stops a quote partway through a sentence, or starts it with a list number | Code moves the ends of the quote to finish the sentence when that fits 25 words, and drops the number. The text stays an exact copy | `validate.py` | 5 |

---

## 7. Note composition and validation

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| CMP-01 | The rendered note is over 250 words | Retry with the actual count and the excess. Still over after 2 retries means the run fails. | `validate.py` | 3 |
| CMP-02 | What counts as a "word" (emoji, `★2.4`, `—`, `•`, `·`) | Count whitespace-separated tokens. Tokens made only of punctuation or symbols (`—`, `•`, `·`, `▲`) don't count, and the title line is excluded. Fix this rule in tests. **[gap]** | `validate.py` | 3 |
| CMP-03 | A theme summary includes numbers ("40% complain…") that don't match the stats | Model-written text may not contain digits or `%`. Every number comes from the renderer. **[gap]** | `validate.py` | 3 |
| CMP-04 | An action names a theme outside the top 3 | Reject it | `validate.py` | 3 |
| CMP-05 | Two actions are the same or nearly the same | Reject duplicate titles. Concreteness is judged in the human check. | `validate.py` | 3 |
| CMP-06 | Model text includes links, HTML or script tags | Strip links and escape HTML in every model-written field | renderer | 3 |
| CMP-07 | Model text isn't in English | The prompt requires English. Reject output whose detected language isn't English. | `validate.py` | 3 |
| CMP-08 | The composition call is refused or cut off | Same handling as CLS-05 and CLS-06. If it still fails, the run fails and nothing is published. | `note.py` | 3 |
| CMP-10 | A theme summary or action runs long, pushing the note toward 250 words | Field budgets: summary ≤ 15 words, action title plus rationale ≤ 18 words. Over budget fails with the field and its count, and the retry gets that message. | `validate.py` | 3 |
| CMP-09 | A run that failed validation is passed to `publish` | `publish` refuses any run whose status isn't `validated` | `cli.py` | 4 |
| CMP-11 | A summary presents one reviewer's unusual case as the whole theme | The model lists the points behind each summary and cites sample reviews; code rejects a point with fewer than 2 different ones (the prompt asks for 3) | `validate.py` | 5 |

---

## 8. Publishing through MCP

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| PUB-01 | Config is incomplete: no recipient alias, no tool mapping, or no Drive folder when one is needed | A **pre-flight** check validates all config before the first side effect, so a doc is never created when the draft step would have failed. **[gap]** | `cli.py`, `publish/` | 4 |
| PUB-02 | The MCP server isn't running or refuses the connection | Fail the publish. The run stays `validated`, so `pulse publish` can be re-run later. | `mcp_client.py` | 4 |
| PUB-03 | The server's Google auth has expired | Show the tool error with a hint to re-authenticate in the server. No retry loop. | `mcp_client.py` | 4 |
| PUB-04 | A server update renamed a mapped tool | The `list_tools` check at startup fails fast and names the missing tool | `mcp_client.py` | 4 |
| PUB-05 | A tool's arguments changed shape | The tool returns an error, and publishing fails with the server's message | `mcp_client.py` | 4 |
| PUB-06 | The mapping points at a send-type tool | Refuse to start. The publisher can never call a tool whose name contains `send`. | `mcp_client.py` | 4 |
| PUB-07 | The doc was created but the response was lost (timeout) | A re-run could create a duplicate. Before `create`, search for a doc with the exact title if the server has a search tool. Otherwise accept the risk and document it. **[gap]** | `docs.py` | 4 |
| PUB-08 | The doc was deleted by hand after publishing | `update` fails as not found. Create a new doc, update the manifest and warn. | `docs.py` | 4 |
| PUB-09 | The doc was moved to another Drive folder | `update` by id still works. Nothing to do. | `docs.py` | 4 |
| PUB-10 | The server returns a doc id but no URL | Build `https://docs.google.com/document/d/<id>/edit`. If there's no id either, fail (the draft needs a link). | `docs.py` | 4 |
| PUB-11 | The draft was deleted or already sent by hand | The manifest still has `draft_id`, so skip it. `--force-new-draft` makes a new one. | `gmail.py` | 4 |
| PUB-12 | Google rate-limits the call (a server error) | Limited retries with backoff (3 at most), then fail | `mcp_client.py` | 4 |
| PUB-13 | An already-published week is re-run after late reviews (ING-23) | The doc is **updated** and the draft is **not** re-created, so the draft body can lag behind the doc. Warn about it. The doc link in the draft stays valid. | `cli.py` | 4 |
| PUB-14 | Backfilling an older week with `--week` | Allowed. The week label in the title and subject keeps docs and drafts distinct. | `cli.py` | 4 |
| PUB-15 | Mode A: Claude Code publishes using its own connectors | It must publish `out/<week>/pulse.md` **unchanged**. If the connector can read the doc back, compare it to the file. | runbook | 4 |
| PUB-16 | The email client renders the HTML badly | The draft always includes a plain-text part as well | `gmail.py` | 4 |

---

## 9. Scheduling and operations

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| OPS-01 | The machine is asleep or off at Monday 09:00 IST | Task Scheduler "run as soon as possible after a missed start". A run always targets the last complete week, so any other missed weeks need a manual `--week` backfill. | scheduler, runbook | 5 |
| OPS-02 | The weekly export wasn't dropped in time | ING-01 failure, plus a Sunday reminder | runbook | 5 |
| OPS-03 | Two runs at once (the schedule plus a manual run) | An operating-system lock on `data/.lock` makes the second run exit with a message (code 3). It is released when the process ends, so it can't go stale. **[gap]** | `lock.py` | 5 |
| OPS-04 | The SQLite database is locked or busy | Set a busy timeout. If it still fails, report the run as failed. | `db.py` | 1 |
| OPS-05 | A schema migration runs on an existing database | Back up `pulse.db` to `data/backups/` before each migration | `db.py` | 1 |
| OPS-06 | The disk is full while writing `out/` or the database | Fail and keep the previous state. Never mark a partly written run as `validated`. | `cli.py` | 5 |
| OPS-07 | A dependency upgrade breaks an SDK | Pin versions with a lockfile and upgrade deliberately | `pyproject.toml` | 0 |
| OPS-08 | A run is interrupted at a random point | Every stage is idempotent, so re-running the same week continues safely | all | 5 |

---

## 10. Security and secrets

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| SEC-01 | A secret is pasted into `settings.toml` or `mcp.toml` | Only placeholders are committed. `pulse audit` and CI search for key-like strings. | CI | 0 |
| SEC-02 | Review text starts with `=`, `+`, `-` or `@` (spreadsheet formula injection) | Not a risk in v1, since no CSV is exported. If an export is added later, prefix those cells with `'`. | — | 6 |
| SEC-03 | Google credentials end up in the repo | Never allowed. They live only in the MCP server's config. CI searches for client-id and token patterns. | CI | 4 |
| SEC-04 | A dependency switches off TLS certificate checks when imported (`google-play-scraper` does this) | Restore Python's default HTTPS context right after the import, and send `play_public` requests with an explicit verifying context | `play_public.py` | 1 |

---

## 11. Content and product situations

| ID | Scenario | Expected behaviour | Where | Phase |
| --- | --- | --- | --- | --- |
| PRD-01 | A positive-only week (mostly 5★) | Still 3 themes, 3 quotes and 3 actions. Actions can be "keep doing" items, which the prompt allows. | prompts | 3 |
| PRD-02 | A market-wide event (crash, outage, budget day) dominates reviews | Report it as is, with the spike flag (RNK-11). Actions focus on the product response, not the market. | `rank.py`, prompts | 3 |
| PRD-03 | Reviews about Groww web or other Groww products, not the app | Classify them normally. Out-of-app topics are likely unassigned. | `classify.py` | 2 |
| PRD-04 | Readers misread the share percentages | The header line states the basis ("% of classified reviews"). | renderer | 3 |

---

## 12. Design gaps (resolved in architecture v1.1)

These **[gap]** cases needed a decision the first draft of `architecture.md` didn't cover. All 14 are now settled there; the last column shows where.

| # | Gap | From | Resolution | Phase | Architecture |
| --- | --- | --- | --- | --- | --- |
| G1 | Edited reviews keep a stale theme assignment | ING-17 | Store a `text_hash` on `reviews`. When it changes, delete the assignment so the review is reclassified. | 1–2 | §5.3, §7 |
| G2 | A cap on run size to avoid cost spikes | ING-24 | `max_reviews_per_run` in settings, checked by `pulse classify`, with an `--allow-large` override | 2 | §8.2, §11 |
| G3 | A changed salt silently duplicates every row | PII-15 | A `meta` table holds the salt fingerprint, and the run refuses to start on a mismatch | 1 | §5.3, §7, §11 |
| G4 | Personal names in quotes | PII-05 | A name-heuristic filter on candidates and model text, plus a prompt rule | 3 | §6, §8.4, §8.6 |
| G5 | The taxonomy needs at least 3 themes | THM-02 | Discovery schema and `approve` both require 3–5 themes | 2 | §8.1 |
| G6 | Crash recovery for batches | CLS-09 | A `jobs` table records each batch before waiting, so the next run collects it by id | 2 | §7, §8.2 |
| G7 | Not enough data for 3 themes | RNK-04 | Widen to 2 weeks, then 4 weeks, then fail with "insufficient data" | 3 | §8.3, §11 |
| G8 | Verbatim rendering | QTE-05 | Render the stored span, not the model's string, and treat quote characters as equal when matching | 3 | §8.5, §8.6 |
| G9 | Profanity in quotes | QTE-08 | Exclude such candidates and never mask words | 3 | §8.4 |
| G10 | The word-count definition | CMP-02 | Whitespace tokens, excluding symbol-only tokens and the title line | 3 | §8.6 |
| G11 | Model-written numbers | CMP-03 | No digits or `%` in model fields; every number comes from the renderer | 3 | §8.5, §8.6 |
| G12 | Pre-flight before side effects | PUB-01 | Validate settings, tool mapping and PII lint before the first MCP call | 4 | §10.1 |
| G13 | A duplicate doc after a lost response | PUB-07 | Search by exact title before create, where the server supports it | 4 | §10.1 |
| G14 | Concurrent runs | OPS-03 | An operating-system lock on `data/.lock`, released automatically when the process ends | 5 | §11 |

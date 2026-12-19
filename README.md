# Groww Weekly Review Pulse

Turns public Groww **Play Store** reviews into a one-page weekly pulse: the top 3 themes, 3 verbatim user quotes and 3 action ideas, in 250 words or fewer. The pulse goes to a **Google Doc**, with a **Gmail draft** pointing to it, both created through MCP servers.

> **Status:** Phases 0 to 5 are built and tested offline, and the Google Workspace MCP server is live on Render. Still to do: the first real run (needs a Groq key and approved themes), then two scheduled Mondays. See the [implementation plan](Docs/implementation-plan.md).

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
4. LLM key: put `GROQ_API_KEY=...` in `.env` (create one at https://console.groq.com/keys). Stay on Groq's **Free** plan with no payment method, and it can't cost anything. To use Claude instead (paid), set `[llm] provider = "anthropic"` in `settings.toml` and `ANTHROPIC_API_KEY` in `.env`.

## Commands

| Command | What it does | Phase |
| --- | --- | --- |
| `pulse ingest [--since] [--until] [--source]` | Fetch public Play Store reviews (or import an export), strip PII, store in SQLite | 1 ✅ |
| `pulse audit` | Check the database and `out/` for PII, and test fixtures for the synthetic marker | 1 ✅ |
| `pulse themes discover \| approve \| show` | Propose, approve and show the 3–5 themes | 2 ✅ |
| `pulse themes check [--reference]` | Compare classified theme shares with `config/themes.reference.yaml`; exits 1 when a theme is more than 5 points off or unassigned is outside 14–20% | 3 ✅ |
| `pulse classify [--allow-large] [--no-wait]` | Assign new reviews to themes with the LLM | 2 ✅ |
| `pulse eval classify` | Score the classifier on a labeled set | 2 ✅ |
| `pulse compose [--week 2026-W48]` | Rank themes, pick quote candidates, write the note with the LLM and validate it; writes `out/<week>/pulse.md`, `pulse.html` and `manifest.json` | 3 ✅ |
| `pulse publish [--week 2026-W48] [--dry-run] [--force-new-draft]` | Create or update the week's Google Doc, then a Gmail draft linking to it, through the MCP servers in `config/mcp.toml`. Draft only. `--dry-run` runs the pre-flight checks without MCP calls | 4 ✅ |
| `pulse site` | Write `out/site.html`: the interactive dashboard (Weekly pulse and Explore tabs) to put online. Holds anonymous review text, so never commit it here. `--publish` pushes it to the repo that hosts it | 6 ✅ |
| `pulse dashboard` | Write `out/dashboard.html`: weekly volume, ratings, themes and app versions | 6 ✅ |
| `pulse index [--dry-run]` | Create or update one Google Doc linking to every published pulse | 6 ✅ |
| `pulse themes refresh` | Propose themes again and compare them with the approved ones; changes nothing | 6 ✅ |
| `pulse run [--week] [--until ingest\|classify\|validate] [--dry-run] [--recompose]` | Ingest, classify, compose and publish one week, with a one-line summary | 5 ✅ |

Run any of them with `uv run pulse ...`. Global options: `--config-dir` (default `config`) and `-v` for progress logs.

### Getting reviews

`[ingest] source` in `config/settings.toml` picks where reviews come from. Override it for one run with `--source`.

**`play_public` (the default in the example settings).** Reads the public, logged-out Groww review listing, newest first, at about one request a second. It stops once it has covered the 12-week window.

```
uv run pulse ingest --source play_public
uv run pulse audit
```

A full 12-week fetch is about 11,000 reviews and takes around 90 seconds. The run stops and stores nothing if a page keeps failing. Author names, avatars and developer replies are never read.

**`file`.** Put the Play Store export (CSV, JSON or JSON Lines) in `data/imports/play/`, then map its column names under `[ingest.columns]` in `config/settings.toml`. Only the mapped columns are read; author names, avatars and developer replies are never touched. Dates without a time zone are read as `ingest.source_timezone` and stored as IST dates. Then run `uv run pulse ingest --source file`.

`pulse ingest` prints counts only (read, kept, redacted, skipped by reason), never review text. Re-running it is safe.

To look at the stored reviews, open `data/pulse.db` in a SQLite viewer such as [DB Browser for SQLite](https://sqlitebrowser.org/) and browse the `reviews` table. Text there is already scrubbed. Reviewer names and ids are never stored.

### Test data

`tests/fixtures/play_reviews_synthetic.csv` is invented data with planted fake PII. Regenerate it with `uv run python scripts/make_synthetic_fixtures.py`. Every CSV fixture must start with `# SYNTHETIC`, and CI runs `pulse audit` to enforce it.

### Themes and classification

Only the **analysis corpus** is themed: English reviews with more than 8 words (`[analysis]` in `settings.toml`). Other reviews stay stored but aren't themed.

```
uv run pulse themes discover     # proposes 3-5 themes (samples 60 reviews on Groq, 400 on Claude)
# review and edit config/themes.proposed.yaml; compare it with config/themes.reference.yaml
# (or approve the reference directly: pulse themes approve --file config/themes.reference.yaml)
uv run pulse themes approve      # freezes it as taxonomy v1 (database + config/themes.yaml)
uv run pulse classify            # assigns every corpus review; re-runs only send new ones
uv run pulse themes show         # themes with review counts
uv run pulse themes check        # shares vs the reference proxy shares
uv run pulse themes refresh      # proposes themes again and compares them with the approved ones
uv run pulse eval classify       # accuracy on tests/eval/classify_labeled.csv
```

Each command prints its token usage.

**Token limits (Groq).** `pulse` stops itself at `[llm] daily_token_budget`, 180,000 tokens a day by default, just under the free plan's limit and never more than 200,000. The count is kept in `data/llm_usage.json` and resets at 05:30 IST. When a limit is reached, finished work is saved and the command exits with code 3: run it again later and it continues. Measured on the first real run: classifying 542 reviews took about 55,000 tokens (about 100 per review), and writing the note 7,500 to 23,000 depending on retries. So expect 20,000 to 35,000 in a normal week. `pulse run` classifies only the reporting week and the 4 weeks before it; `pulse classify` covers all 12 weeks (about 130,000 tokens).

### Dashboard and index doc (Phase 6)

```
uv run pulse dashboard           # writes out/dashboard.html; open it in a browser
uv run pulse index --dry-run     # how many weeks the index doc would list
uv run pulse index               # one Google Doc linking to every published week
```

The public dashboard is at https://fxdarshan.github.io/groww-review-pulse-site/ (GitHub Pages). With `site_repo` set under `[publish]`, each published `pulse run` rebuilds the page, audits it for PII and pushes it there; a failure is a warning and never fails the run. `uv run pulse site --publish` retries by hand.

The local dashboard shows weekly volume, ratings, theme shares and low ratings by app version, with no review text. `pulse run` refreshes it after publishing. To update the index doc after every publish too, set `index_doc = true` under `[publish]` in `config/settings.toml`.

### Publishing (Phase 4)

`pulse publish` turns `out/<week>/pulse.md` into a Google Doc titled `Groww Review Pulse — <week>` and a Gmail **draft** to `[publish] draft_recipient`, with the week, the review counts and the full link to that Doc (plain text and HTML). The note itself stays in the Doc. It only talks to MCP servers; Google sign-in lives inside those servers, never in this repo.

**Mode B (headless, `pulse publish`):**

1. The default server is this repo's own `google-workspace-mcp/` (v2), hosted on Render at `https://mcp-server-groww-reviews-dashboard.onrender.com/mcp`. It offers `create_google_doc`, `replace_google_doc_content`, `find_google_docs` and `create_gmail_draft`. After upgrading it to v2, sign in to Google again and update `GOOGLE_TOKEN_JSON` on Render (its README §12.5). Any other Docs and Gmail MCP servers work too if they offer create doc, update doc and create draft tools.
2. Copy `config/mcp.example.toml` to `config/mcp.toml` (git-ignored). The example is already mapped to the Render server. For other servers, set the `stdio` command or `http` URL and map our operations to their tool names; add `args` or `result` if their argument names or reply shapes differ (explained in the example file).
3. Put the server's bearer token in `.env` as `PULSE_MCP_TOKEN=...` (the same value as `MCP_AUTH_TOKEN` on Render). `mcp.toml` holds only the variable's name, and the token is sent only over https.
4. Add `[publish] draft_recipient = "you+pulse@example.com"` to `config/settings.toml`.
5. Check without side effects, then publish (the first call after Render has been idle can take about a minute):

```
uv run pulse publish --week 2026-W48 --dry-run   # pre-flight: settings, mapping, PII lint
uv run pulse publish --week 2026-W48             # doc, then draft; ids go to manifest.json
```

Re-running updates the same doc and keeps the existing draft (use `--force-new-draft` for a new one). If the Gmail step fails, the doc id is already saved, so a re-run only creates the draft. Publishing refuses a week whose last compose failed, and refuses any mapped tool whose name contains "send".

**Mode A (agent-assisted, for demos):** run `uv run pulse run --until validate`, then ask Claude Code (or Claude Desktop) with its own Google Docs and Gmail connectors to create a doc titled `Groww Review Pulse — <week>` from `out/<week>/pulse.md` **unchanged**, and a Gmail draft (not a sent email) to your alias with the note and the doc link. If the connector can read the doc back, compare it with the file (PUB-15).

### Weekly operation (Phase 5)

`pulse run` does the whole week: fetch, classify, write, validate, then create the Google Doc and the Gmail draft through the MCP server on Render. It never sends email.

**Before scheduling it,** publish one week by hand, and read the first 2 or 3 notes before they go out:

```
uv run pulse run --until validate    # writes out/<week>/pulse.md; publishes nothing
uv run pulse run                     # publishes that same note
```

**Schedule it** (Windows, Monday 09:00 IST):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\schedule_weekly.ps1 -Preview
powershell -ExecutionPolicy Bypass -File scripts\schedule_weekly.ps1
```

The task runs while you are signed in to Windows. If the PC was off or asleep, it starts as soon as it can. `-Status` shows the last and next run, and `-Remove` deletes the task. On Linux or macOS, use cron in the IST time zone: `0 9 * * 1 cd <repo> && uv run --locked pulse run >> data/logs/weekly.log 2>&1`.

**Every Monday:** open the Gmail draft, read it, and send it yourself if it's right. If there's no draft, look at the last lines of `data/logs/weekly-<date>.log`.

| Situation | What to do |
| --- | --- |
| A run failed | Fix what the message says and run `uv run pulse run` again. Re-running is safe: a validated note is reused, and the same doc is updated. |
| Exit code 3 | Another command is running, or a token limit was reached. Run it again later; the scheduled script retries hourly, three attempts in all. |
| The PC missed a whole week | `uv run pulse run --week 2026-W48` (within the last 12 weeks) |
| The note isn't good enough | `uv run pulse run --week 2026-W48 --recompose` writes a new one and updates the same doc. An existing draft keeps the old text; use `pulse publish --week 2026-W48 --force-new-draft` for a new one. |
| More than 20% unassigned, or a new topic | `pulse themes refresh`, edit `config/themes.proposed.yaml`, `pulse themes approve`, then `pulse classify` |
| `source = "file"` | Put the export in `data/imports/play/` every Sunday; a calendar reminder helps. `play_public` needs nothing. |
| MCP error `AUTH_REQUIRED` | The Google sign-in on Render expired: see `google-workspace-mcp/README.md` §12.5 |

`data/logs/runs.jsonl` has one JSON line per stage event: status, seconds, counts, ids, tokens and cost, never review text.

## Development

```
uv run ruff check
uv run ruff format --check
uv run pytest
```

Tests never call an LLM API or real MCP servers, so they need no secrets.

## Ground rules

- Public review exports only. Real review files live in `data/` (git-ignored) and are never committed. Test fixtures are synthetic.
- No reviewer PII in any output, log or commit.
- Google auth lives in the MCP servers, never in this repo.
- The pipeline creates Gmail **drafts** only. It never sends.

# Architecture — Google Workspace MCP Server (POC)

> Source brief: [problem-statement.md](problem-statement.md). This document describes **how** we build it. Where this file and the brief disagree, the brief wins and this file gets updated.

**Status:** v1.2, implemented · **Last updated:** 2026-12-13 · v1.2 adds the hosted HTTP mode for Railway (§17); v1.1 matched the code to MCP SDK 2.x

A small local **MCP server** that Claude Desktop starts over `stdio`. It exposes exactly two tools, `send_email` and `append_to_google_doc`, which act on the user's own Google account through the official Gmail and Google Docs APIs.

---

## 1. Goals and non-goals

### Goals

1. Claude Desktop can start the server and discover **exactly two tools**: `send_email` and `append_to_google_doc`.
2. `send_email` sends a **plain-text** email from the authorised account through Gmail `users.messages.send`.
3. `append_to_google_doc` appends **plain text** to the end of an existing Google Doc through Docs `documents.batchUpdate`, without changing what is already there.
4. Authentication uses **Google OAuth 2.0 (Desktop app client)** with only two scopes: `gmail.send` and `documents`.
5. Credentials and tokens stay on the local machine. They never appear in tool results, chat or logs.
6. Every external action happens only after the user **sees the exact email or text and confirms it** in Claude.
7. Results clearly separate **success**, **failure** and **outcome unknown**. Nothing is reported as done unless Google confirmed it.
8. A beginner can set it up from the README alone.

### Non-goals (v1)

Taken from brief §13, plus design choices made here:

- Reading, searching or managing the inbox. Replies, forwards, drafts, attachments, HTML email.
- More than one address in `to`, `cc` or `bcc`. Display names (`"Alex <alex@example.com>"`).
- Creating, searching, deleting or formatting Google Docs. Editing existing text. Drive browsing.
- Multiple Google accounts, account switching, multi-user auth.
- Web server, database, Docker, hosted deployment, frontend.
- Autonomous, scheduled or retried sending.
- Any tool other than the two above, including a read-only "get document title" helper (see §15, decision 4).

---

## 2. System overview

```mermaid
flowchart LR
    U([User])

    subgraph CD["Claude Desktop"]
        C[Claude<br/>preview + confirmation]
        P[Tool approval prompt<br/>Allow once]
    end

    subgraph S["google-workspace-mcp (local Python process)"]
        SV[server.py<br/>MCPServer, stdio]
        GM[gmail_service.py<br/>validate, build MIME, send]
        DS[docs_service.py<br/>validate, append]
        GA[google_auth.py<br/>load / refresh token, build clients]
        ER[errors.py<br/>error codes + Google error mapping]
    end

    subgraph FS["Local files (git-ignored)"]
        CS[(credentials/client_secret.json)]
        TK[(credentials/token.json)]
    end

    subgraph G["Google APIs (HTTPS)"]
        GMAIL[Gmail API<br/>users.messages.send]
        DOCS[Docs API<br/>documents.get / batchUpdate]
        OA[Google OAuth 2.0]
    end

    U <--> C
    C --> P --> SV
    SV -- "stdout: MCP JSON-RPC only" --> CD
    SV -. "stderr: redacted logs" .-> L[(Claude Desktop<br/>MCP log file)]
    SV --> GM & DS
    GM & DS --> GA
    GM & DS --> ER
    GA --> CS & TK
    GA <--> OA
    GM --> GMAIL
    DS --> DOCS
```

### Design principles

- **Thin and explicit.** Each tool does one Google call that changes something. The append also makes one read first (§7.3). No hidden side effects, no background work.
- **Confirmation lives in Claude, safety lives in the server.** Claude shows the preview and asks for a yes (brief §10). The server cannot see the chat, so it does not trust the caller: it re-validates every input and refuses anything malformed.
- **Fail closed, never guess.** Missing or invalid input is rejected, not repaired. An unclear outcome is reported as unclear, not as success and not retried.
- **stdout is sacred.** In server mode, only the MCP SDK writes to stdout. Everything else goes to stderr.
- **Lazy Google access.** The server starts and lists its tools without touching Google. Auth problems appear when a tool is called, as a clear error with the fix, instead of a server that silently fails to start.

---

## 3. Technology choices

| Concern | Choice | Why |
| --- | --- | --- |
| Language | **Python 3.11+** (3.12 recommended) | Brief §2 |
| MCP | Official `mcp` Python SDK **2.x**, `mcp.server.mcpserver.MCPServer`, `stdio` transport | Brief §2 asks for `FastMCP`. In SDK 2.x `FastMCP` was renamed `MCPServer` with the same decorator style, so this is the brief's interface on the current SDK. Builds tool schemas from type hints, `Field` descriptions and docstrings. |
| Google API client | `google-api-python-client` (`googleapiclient.discovery.build`, `cache_discovery=False`) | Official client; uses discovery documents bundled with the package, so no network fetch at build time |
| OAuth | `google-auth`, `google-auth-oauthlib` (`InstalledAppFlow`), `google-auth-httplib2` | Official Desktop-app flow, refresh and authorised HTTP transport |
| HTTP timeouts | `httplib2.Http(timeout=30)` wrapped in `google_auth_httplib2.AuthorizedHttp` | The default socket has no timeout; a hung send must end as a clear "outcome unknown" |
| Email building | Standard library `email.message.EmailMessage`, `base64.urlsafe_b64encode` | No extra dependency. Handles UTF-8 bodies and non-ASCII subjects (RFC 2047). |
| Validation | Standard library (`re`, `email.utils`) | Simple checks, no extra dependency |
| Tests | `pytest`, `unittest.mock` | No real Google calls in automated tests |
| Packaging | `requirements.txt` + `requirements-dev.txt`, `venv` + `pip` | The most familiar setup for a beginner |

### Dependencies (bounded)

```text
# requirements.txt
mcp>=2.3,<3
google-api-python-client>=2.100,<3
google-auth>=2.23,<3
google-auth-oauthlib>=1.1,<2
google-auth-httplib2>=0.2,<1
httplib2>=0.22,<1

# requirements-dev.txt
-r requirements.txt
pytest>=8,<10
```

The upper bounds protect against breaking major releases. `mcp.server.fastmcp` exists only in SDK 1.x; in 2.x importing it raises an error that points to `MCPServer`. Built and tested with Python 3.15, `mcp` 2.3.0, `google-api-python-client` 2.203, `google-auth` 2.63, `google-auth-oauthlib` 1.5 and `google-auth-httplib2` 0.4. Pin exact versions if reproducibility matters more than updates.

---

## 4. Project layout

```text
google-workspace-mcp/
├── server.py              # create_server(), the two tools, CLI modes (--auth, --check, --http), logging setup
├── http_server.py         # hosted mode (§17): Streamable HTTP, bearer auth, Host check, /healthz
├── google_auth.py         # paths, token load/refresh/save, consent flow, Gmail/Docs client factories
├── gmail_service.py       # email validation, MIME build, users.messages.send
├── docs_service.py        # document ID + content validation, documents.get, documents.batchUpdate
├── errors.py              # ToolFailure + error codes, Google/network exception → code mapping
├── requirements.txt
├── requirements-dev.txt
├── Dockerfile, .dockerignore, railway.json   # Railway packaging (§17)
├── pytest.ini             # testpaths + pythonpath
├── ruff.toml              # optional lint settings
├── .gitignore
├── README.md              # setup, OAuth, Claude Desktop config, usage, troubleshooting
├── Docs/
│   ├── problem-statement.md
│   ├── architecture.md    # this file
│   └── manual-test-checklist.md
├── credentials/
│   └── .gitkeep           # client_secret.json and token.json live here, never committed
└── tests/
    ├── conftest.py        # fake Gmail/Docs service objects, fake credentials
    ├── test_gmail_service.py
    ├── test_docs_service.py
    ├── test_errors.py
    ├── test_google_auth.py
    └── test_server.py     # tool discovery, schemas, MCP calls, stdout cleanliness, real stdio run
```

This adds `errors.py`, `tests/` and `Docs/` to the brief's suggested structure (§8). `errors.py` exists because both services need the same mapping from Google errors to user-facing messages, and that mapping is the part most worth testing on its own.

`.env.example` is left out: the only settings are two optional paths (§6.4). They are set in the Claude Desktop config `env` block, so no `.env` loader or extra dependency is needed.

### Module dependencies

```mermaid
flowchart TD
    server --> gmail_service & docs_service & google_auth & errors
    gmail_service --> google_auth & errors
    docs_service --> google_auth & errors
    google_auth --> errors
```

There are no cycles. `errors.py` imports nothing from the project. The service modules never import `server.py`, so they can be tested without starting MCP.

---

## 5. MCP server design

### 5.1 Entry point and run modes

`server.py` is the only entry point. It has three modes:

| Command | Who runs it | What it does | Touches stdout? |
| --- | --- | --- | --- |
| `python server.py` | Claude Desktop | Starts the MCP server on `stdio` and serves until stdin closes | Only MCP protocol messages |
| `python server.py --auth` | The user, once, in a terminal | Runs the OAuth consent flow in the browser if needed, saves the token, verifies it can refresh, then exits | No. Messages go to stderr. |
| `python server.py --check` | The user, in a terminal | Offline-safe health check: Python version, client secret present and well formed, token present, scopes complete, token refreshable. Makes **no** Gmail or Docs call. Exit code 0 or 1. | No |

`--auth` is the "first run" that brief §5 asks for, and `--auth` plus `--check` are the "run the server manually once to verify startup and authentication" step from brief §7.

**Why not run the consent flow inside a tool call?** When Claude Desktop starts the server, nobody is watching a terminal. `InstalledAppFlow.run_local_server` also prints its prompt to stdout by default, which would corrupt the MCP stream. A tool call can also time out while the user is still in the browser. So in server mode a missing or revoked token produces an `AUTH_REQUIRED` error that tells the user to run `--auth`. The server never opens a browser on its own.

### 5.2 Startup sequence (server mode)

1. Configure logging to **stderr** (§11) before importing anything that might log.
2. Resolve paths relative to the directory of `server.py` (`Path(__file__).resolve().parent`), **not** the current working directory. Claude Desktop does not start the process in the project folder.
3. Create the `MCPServer("google-workspace", instructions=...)` instance and register the two tools.
4. Call `mcp.run()` (stdio is the default transport).
5. Do **not** load credentials or contact Google at startup. Tools appear in Claude even before auth is set up.

### 5.3 Tool definitions

Both tools are plain synchronous Python functions decorated with `@mcp.tool(title=..., annotations=ToolAnnotations(...))`. The SDK builds the JSON input schema from the type hints (each parameter is `Annotated[..., Field(description=...)]`, so every field has a description), and the tool description from the docstring. The annotations mark both tools as not read-only, not idempotent and open-world. The docstring is written **for Claude**: it says when to use the tool and repeats the confirmation rule.

#### `send_email`

```python
@mcp.tool()
def send_email(
    to: str, subject: str, body: str, cc: str | None = None, bcc: str | None = None
) -> dict:
    """Send a plain-text email from the user's authorised Gmail account.

    Before calling this tool you MUST: (1) have every required value from the user,
    never invented; (2) show the user the complete email (To, Cc, Bcc, Subject and
    the full body) exactly as it will be sent; (3) get an explicit "yes, send it"
    for that exact email. If anything changes, show it again and ask again.
    One address per field. The sender is always the authorised account.
    Do not call this tool again after an OUTCOME_UNKNOWN error unless the user
    has checked their Gmail Sent folder and asks you to.
    """
```

Resulting input schema (simplified):

| Field | JSON type | Required | Notes |
| --- | --- | --- | --- |
| `to` | string | yes | One bare address |
| `subject` | string | yes | Not blank, one line |
| `body` | string | yes | Not blank, plain text |
| `cc` | string \| null | no | One bare address, default `null` |
| `bcc` | string \| null | no | One bare address, default `null` |

There is deliberately **no** `from`, `sender`, `reply_to` or `headers` input (brief §4A).

#### `append_to_google_doc`

```python
@mcp.tool()
def append_to_google_doc(document_id: str, content: str) -> dict:
    """Append plain text to the end of an existing Google Doc the user can edit.

    Before calling this tool you MUST: (1) get the document ID (or full Docs URL)
    and the exact text from the user, never guessed or invented; (2) show the user
    the document ID and the exact text to append; (3) get an explicit yes.
    The text is added as a new paragraph at the end; existing content is never
    changed. Do not call again after an OUTCOME_UNKNOWN error until the user has
    looked at the document, to avoid appending twice.
    """
```

| Field | JSON type | Required | Notes |
| --- | --- | --- | --- |
| `document_id` | string | yes | The ID between `/d/` and `/edit`. A full `docs.google.com/document/d/...` URL is also accepted and the ID is taken from it deterministically (§7.1). |
| `content` | string | yes | Plain text, not blank |

### 5.4 Result contract

Every call ends in exactly one of three outcomes:

| Outcome | MCP result | Shape |
| --- | --- | --- |
| **Success** | normal result, `isError: false` | A `dict` (the SDK returns it as structured content plus JSON text) |
| **Failure** (definitely did not happen) | `isError: true` | Text: `[CODE] message. What to do next.` |
| **Outcome unknown** | `isError: true` | Text: `[OUTCOME_UNKNOWN] ...` plus how to check |

Failures are raised as `ToolFailure(code, message)`, a subclass of the SDK's `mcp.server.mcpserver.exceptions.ToolError`. The SDK turns it into an `isError: true` result whose text is `Error executing tool <name>: [CODE] message`. The tool wrapper also catches **every other exception**, logs a redacted summary to stderr, and raises `ToolFailure("INTERNAL_ERROR", ...)`. This stops a raw exception text, which might contain a URL, a path or a token fragment, from reaching Claude.

Success payloads:

```json
{
  "status": "sent",
  "message_id": "18c1f0a2b3d4e5f6",
  "thread_id": "18c1f0a2b3d4e5f6",
  "to": "alex@example.com",
  "cc": null,
  "bcc": null,
  "subject": "Project update",
  "summary": "Email sent to alex@example.com. Gmail message ID 18c1f0a2b3d4e5f6."
}
```

```json
{
  "status": "appended",
  "document_id": "1AbC...xyz",
  "document_title": "Prototype notes",
  "characters_appended": 49,
  "started_new_paragraph": true,
  "summary": "Text appended to the end of 'Prototype notes' (1AbC...xyz)."
}
```

The email `body` and the appended `content` are **not** echoed back. Claude already has them, and leaving them out keeps the results small.

---

## 6. Authentication

### 6.1 One-time Google Cloud setup (documented in the README)

1. Open Google Cloud Console and create a project (or pick one).
2. **APIs & Services → Library:** enable **Gmail API** and **Google Docs API**.
3. **OAuth consent screen** (Google Auth Platform → Branding / Audience): user type **External** for a personal Gmail account (Internal only works inside a Workspace organisation). Fill in the app name and support email. Under **Audience → Test users**, add the Google account you will sign in with. Leave the publishing status as **Testing**.
4. **Data access / Scopes** (optional but tidy): add `.../auth/gmail.send` and `.../auth/documents`.
5. **Clients → Create client → Application type: Desktop app**. Download the JSON.
6. Save it as `google-workspace-mcp/credentials/client_secret.json`.

### 6.2 Scopes

| Scope | Needed for | Notes |
| --- | --- | --- |
| `https://www.googleapis.com/auth/gmail.send` | `users.messages.send` | Send only. It cannot read the inbox, and it cannot create drafts or read the sender's own profile. |
| `https://www.googleapis.com/auth/documents` | `documents.get`, `documents.batchUpdate` | Read and write access to every Doc the user can open. This is the narrowest scope that works on an **existing** document chosen by the user. `drive.file` would be narrower but only covers files the app itself created or opened through a picker, so it cannot meet the brief. |

No `gmail.readonly`, `gmail.modify`, `mail.google.com`, `drive` or `userinfo` scopes are requested (brief §5). One result of this: the server **cannot find out the sender's email address** (that needs a Gmail read scope or `userinfo.email`). Claude's preview therefore says "From: your authorised Google account" rather than a specific address. See §15, decision 3.

### 6.3 Token lifecycle

```mermaid
stateDiagram-v2
    [*] --> NoToken
    NoToken --> Consent: python server.py --auth
    Consent --> Valid: user grants both scopes
    Consent --> NoToken: user cancels / denies / closes browser
    Valid --> Expired: access token expires (~1 hour)
    Expired --> Valid: refresh with refresh token, save token.json
    Expired --> Revoked: refresh fails (invalid_grant)
    Valid --> Revoked: user revokes access in Google Account
    Revoked --> NoToken: delete token.json, run --auth
    Valid --> ScopeMismatch: token missing a required scope
    ScopeMismatch --> NoToken: delete token.json, run --auth
```

`google_auth.get_credentials()` runs at the start of every tool call:

1. If `token.json` is missing: check `client_secret.json` first, so a missing or non-Desktop client (no top-level `installed` key) is reported as `CLIENT_SECRET_MISSING` / `CLIENT_SECRET_INVALID`; otherwise → `AUTH_REQUIRED` ("Run `python server.py --auth` in a terminal"). Once a token exists, the client file is not needed at runtime, because the token holds the client ID it refreshes with.
2. Load it with `Credentials.from_authorized_user_file(path)` (no `scopes` argument, so `creds.scopes` holds the scopes actually saved in the file). A malformed file → `AUTH_REQUIRED` ("token file is damaged; delete it and run `--auth`").
3. If either required scope is missing from `creds.scopes` → `AUTH_REQUIRED`.
4. If the token is not valid and there is a refresh token → `creds.refresh(google_auth_httplib2.Request(httplib2.Http(timeout=30)))` and **save** the new token. This happens **before** the Gmail or Docs call, so a network failure here is a clean `NETWORK_ERROR`: nothing has been sent yet.
5. `RefreshError` (usually `invalid_grant`) → `AUTH_REQUIRED` with the common causes: access revoked, password changed, or the 7-day expiry of test-mode tokens (§6.5).

A `threading.Lock` guards steps 1–4 so two overlapping tool calls cannot refresh and write the token at the same time.

The consent flow (`--auth` only) uses `InstalledAppFlow.from_client_config(...).run_local_server(port=0, open_browser=True, timeout_seconds=300, success_message=...)` inside `contextlib.redirect_stdout(sys.stderr)`, so the library's printed sign-in link goes to stderr. `OAUTHLIB_RELAX_TOKEN_SCOPE=1` lets a partial grant come back instead of crashing; the granted scopes are then checked, and a partial grant is refused with "tick both boxes" and not saved. It listens on a random loopback port. A cancelled or denied consent, or a closed browser, ends with a clear message on stderr and exit code 1. No partial token is written.

### 6.4 File locations and protection

| File | Default path | Override (env var) |
| --- | --- | --- |
| OAuth client | `<project>/credentials/client_secret.json` | `GWS_MCP_CLIENT_SECRET` |
| Token | `<project>/credentials/token.json` | `GWS_MCP_TOKEN` |

- Default paths are resolved from the location of `server.py`, so they work whatever directory Claude Desktop starts in.
- The token is written atomically: write `token.json.tmp`, then `os.replace`. A crash can never leave a half-written token.
- On macOS and Linux the token file is created with mode `0600` and the `credentials/` folder with `0700`. On Windows the file inherits the user-profile ACL. The README says to keep the project under the user's own profile folder (for example `C:\Users\<you>\...`), not a shared location.
- `.gitignore` covers `credentials/*` except `.gitkeep`, plus `*.json.tmp`, `client_secret*.json`, `token*.json`, `.venv/`, `__pycache__/`, `.pytest_cache/` and `.env`.

Google treats a Desktop-app client secret as not truly confidential. It still stays out of git, because it identifies the user's Cloud project and a leaked copy invites abuse.

### 6.5 Testing-mode refresh tokens expire after 7 days

When the consent screen is **External** and the publishing status is **Testing**, Google expires refresh tokens after 7 days. The user then gets `AUTH_REQUIRED` and must run `--auth` again. This is expected for a POC and is the top item in the README's troubleshooting section. Publishing the app to production removes the limit, but needs Google verification for these scopes, which is out of scope here.

### 6.6 Revoking access

Documented in the README:

1. Google Account → **Security → Your connections to third-party apps & services** (or `myaccount.google.com/connections`) → choose the app → **Remove access**.
2. Delete `credentials/token.json`.
3. To use the server again, run `python server.py --auth`.

---

## 7. Feature design

### 7.1 Input validation

Validation runs **before** any credential load or network call, so bad input never costs a Google request. All whitespace checks use `str.strip()`.

**`send_email`**

| Rule | Field(s) | Error |
| --- | --- | --- |
| Required and not blank after trimming | `to`, `subject`, `body` | `INVALID_INPUT: '<field>' is required` |
| Exactly one address: no `,` or `;`, no display name, no `<>` | `to`, `cc`, `bcc` | `INVALID_INPUT: only one address is allowed in '<field>'` |
| Address shape: `^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$`, total ≤ 254 characters, local part ≤ 64 | `to`, `cc`, `bcc` | `INVALID_INPUT: '<value>' is not a valid email address` |
| No CR, LF or other control characters except tab (blocks header injection) | `to`, `cc`, `bcc`, `subject` | `INVALID_INPUT` |
| Subject ≤ 998 characters (RFC 5322 line limit) | `subject` | `INVALID_INPUT` |
| Body ≤ 1,000,000 characters (keeps far below Gmail's 25 MB limit) | `body` | `INVALID_INPUT` |
| Empty-string `cc` or `bcc` is treated as "not given" | `cc`, `bcc` | none |
| The same address in more than one field is allowed and passed through | all | none |

Leading and trailing whitespace is trimmed from addresses only. `subject` and `body` are sent exactly as given, except that `\r\n` and `\r` line endings are normalised to `\n` before MIME encoding.

**`append_to_google_doc`**

| Rule | Error |
| --- | --- |
| `document_id` not blank | `INVALID_INPUT` |
| If it looks like a URL, it must match `https://docs.google.com/document/d/<ID>/...` and the ID is taken from it. Any other URL is rejected. | `INVALID_INPUT: that is not a Google Docs URL` |
| ID matches `^[A-Za-z0-9_-]{20,128}$` | `INVALID_INPUT: that does not look like a Google Doc ID` |
| `content` not blank after trimming | `INVALID_INPUT` |
| `content` ≤ 100,000 characters | `INVALID_INPUT` |
| `content` contains no control characters other than `\n` and `\t`, and no Private Use Area characters (U+E000–U+F8FF) | `INVALID_INPUT: the text contains characters Google Docs would silently drop` |

The last rule exists because the Docs API strips those characters on insert. Rejecting them keeps the promise that the **exact** text shown to the user is what lands in the document.

### 7.2 `send_email` flow

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant C as Claude
    participant CD as Claude Desktop
    participant S as MCP server
    participant A as google_auth
    participant G as Gmail API

    U->>C: "Email alex@example.com about..."
    C->>U: Asks for any missing field (never invents)
    C->>U: Preview: To / Cc / Bcc / Subject / full body. "Send this exact email?"
    U->>C: "Yes, send it"
    C->>CD: tools/call send_email{...}
    CD->>U: Tool approval prompt (Allow once)
    U->>CD: Allow
    CD->>S: tools/call over stdio
    S->>S: validate inputs
    alt invalid
        S-->>C: isError [INVALID_INPUT] ...
    end
    S->>A: get_credentials()
    A->>A: load token, refresh + save if expired
    alt no token / refresh failed
        S-->>C: isError [AUTH_REQUIRED] run --auth
    end
    S->>S: build EmailMessage, base64url-encode
    S->>G: users.messages.send(userId="me", body={"raw": ...})  (no retries, 30 s timeout)
    alt 2xx with id
        G-->>S: {id, threadId, labelIds}
        S-->>C: {status: "sent", message_id, ...}
        C->>U: "Sent. Message ID ..."
    else definite error (4xx, DNS, refused)
        S-->>C: isError [CODE] reason + next step
    else timeout / dropped connection / 5xx / 2xx without id
        S-->>C: isError [OUTCOME_UNKNOWN] check Gmail Sent folder, do not resend blindly
    end
```

**MIME construction**

```python
msg = EmailMessage()  # policy=email.policy.default → UTF-8, RFC 2047 subjects
msg["To"] = to
if cc:
    msg["Cc"] = cc
if bcc:
    msg["Bcc"] = bcc  # Gmail delivers to Bcc and removes the header from what recipients see
msg["Subject"] = subject
msg.set_content(body)  # text/plain; charset="utf-8"
raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
```

No `From` header is set. Gmail fills it in with the authorised account, so the caller cannot impersonate anyone (brief §4A).

**The send call**

```python
service.users().messages().send(userId="me", body={"raw": raw}).execute(num_retries=0)
```

`num_retries=0` is set on purpose and covered by a test: an automatic retry after a timeout could send the email twice (brief §10).

Success means **HTTP 2xx and a non-empty `id` in the response**. A 2xx without an `id` is treated as `OUTCOME_UNKNOWN`, never as success.

### 7.3 `append_to_google_doc` flow

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant C as Claude
    participant S as MCP server
    participant D as Docs API

    U->>C: "Append '...' to doc <ID>"
    C->>U: Preview: document ID + exact text. "Append this?"
    U->>C: "Yes"
    C->>S: tools/call append_to_google_doc{document_id, content}
    S->>S: validate, extract ID from URL if given
    S->>D: documents.get(documentId, fields="documentId,title,body(content(endIndex))")
    alt 404
        S-->>C: isError [NOT_FOUND]
    else 403
        S-->>C: isError [PERMISSION_DENIED] or [API_DISABLED]
    end
    S->>S: decide whether to start a new paragraph
    S->>D: documents.batchUpdate(insertText at endOfSegmentLocation)  (no retries)
    alt 2xx and documentId matches
        S-->>C: {status: "appended", document_title, ...}
    else definite error
        S-->>C: isError [CODE] ...
    else timeout / dropped / 5xx
        S-->>C: isError [OUTCOME_UNKNOWN] open the doc and check the end before retrying
    end
```

**Why a `documents.get` first?** It is read-only and has no side effects, and it does three useful things:

1. It reports "not found" or "no access" **before** any write, so those errors are never ambiguous.
2. It gets the document title for a clearer success message.
3. It tells us whether the document is empty, which feeds the newline rule below.

The `fields` mask keeps the response to the title and the end indexes, without the document's text.

**The append request**

```json
{
  "requests": [
    {
      "insertText": {
        "endOfSegmentLocation": {},
        "text": "\nPrototype review completed on 30 November 2026."
      }
    }
  ]
}
```

An empty `endOfSegmentLocation` means the end of the document body (of the first tab, see below). Using it means **no index is calculated or hard-coded** (brief §4B). This matters because Docs indexes count UTF-16 code units, and computing them ourselves is easy to get wrong with emoji and non-Latin scripts.

**Newline rule (predictable, documented in the README)**

Every Google Doc body ends with a newline that closes its last paragraph. `endOfSegmentLocation` inserts text **before** that final newline, so plain inserted text would be glued onto the end of the last paragraph ("...last sentence.Prototype review completed..."). To prevent that:

1. Normalise `\r\n` and `\r` in `content` to `\n`.
2. Remove **trailing** newlines from `content`. The document's own final newline already ends the paragraph, so trailing newlines would only add empty paragraphs. Leading text, inner line breaks, tabs and spaces are kept exactly.
3. If the document is **not empty** (the body's last `endIndex` is greater than 2), put **one** `\n` in front, so the appended text always starts a **new paragraph**.
4. If the document is empty, insert the text as it is, so there is no blank first line.

The result: appended text always appears as its own paragraph(s) at the very end. Existing text, including its formatting, is never touched. The new paragraph takes on the paragraph style of the previous last paragraph, which is normal Docs behaviour, and the README notes it.

**Tabs:** for documents that use Docs tabs, both the `get` and the append act on the **first tab**. Choosing a tab is out of scope for v1.

**Race note:** between the `get` and the `batchUpdate`, someone could edit the document. Only the "is the document empty?" decision depends on the `get`, and the worst case is a missing or extra blank line. `endOfSegmentLocation` still puts the text at the real end, so no `writeControl` revision pinning is used.

Success means **HTTP 2xx and the response `documentId` equals the requested ID**.

---

## 8. Error handling

### 8.1 Error codes

| Code | Meaning | Example message to the user (via Claude) |
| --- | --- | --- |
| `INVALID_INPUT` | A field is missing, blank, malformed or too long | `'to' is required.` / `'alex@' is not a valid email address.` |
| `CLIENT_SECRET_MISSING` | `credentials/client_secret.json` not found | `OAuth client file not found. Download the Desktop-app client JSON from Google Cloud and save it as credentials/client_secret.json (see README §OAuth).` |
| `CLIENT_SECRET_INVALID` | The JSON is unreadable or is not a Desktop-app client | `The OAuth client file is not a Desktop-app client. Create a client of type "Desktop app".` |
| `AUTH_REQUIRED` | No token, damaged token, missing scope, refresh refused | `Google sign-in is needed. In a terminal run: <python> server.py --auth` (plus the likely cause) |
| `API_DISABLED` | 403 with reason `accessNotConfigured` / `SERVICE_DISABLED` | `The Gmail API is not enabled in your Google Cloud project. Enable it under APIs & Services → Library, wait a minute, then try again.` |
| `PERMISSION_DENIED` | 403 from Docs: no edit access, or a view/comment-only document | `Your Google account cannot edit this document. Ask the owner for edit access.` |
| `INSUFFICIENT_SCOPE` | 403 `insufficientPermissions` / `ACCESS_TOKEN_SCOPE_INSUFFICIENT` | `The saved sign-in is missing a permission. Delete credentials/token.json and run --auth again.` |
| `NOT_FOUND` | 404 from Docs | `No Google Doc with this ID was found, or it is not shared with your account. Check the ID in the document URL.` |
| `RATE_LIMITED` | 429, or 403 with `rateLimitExceeded`, `userRateLimitExceeded`, `dailyLimitExceeded` or `quotaExceeded` | `Google rate limit reached. Nothing was sent. Wait a few minutes and try again.` |
| `GOOGLE_API_ERROR` | Any other definite 4xx | `Gmail rejected the request: <Google's short reason>.` |
| `NETWORK_ERROR` | The request never reached Google: DNS failure, connection refused, no network, or a failed token refresh | `Could not reach Google. Nothing was sent. Check your internet connection.` |
| `OUTCOME_UNKNOWN` | The request may have reached Google: timeout, connection dropped mid-request, 5xx, or a 2xx without confirmation | See §8.3 |
| `INTERNAL_ERROR` | Unexpected bug | `Unexpected error in the MCP server. Details were written to the server log.` |

### 8.2 Mapping rules (`errors.py`)

- `googleapiclient.errors.HttpError`: read `resp.status` and the first `reason` in `error_details` (and the JSON `error.status`). Map by status and reason as in the table. The user sees **only** Google's short `message` text, trimmed to 200 characters, never the request URL. The URL contains the document ID, which is harmless, but the policy is "no raw transport details".
- Status 500, 502, 503 or 504 → `OUTCOME_UNKNOWN` for the write call (`send` / `batchUpdate`). The same statuses on the read-only `documents.get` → `GOOGLE_API_ERROR` ("Google Docs is having trouble; nothing was changed").
- `httplib2.ServerNotFoundError`, `ConnectionRefusedError`, `socket.gaierror`, and any exception raised **during token refresh** → `NETWORK_ERROR`: definitely not sent.
- `TimeoutError` / `socket.timeout`, `ConnectionResetError`, `http.client.RemoteDisconnected`, `BrokenPipeError`, and `ssl.SSLError` raised during the write call → `OUTCOME_UNKNOWN`.
- `google.auth.exceptions.RefreshError` → `AUTH_REQUIRED`.
- Anything else → `INTERNAL_ERROR`. The exception type and a redacted message go to stderr; the stack trace goes to stderr only.

### 8.3 Ambiguous outcomes (no automatic retry)

Neither write call is ever retried automatically, not by our code and not by the client library (`num_retries=0`).

- **Email:** `[OUTCOME_UNKNOWN] The email may or may not have been sent: the connection to Gmail was interrupted. Open Gmail → Sent and search for subject "<subject>". If it is there, do not send again. If it is not, you can ask me to send it again.`
- **Doc:** `[OUTCOME_UNKNOWN] The text may or may not have been appended. Open the document and look at the end. Retry only if the text is not there, to avoid adding it twice.`

The tool descriptions (§5.3) also tell Claude not to retry after `OUTCOME_UNKNOWN` unless the user asks.

### 8.4 Brief §9 cases → handling

| Brief §9 case | Code / behaviour |
| --- | --- |
| OAuth consent cancelled or fails | `--auth` exits 1 with a clear stderr message; no token written. Tool calls then return `AUTH_REQUIRED`. |
| Token missing, invalid or not refreshable | `AUTH_REQUIRED` with the cause |
| Gmail or Docs API disabled | `API_DISABLED`, naming which API |
| Invalid recipient | `INVALID_INPUT` before any network call |
| Empty required email field or doc content | `INVALID_INPUT` |
| Doc ID invalid or document does not exist | `INVALID_INPUT` (format) or `NOT_FOUND` (from `documents.get`) |
| No permission to edit the doc | `PERMISSION_DENIED` (from `get`, or from `batchUpdate` for view-only docs) |
| Quota, network or service errors | `RATE_LIMITED`, `NETWORK_ERROR`, `GOOGLE_API_ERROR` or `OUTCOME_UNKNOWN` |
| Cannot initialise a Google API client | `CLIENT_SECRET_*` / `AUTH_REQUIRED`, or `INTERNAL_ERROR` if `build()` itself fails |

---

## 9. Security and user control

### 9.1 Confirmation, in layers

| Layer | Mechanism | Strength |
| --- | --- | --- |
| 1. Claude's behaviour | Tool descriptions require a full preview and an explicit yes; the README's example prompts ask for it too | Strong in normal use, but it is model behaviour |
| 2. Claude Desktop tool approval | Desktop asks before each tool call. The README says to choose **Allow once** for `send_email` and never "Always allow". | A human click per call, enforced by the client |
| 3. Server-side validation | Strict input checks, no sender override, no header injection, no hidden extra actions | Enforced in code, independent of the model |
| 4. Least privilege | Only `gmail.send` + `documents`; no read, delete or Drive tools | Limits the damage of any mistake |

A server-side `confirmed: true` parameter was **considered and rejected**. The model would fill it in itself, so it adds no real protection, and it would change the input schema the brief fixes. MCP *elicitation* (the server asking the client to confirm) is a better future option once Claude Desktop supports it reliably (§15, decision 5).

### 9.2 Threat model (POC scale)

| Threat | Mitigation |
| --- | --- |
| **Prompt injection**: a web page or document that Claude reads tells it to email data somewhere | The confirmation layers in §9.1. Nothing sends without the user seeing the exact recipient and body. No inbox-read tool exists, so the server cannot be used to pull mail out. |
| Duplicate send after a timeout | No retries anywhere; `OUTCOME_UNKNOWN` plus verification steps |
| Header injection through `subject` / addresses | CR/LF rejected; `EmailMessage` builds the headers |
| Sender spoofing | No `From` input; Gmail sets the sender |
| Token or secret leakage through git | `.gitignore`, an empty `credentials/` folder in the repo, README warning |
| Token or secret leakage through logs or tool results | Redaction rules (§11); the error mapper never includes raw exceptions; tests check results contain no token-like strings |
| Local token theft | User-only file permissions (§6.4); README explains how to revoke |
| Silently changed text in a doc | Control and PUA characters rejected rather than stripped by Google; trailing-newline rule documented |
| Overwriting a document | Only `insertText` at the end is ever sent; there is no code path for delete or replace |

---

## 10. Claude Desktop integration

### 10.1 Config file location

Open it from Claude Desktop with **Settings → Developer → Edit Config**. That always opens the right file. Typical paths:

| OS | Path |
| --- | --- |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |

### 10.2 Snippet

Windows (use absolute paths, with doubled backslashes inside JSON):

```json
{
  "mcpServers": {
    "google-workspace": {
      "command": "C:\\Users\\<you>\\projects\\google-workspace-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\<you>\\projects\\google-workspace-mcp\\server.py"]
    }
  }
}
```

macOS:

```json
{
  "mcpServers": {
    "google-workspace": {
      "command": "/Users/<you>/projects/google-workspace-mcp/.venv/bin/python",
      "args": ["/Users/<you>/projects/google-workspace-mcp/server.py"]
    }
  }
}
```

Optional `env` block, only when the credential files live somewhere other than `credentials/`:

```json
"env": {
  "GWS_MCP_CLIENT_SECRET": "C:\\Users\\<you>\\AppData\\Roaming\\google-workspace-mcp\\client_secret.json",
  "GWS_MCP_TOKEN": "C:\\Users\\<you>\\AppData\\Roaming\\google-workspace-mcp\\token.json"
}
```

Pointing `command` at the **virtual environment's Python** means Claude Desktop uses the installed dependencies without any activation step, and no terminal needs to stay open (brief §7). If a `mcpServers` block already exists, merge `"google-workspace"` into it instead of adding a second block.

### 10.3 Verifying

1. Fully quit Claude Desktop (on Windows also from the system tray) and start it again.
2. Open the tools/connectors menu in the chat box: `google-workspace` should be listed with `send_email` and `append_to_google_doc`.
3. If it is missing or shows an error, read the server log: on Windows `%APPDATA%\Claude\logs\mcp-server-google-workspace.log`, on macOS `~/Library/Logs/Claude/mcp-server-google-workspace.log`. Settings → Developer also shows the server status.

---

## 11. Logging and diagnostics

- `logging.basicConfig(stream=sys.stderr, level=INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")`. The level can be raised with `GWS_MCP_LOG_LEVEL=DEBUG`.
- `print()` is not used anywhere in the codebase (a test checks this). `--auth` and `--check` also write to stderr.
- `googleapiclient.discovery_cache` is set to `ERROR`, and `httplib2.debuglevel` stays `0`. A higher debug level would print request headers, including the `Authorization: Bearer` token.

**Logged per tool call (INFO):** tool name, outcome code, duration, Gmail message ID or document ID, and the number of recipients per field.

**Never logged, at any level:** email bodies, appended content, subjects, full recipient addresses, access or refresh tokens, client secrets, authorisation codes, or the raw text of a `token.json` or `client_secret.json` parse error.

The one-line INFO record per tool call shows the `to` address masked (`a***@example.com`) and only whether `cc`/`bcc` were given. The SDK also logs each `ToolFailure` message at INFO; those messages never contain field values. A `redact()` helper replaces anything that looks like `ya29.…` (access token), `1//…` (refresh token) or `GOCSPX-…` (client secret) before any exception message is logged.

---

## 12. Concurrency and lifecycle

- Claude Desktop starts one server process with one stdio session. In practice calls arrive one at a time, but the design does not depend on it.
- The tools are synchronous and blocking. That is acceptable for a single-user POC. The SDK runs synchronous tools on a worker thread (`anyio.to_thread`), so the lock in §6.3 is what keeps two overlapping refreshes from writing the token at the same time.
- Gmail and Docs service objects are **built per call** from fresh credentials. This avoids holding a stale token in a cached client and keeps refresh-and-save in one place. With `cache_discovery=False` and the bundled discovery documents, building is cheap.
- On EOF of stdin (Claude Desktop quitting), `mcp.run()` returns and the process exits. Nothing is left running in the background.

---

## 13. Testing strategy

### 13.1 Automated (pytest, no network, no real credentials)

Fakes: a `MagicMock` Gmail service where `users().messages().send().execute()` is scripted, a fake Docs service for `get` and `batchUpdate`, fake `Credentials` objects, and `HttpError` instances built from `httplib2.Response({"status": ...})` plus a JSON error body.

| Area | Tests |
| --- | --- |
| Gmail validation | missing or blank `to` / `subject` / `body`; invalid addresses; two addresses; display-name form; CR/LF in subject; over-long fields; empty-string `cc` treated as absent |
| MIME | decoding `raw` gives the right To/Cc/Bcc/Subject; UTF-8 body and non-ASCII subject survive; no `From` header; text/plain only |
| Gmail send | success returns `message_id`; `num_retries=0` was passed; 2xx without `id` → `OUTCOME_UNKNOWN`; 400/403/429 → definite codes; 503 and timeout → `OUTCOME_UNKNOWN`; `send` called **exactly once** in every failure test |
| Docs validation | blank ID or content; URL extraction; non-Docs URL rejected; control and PUA characters rejected |
| Docs append | request uses `endOfSegmentLocation` with no `index`; only `insertText` requests are sent; newline rule for empty and non-empty docs; trailing newlines stripped; 404 → `NOT_FOUND`; 403 → `PERMISSION_DENIED`; disabled API → `API_DISABLED`; timeout on `batchUpdate` → `OUTCOME_UNKNOWN`; `batchUpdate` never called when `get` fails |
| Auth | missing client secret; wrong client type; missing token; damaged token; missing scope; refresh success saves the token atomically; `RefreshError` → `AUTH_REQUIRED`; no browser is opened in server mode |
| Errors | every row of §8.1 mapped from a synthetic exception; messages contain no `ya29.`, `1//`, `GOCSPX-` or URLs |
| Server | `list_tools()` returns exactly the two names; schemas have the right required and optional fields; docstrings mention confirmation; importing `server` writes nothing to stdout (`capsys`); unexpected exception → `INTERNAL_ERROR` with a generic message |

Command: `python -m pytest`.

### 13.2 Manual checklist (`Docs/manual-test-checklist.md`)

These steps cannot be automated safely. Use a **dedicated test recipient** and a **disposable Google Doc**.

1. `python server.py --check` passes after `--auth`.
2. Claude Desktop lists both tools.
3. Ask Claude to send an email with a missing subject → Claude asks for it rather than inventing one.
4. Full email request → Claude shows the preview and waits; "yes" → message arrives; the message ID is shown; it appears in Gmail Sent.
5. With CC and BCC → both receive it; the BCC address is not visible to the To or CC recipient.
6. Invalid address → clear error, nothing sent.
7. Append to the test doc → preview shown first; the text appears as a new last paragraph; earlier content unchanged (compare with version history).
8. Append to an empty doc → no blank first line.
9. Non-existent doc ID, and a doc you only have view access to → understandable errors, nothing changed.
10. Disable the Docs API in Cloud Console → `API_DISABLED`. Re-enable it.
11. Delete `token.json` → `AUTH_REQUIRED` with the `--auth` instruction.
12. Revoke access in the Google Account → `AUTH_REQUIRED` after the access token expires.
13. Disconnect the network mid-send (best effort) → `NETWORK_ERROR` or `OUTCOME_UNKNOWN`, never "sent".
14. Check the server log: no bodies, document text, tokens or secrets.

---

## 14. Requirements traceability

| Brief requirement | Where it is met |
| --- | --- |
| §2 Python 3.11+, FastMCP (`MCPServer` in SDK 2.x), stdio, official Google APIs, bounded deps | §3, §5.2 |
| §3 Claude Desktop starts the server and discovers both tools | §5.2, §10 |
| §4A `send_email` inputs, MIME, `users.messages.send`, `userId="me"` | §5.3, §7.2 |
| §4A validation, no sender impersonation, message ID returned | §7.1, §7.2, §5.4 |
| §4B `append_to_google_doc`, `batchUpdate` + `insertText` + `endOfSegmentLocation` | §7.3 |
| §4B existing content preserved, predictable newline behaviour | §7.3 newline rule |
| §5 Desktop-app OAuth, two scopes only, local token, refresh, revoke | §6 |
| §6 tool descriptions, typed schemas, predictable results, stderr logging | §5.3, §5.4, §11 |
| §7 Claude Desktop config with absolute paths, no separate terminal | §10 |
| §9 error cases | §8.4 |
| §10 confirmation, least privilege, no auto-retry, ambiguous outcomes | §9, §8.3 |
| §11 tests and manual checklist | §13 |
| §12 deliverables (code, deps, `.gitignore`, README, tests, prompts) | §4, README |

---

## 15. Open decisions

| # | Decision | Proposed default |
| --- | --- | --- |
| 1 | Token location: project `credentials/` or a user config folder | Project `credentials/` for beginner clarity, with env-var overrides (§6.4) |
| 2 | Accept a full Docs URL in `document_id` | Yes. The ID is extracted deterministically; other URLs are rejected. |
| 3 | Show the real sender address in the preview | No. It would need an extra read scope. The preview says "your authorised Google account". |
| 4 | Add a read-only tool to show a document's title before confirmation | No. The brief fixes two tools. The title appears in the success result instead. |
| 5 | Server-side confirmation through MCP elicitation | Not in v1; revisit when Claude Desktop support is reliable |
| 6 | Packaging: `requirements.txt` + venv, or `uv` + `pyproject.toml` | `requirements.txt` + venv, which is more familiar to beginners |

---

## 16. Relationship to the Groww Weekly Review Pulse

This server is a **separate proof of concept**. It is not wired into the Groww pipeline in this repository, and as specified it would **not** be a drop-in publisher for it:

- The pulse pipeline must **create Gmail drafts, not send email**. That needs the `gmail.compose` scope and a `drafts.create` tool, and the brief here allows only `gmail.send`.
- The pulse pipeline **creates or updates** a document each week. This server only **appends** to an existing document.

If this server is later reused for the pulse, those two tools would be a deliberate v2 change to this design, recorded here first, and checked against the Groww project's own rules (draft only, MCP-first, no PII).

**v2 (2026-12-19): done.** Four tools were added for the pulse, so it can publish through the Render-hosted server:

| Tool | Google calls | Design notes |
| --- | --- | --- |
| `create_gmail_draft` | `users.drafts.create` | Same validation as `send_email`. `text/plain`, or `multipart/alternative` with an optional HTML part. No code path sends the draft. |
| `create_google_doc` | `documents.create`, then one `batchUpdate`; optional `drive.files.update` to move it into a folder | If the content write fails, the error names the new doc id so the caller can fill it with `replace_google_doc_content`. |
| `replace_google_doc_content` | `documents.get`, then one `batchUpdate` (delete body, insert, style) | Atomic: the doc is either fully replaced or unchanged. Annotated destructive and idempotent. |
| `find_google_docs` | `drive.files.list` with an exact `name` query | Read-only. Sees only files this app created (`drive.file`). |

- **Formatting:** create and replace turn simple Markdown into Docs styles (`#`–`###` headings, `-` bullets as "•", `**bold**`, `_italic_`, `[text](https://...)` links, backslash escapes). Indexes are counted in UTF-16 code units, as the Docs API does, so emoji don't shift the styles.
- **Scopes** grow from two to four: `gmail.compose` (drafts) and `drive.file` (only files this app created). Existing tokens lack them, so the server answers `AUTH_REQUIRED` until `--auth` is run again and `GOOGLE_TOKEN_JSON` is updated (README §12.5).
- **Errors** reuse §8: no retries, `OUTCOME_UNKNOWN` for ambiguous writes, `NOT_FOUND` for a deleted doc (the pulse then creates a new one).
- **Rules:** the pulse only maps the four tools above, refuses any mapped tool whose name contains "send", and sends no review text beyond the validated note.

---

## 17. Hosted mode (Railway or Render)

Added in v1.2. The full Railway plan, runbooks and checklists are in [deployment-plan.md](deployment-plan.md); the Render steps are in the README, section 12 (same image, Render sets `PORT` and `RENDER_EXTERNAL_HOSTNAME`). This section records what the code does.

### 17.1 Run modes

`server.py` builds the server with `create_server(**kwargs)`, which registers the same tools on a fresh `MCPServer`. The module-level `mcp = create_server()` is the stdio server, unchanged. `python server.py --http` calls `http_server.main()`, which builds a second server with auth and serves it with uvicorn on `0.0.0.0:$PORT`.

### 17.2 HTTP app (`http_server.py`)

| Piece | Behaviour |
| --- | --- |
| `/mcp` | Streamable HTTP, `stateless_http=True` and `json_response=True`. Nothing is lost on restart; replies are plain JSON. |
| Bearer auth | `MCPServer(token_verifier=StaticTokenVerifier, auth=AuthSettings(issuer_url=https://<host>, resource_server_url=None))`. The SDK's `RequireAuthMiddleware` returns 401 before any tool runs. The comparison is constant-time (`hmac.compare_digest`). No protected-resource metadata is published, since there is no OAuth authorization server. |
| Host / Origin check | `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=[host, host:*], allowed_origins=[])`. A wrong `Host` gets 421; any browser `Origin` gets 403. |
| `/healthz` | `custom_route`, GET, no auth, no Host check (Railway's checker uses its own hostname), never calls Google. |
| Fail closed | `load_config()` refuses to start (exit code 2, message on stderr) if `MCP_AUTH_TOKEN` is under 32 characters, if no hostname is found (`PUBLIC_HOST`, else Railway's `RAILWAY_PUBLIC_DOMAIN`, else Render's `RENDER_EXTERNAL_HOSTNAME`), or if `PORT` is not a number. |
| Logs | uvicorn access log off; `mcp.server.streamable_http` raised to WARNING (stateless mode logs a line per request otherwise). Invalid tokens are logged as a warning, without the token. |

### 17.3 Credentials from variables (`google_auth.py`)

- `GOOGLE_TOKEN_JSON`, when set, takes priority over the token file. It is parsed once, scope-checked, cached in memory, and refreshed in memory only, never written to disk. A changed variable value is reloaded. Refresh failure gives `AUTH_REQUIRED`, telling the user to re-run `--auth` locally and update the variable.
- `GOOGLE_CLIENT_SECRET_JSON`, when set, takes priority over the client file. It goes through the same Desktop-app check.
- `--check` reports which source it used. `--auth` refuses to run while `GOOGLE_TOKEN_JSON` is set, so it never writes a file the server would ignore.

### 17.4 Packaging

- `Dockerfile`: `python:3.12-slim`, installs `requirements.txt`, copies only the six `.py` modules, runs as non-root uid 10001, `CMD python server.py --http`.
- `.dockerignore` excludes `credentials/`, every `*.json` except `railway.json`, `.venv`, tests and docs.
- `render.yaml`: Render Blueprint (Docker runtime, `/healthz`, one instance, the three secrets as `sync: false`). Render is the live host since 2026-12-19.
- Start-up log names the deployed commit (`RENDER_GIT_COMMIT`, else `RAILWAY_GIT_COMMIT_SHA`).
- `railway.json`: Dockerfile builder, `/healthz` health check, restart `ON_FAILURE` (5 retries), 1 replica, sleeping off, watch pattern `/google-workspace-mcp/**`.

### 17.5 Tests

`tests/test_http.py` covers config fail-closed cases, 401 without or with a wrong token (and that no tool runs), tool listing and a tool call over HTTP, wrong Host (421), browser Origin (403), `/healthz` with any Host, and the uvicorn options. `tests/test_google_auth.py` covers the `GOOGLE_TOKEN_JSON` and `GOOGLE_CLIENT_SECRET_JSON` paths.


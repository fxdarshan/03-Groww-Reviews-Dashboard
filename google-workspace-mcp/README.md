# Google Workspace MCP Server (Gmail send + Google Docs append)

A small local **MCP server** for **Claude Desktop**. It lets Claude do two things with **your own Google account**:

| Tool | What it does |
| --- | --- |
| `send_email` | Sends a plain-text email from your Gmail account (one address each in To, Cc, Bcc). |
| `append_to_google_doc` | Adds plain text as a new paragraph at the end of an existing Google Doc. Existing text is never changed. |

It uses the official Gmail, Google Docs and Drive APIs with Google OAuth 2.0, and asks for four permissions: **send email** (`gmail.send`), **create drafts** (`gmail.compose`), **Google Docs** (`documents`) and **files this app created** (`drive.file`). It cannot read your inbox or browse the rest of your Drive.

Since v2 it has six tools: `send_email` and `append_to_google_doc` (the original two), plus `create_gmail_draft`, `create_google_doc`, `replace_google_doc_content` and `find_google_docs`, which the Groww pulse uses to publish its weekly doc and draft (see [section 13](#13-tools-for-the-groww-pulse-v2)).

Claude always shows you the exact email or text and asks for your confirmation before it calls a tool. Claude Desktop also asks you to approve each tool call.

- Design: [Docs/architecture.md](Docs/architecture.md)
- Brief: [Docs/problem-statement.md](Docs/problem-statement.md)
- Manual test steps: [Docs/manual-test-checklist.md](Docs/manual-test-checklist.md)

---

## Contents

1. [Project files](#1-project-files)
2. [Install Python and the project](#2-install-python-and-the-project)
3. [Google Cloud setup (one time)](#3-google-cloud-setup-one-time)
4. [Sign in to Google (one time)](#4-sign-in-to-google-one-time)
5. [Connect to Claude Desktop](#5-connect-to-claude-desktop)
6. [Using the tools](#6-using-the-tools)
7. [How results and errors look](#7-how-results-and-errors-look)
8. [Security notes and revoking access](#8-security-notes-and-revoking-access)
9. [Troubleshooting](#9-troubleshooting)
10. [Running the tests](#10-running-the-tests)
11. [Deploy to Railway (remote, optional)](#11-deploy-to-railway-remote-optional)
12. [Deploy to Render (remote, optional)](#12-deploy-to-render-remote-optional)

---

## 1. Project files

```text
google-workspace-mcp/
├── server.py              # MCP server, the six tools, and the --auth / --check / --http modes
├── http_server.py         # hosted mode: Streamable HTTP, bearer-token auth, /healthz
├── google_auth.py         # OAuth: token load/refresh/save, sign-in flow, API clients
├── gmail_service.py       # email checks, MIME message, Gmail users.messages.send
├── docs_service.py        # document ID + text checks, Docs documents.get / batchUpdate
├── errors.py              # error codes, Google error mapping, secret redaction
├── requirements.txt       # runtime dependencies (bounded versions)
├── requirements-dev.txt   # + pytest
├── pytest.ini, ruff.toml  # test and lint settings
├── .gitignore             # keeps credentials, tokens and .venv out of git
├── Dockerfile, .dockerignore   # container for hosted mode
├── render.yaml, railway.json   # Render Blueprint (section 12) and Railway config (section 11)
├── credentials/           # put client_secret.json here; token.json is created here
│   └── .gitkeep
├── Docs/
│   ├── architecture.md
│   ├── problem-statement.md
│   ├── deployment-plan.md
│   └── manual-test-checklist.md
└── tests/                 # pytest suite (no real Google calls)
```

---

## 2. Install Python and the project

You need **Python 3.11 or newer**.

**Windows**

1. Install Python from [python.org/downloads](https://www.python.org/downloads/). In the installer, tick **Add python.exe to PATH**.
2. Open **PowerShell** in the `google-workspace-mcp` folder and run:

```powershell
python --version
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS / Linux**

```bash
python3 --version
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

You do not need to "activate" the virtual environment: every command here calls the Python inside `.venv` directly. (If you prefer, activate it with `.\.venv\Scripts\Activate.ps1` on Windows or `source .venv/bin/activate` on macOS/Linux, and then use plain `python`.)

---

## 3. Google Cloud setup (one time)

You create your own small Google Cloud project so that the sign-in belongs to you. It is free for this use.

1. **Create a project.** Go to [console.cloud.google.com](https://console.cloud.google.com/). In the project picker at the top, choose **New project**, give it a name (for example `claude-workspace-mcp`) and create it. Make sure it is selected.
2. **Enable the two APIs.** Go to **APIs & Services → Library**. Search for **Gmail API** and click **Enable**. Do the same for **Google Docs API**.
3. **Configure the OAuth consent screen.** Go to **APIs & Services → OAuth consent screen** (in newer consoles this is **Google Auth Platform**). Click **Get started** and fill in:
   - **App name**: anything, for example `Claude Workspace MCP`.
   - **User support email** and **developer contact email**: your address.
   - **Audience / User type**: **External** (for a personal `@gmail.com` account). *Internal* only works inside a Google Workspace organisation.
4. **Add yourself as a test user.** Under **Audience → Test users**, click **Add users** and enter the Google account you will use with Claude. Leave the publishing status as **Testing**.
5. **(Optional) Declare the scopes.** Under **Data access**, add `https://www.googleapis.com/auth/gmail.send`, `https://www.googleapis.com/auth/gmail.compose`, `https://www.googleapis.com/auth/documents` and `https://www.googleapis.com/auth/drive.file`. Also enable the **Google Drive API** in the project (next to Gmail and Docs).
6. **Create the OAuth client.** Go to **Clients** (or **APIs & Services → Credentials → Create credentials → OAuth client ID**). Choose application type **Desktop app**, give it a name and click **Create**.
7. **Download the JSON.** Click **Download JSON** and save the file as:

```text
google-workspace-mcp/credentials/client_secret.json
```

The file name matters. This file is ignored by git; never commit or share it.

> **Testing mode limit:** while your app is in **Testing**, Google expires the sign-in after **7 days**. When that happens the tools report `AUTH_REQUIRED` and you run the sign-in command again (section 4). This is normal for a personal proof of concept.

---

## 4. Sign in to Google (one time)

Run this once in a terminal, in the `google-workspace-mcp` folder. It is also the "first run" check of the server.

**Windows**

```powershell
.\.venv\Scripts\python.exe server.py --auth
```

**macOS / Linux**

```bash
./.venv/bin/python server.py --auth
```

What happens:

1. Your browser opens a Google sign-in page. (If it does not, copy the link printed in the terminal into your browser.)
2. Sign in with the account you added as a **test user**.
3. Google warns *"Google hasn't verified this app"*. That is expected for your own testing app: click **Continue**.
4. **Tick both boxes**: send email on your behalf, and see/edit your Google Docs. Click **Continue**.
5. The browser says *Sign-in complete*. The terminal says `Signed in. Token saved to ...credentials\token.json`.

Then check everything:

```powershell
.\.venv\Scripts\python.exe server.py --check
```

Every line should say `[OK]`, ending with `Ready for Claude Desktop.` The check does not send email or touch any document.

The saved token (`credentials/token.json`) lets the server work without signing in each time. Access tokens are refreshed automatically. Keep the file private.

---

## 5. Connect to Claude Desktop

### 5.1 Find your two absolute paths

You need the full path to the virtual environment's Python and to `server.py`. In PowerShell, in the `google-workspace-mcp` folder:

```powershell
(Resolve-Path .\.venv\Scripts\python.exe).Path; (Resolve-Path .\server.py).Path
```

On macOS / Linux:

```bash
echo "$PWD/.venv/bin/python"; echo "$PWD/server.py"
```

### 5.2 Edit the Claude Desktop config

In Claude Desktop open **Settings → Developer → Edit Config**. This opens `claude_desktop_config.json`, usually at:

| OS | Path |
| --- | --- |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |

Add the server under `mcpServers`, using **your** paths.

**Windows** (in JSON every backslash is written twice):

```json
{
  "mcpServers": {
    "google-workspace": {
      "command": "C:\\Users\\YOUR_NAME\\projects\\google-workspace-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\YOUR_NAME\\projects\\google-workspace-mcp\\server.py"]
    }
  }
}
```

**macOS**:

```json
{
  "mcpServers": {
    "google-workspace": {
      "command": "/Users/YOUR_NAME/projects/google-workspace-mcp/.venv/bin/python",
      "args": ["/Users/YOUR_NAME/projects/google-workspace-mcp/server.py"]
    }
  }
}
```

How to adjust it:

- Replace both paths with the output of step 5.1. If your path contains spaces, that is fine inside the JSON string.
- If the file already has an `mcpServers` block, add the `"google-workspace": { ... }` entry inside it (separated from the other entries by a comma). Do not add a second `mcpServers` block.
- Using the `.venv` Python means no terminal has to stay open: Claude Desktop starts and stops the server itself.

**Optional:** to keep the credential files somewhere else (for example a user-only folder), add an `env` block next to `args`:

```json
"env": {
  "GWS_MCP_CLIENT_SECRET": "C:\\Users\\YOUR_NAME\\AppData\\Roaming\\google-workspace-mcp\\client_secret.json",
  "GWS_MCP_TOKEN": "C:\\Users\\YOUR_NAME\\AppData\\Roaming\\google-workspace-mcp\\token.json"
}
```

Set the same two environment variables in your terminal when you run `--auth` or `--check`, so they use the same files. `GWS_MCP_LOG_LEVEL=DEBUG` gives more detailed (still redacted) logs.

### 5.3 Restart and verify

1. **Fully quit** Claude Desktop (on Windows, also right-click its tray icon → Quit) and open it again.
2. In a chat, open the tools / connectors menu (the slider or plug icon in the message box). You should see **google-workspace** with its six tools (**send_email**, **create_gmail_draft**, **append_to_google_doc**, **create_google_doc**, **replace_google_doc_content**, **find_google_docs**).
3. If the server is missing or shows an error, see [Troubleshooting](#9-troubleshooting).

---

## 6. Using the tools

Claude collects what it needs, shows you the exact email or text, and waits for your confirmation. Then Claude Desktop asks you to approve the tool call: choose **Allow once**. For `send_email`, avoid "Always allow", so that every email gets your explicit click.

### Example prompts

**Send an email**

> Send an email to alex@example.com with the subject "Project update" and the body "The prototype is ready for review." Show me the complete email and ask me to confirm before sending it.

**With CC and BCC**

> Email test-recipient@example.com, cc my-alias@example.com and bcc archive@example.com. Subject: "Weekly check-in". Body: "All tasks are on track." Show me the full email first and wait for my yes.

**Append to a Google Doc**

> Append the following note to my Google Doc with ID `YOUR_DOCUMENT_ID`: "Prototype review completed on 30 November 2026." Show me the document ID and exact text, then ask me to confirm before appending it.

**Using the document URL**

> Add the line "Action item: share the demo recording" to https://docs.google.com/document/d/YOUR_DOCUMENT_ID/edit — show me exactly what you will append first.

### Finding a document ID

In `https://docs.google.com/document/d/1AbC...xyz/edit`, the ID is the part between `/d/` and `/edit` (`1AbC...xyz`). The tool also accepts the full Docs URL.

### How appended text is placed (newline rule)

- The text is always added as a **new paragraph at the very end** of the document (the first tab, if the document uses tabs).
- If the document is **empty**, the text becomes its first line (no blank line before it).
- **Trailing** line breaks in your text are dropped (they would only create empty paragraphs). Everything else, including inner line breaks, tabs and spaces, is kept exactly.
- Existing text and formatting are never changed. The new paragraph takes the paragraph style of the previous last paragraph, which is normal Google Docs behaviour.
- Text containing invisible control characters or private-use characters is rejected, because Google Docs would silently drop them and the result would differ from what you confirmed.

### Limits (version 1)

- One address in each of To, Cc and Bcc; bare addresses only (`alex@example.com`, not `Alex <alex@example.com>`).
- `send_email` is plain text only: no HTML, attachments, replies or forwards. `create_gmail_draft` adds an optional HTML part, and never sends.
- Documents: append, create, replace the whole body, and find by exact title. `find_google_docs` only sees docs this server created (`drive.file`). No reading or deleting documents.
- Subject up to 998 characters, body up to 1,000,000 characters, appended text up to 100,000 characters.

---

## 7. How results and errors look

On success the tool returns a short summary, for example `Email sent to alex@example.com. Gmail message ID 18c1f0a2b3d4e5f6.` or `Text appended to the end of 'Prototype notes' (1AbC...xyz).`

On failure, Claude shows a message that starts with a code and says what to do next:

| Code | Meaning |
| --- | --- |
| `INVALID_INPUT` | A field is missing, blank or malformed. Nothing was sent or changed. |
| `CLIENT_SECRET_MISSING` / `CLIENT_SECRET_INVALID` | `credentials/client_secret.json` is missing, or is not a *Desktop app* client. |
| `AUTH_REQUIRED` | No sign-in yet, or it expired or was revoked: run `server.py --auth`. |
| `API_DISABLED` | The Gmail API or Google Docs API is not enabled in your Cloud project. |
| `PERMISSION_DENIED` | Your account cannot edit that document (or Gmail refused the send). |
| `INSUFFICIENT_SCOPE` | The saved sign-in is missing a permission: delete `token.json`, run `--auth`, tick both boxes. |
| `NOT_FOUND` | No document with that ID, or it is not shared with you. |
| `RATE_LIMITED` | Google quota reached. Wait and try again. |
| `GOOGLE_API_ERROR` | Google rejected the request for another reason (shown in the message). |
| `NETWORK_ERROR` | Google could not be reached. Nothing was sent or changed. |
| `OUTCOME_UNKNOWN` | The connection dropped after the request was sent, so it may or may not have happened. See below. |
| `INTERNAL_ERROR` | A bug in the server. Details are in the server log (secrets removed). |

**`OUTCOME_UNKNOWN` — never retried automatically.** Retrying could send the same email twice or append the same text twice. So the server stops and tells you to check:

- **Email:** open Gmail → **Sent** and look for the subject. If it is there, do not send again.
- **Document:** open the document and look at the end. Retry only if the text is not there.

---

## 8. Security notes and revoking access

- **Least privilege:** only `gmail.send`, `gmail.compose`, `documents` and `drive.file` are requested. No inbox reading, and Drive access only to files this server created. (Because of this, the server cannot look up your own email address; the preview says "your authorised Google account".)
- **The sender is always you.** There is no "from" input.
- **Secrets stay local.** `client_secret.json` and `token.json` live in `credentials/` (or the paths you set), are ignored by git, and are never included in tool results or logs. On macOS/Linux the token file is created readable by you only. On Windows, keep the project inside your own user folder.
- **Logs** go to standard error, which Claude Desktop saves in its MCP log file. They never include email bodies, subjects, document text, full addresses, tokens or secrets.
- **No automatic or scheduled actions.** Every send and append comes from a tool call that you approved.

### Revoke access

1. Open [myaccount.google.com/connections](https://myaccount.google.com/connections) (Google Account → **Security** → **Your connections to third-party apps & services**), choose your app, and click **Delete all connections** / **Remove access**.
2. Delete the local token file: `credentials/token.json`.
3. To use the server again later, run `server.py --auth`.

To switch to a different Google account, delete `credentials/token.json` and run `--auth` again (the new account must be a test user).

---

## 9. Troubleshooting

**Where are the logs?** Claude Desktop writes the server's standard error to:

- Windows: `%APPDATA%\Claude\logs\mcp-server-google-workspace.log` (also `mcp.log` in the same folder)
- macOS: `~/Library/Logs/Claude/mcp-server-google-workspace.log`

**Settings → Developer** in Claude Desktop also shows whether the server is running.

| Problem | Fix |
| --- | --- |
| The tools do not appear in Claude Desktop | Check the JSON is valid (no missing commas or braces) and both paths exist. Paths must be absolute and, on Windows, use `\\`. Fully quit and reopen Claude Desktop. Read the log file above. |
| Log says `No module named 'mcp'` or `'googleapiclient'` | `command` is not the `.venv` Python, or the install did not finish. Point `command` at `.venv\Scripts\python.exe` and rerun `pip install -r requirements.txt` with that Python. |
| `python` is not recognised (Windows) | Reinstall Python with **Add python.exe to PATH**, or use the `py` launcher: `py -3 -m venv .venv`. |
| `CLIENT_SECRET_MISSING` | Save the downloaded JSON exactly as `credentials/client_secret.json` (watch out for a hidden `.json.json` extension on Windows). |
| `CLIENT_SECRET_INVALID` | You created a *Web application* client. Create a new OAuth client of type **Desktop app** and download that one. |
| Browser shows **Error 403: access_denied** | Your account is not a test user. Add it under **OAuth consent screen → Audience → Test users**, then run `--auth` again. |
| Browser shows **Access blocked: ... is not approved by Advanced Protection** (`Error 400: policy_enforced`) | The Google account is enrolled in Google's **Advanced Protection Program**, which blocks unverified apps from Gmail and Docs/Drive data. Test-user status does not get around it. Sign in with a different Google account that is not enrolled, and add it as a test user. The other ways out (getting the app verified by Google, or leaving Advanced Protection) are not worth it for a personal proof of concept. |
| Browser shows **This app is blocked** / `redirect_uri_mismatch` | The client is not a Desktop app client. Create a Desktop app client. |
| `--auth` says not every permission was granted | Run `--auth` again and tick **both** boxes on the consent page. |
| `--auth` times out | It waits 5 minutes. Run it again and finish the browser sign-in sooner. |
| `--auth` does not stop with `Ctrl+C` (Windows) | While it waits for the browser, Windows may not deliver `Ctrl+C`. Close the terminal window, or wait for the 5-minute timeout. No token is saved. |
| `AUTH_REQUIRED` after it worked before | The sign-in expired (7-day limit in Testing mode), was revoked, or your password changed. Delete `credentials/token.json` and run `--auth`. |
| `API_DISABLED` | Enable the named API under **APIs & Services → Library** in the **same** project as your OAuth client. Wait a minute, then retry. |
| `NOT_FOUND` for a document | Check the ID (between `/d/` and `/edit`) and that the document is shared with the signed-in account. |
| `PERMISSION_DENIED` for a document | You can view but not edit it. Ask the owner for **Editor** access. |
| `RATE_LIMITED` | Wait a few minutes. Gmail also has daily sending limits. |
| `OUTCOME_UNKNOWN` | Check Gmail Sent or the end of the document before trying again (section 7). |
| Server starts by hand but not from Claude | Claude Desktop does not start in the project folder. That is handled (paths are resolved from `server.py`), so the usual cause is a wrong path in the config or a different Python. Run `--check` with the exact `command` path from your config. |

Running `server.py` with no options in a terminal starts the MCP server and waits for Claude's messages; it looks idle. Press `Ctrl+C` to stop it. Use `--check` to test setup instead.

---

## 10. Running the tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The automated tests use fake Gmail and Docs clients and temporary credential folders. They never contact Google and never read your real `credentials/` files. One test starts the real server over stdio from another folder and checks that both tools are listed.

Sending real email and editing a real document cannot be tested safely by automation. Follow [Docs/manual-test-checklist.md](Docs/manual-test-checklist.md) with a **dedicated test recipient** and a **disposable Google Doc**.

Optional linting: `pip install ruff`, then `ruff check .` and `ruff format --check .`.

---

## 11. Deploy to Railway (remote, optional)

The same server can run on [Railway](https://railway.com) over HTTPS, so you can use it without your PC running it. Full design, runbooks and checklists: [Docs/deployment-plan.md](Docs/deployment-plan.md).

> **Read first:** a hosted server can send email **as you** from a public URL. It only starts with a strong bearer token (`MCP_AUTH_TOKEN`), and every `/mcp` request without that token is refused. Keep the token secret like a password.

### 11.1 Before you deploy

1. **Publish the Google consent screen** (Google Auth Platform → Audience → **Publish app**). In Testing mode the sign-in expires every 7 days, which would break the server weekly. As a personal app it stays unverified; that is fine for one user.
2. **Sign in again locally** after publishing: delete `credentials/token.json`, then run `server.py --auth`.
3. **Make a bearer token:**

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

### 11.2 Create the Railway service

1. Railway → **New Project → Deploy from GitHub repo** → choose this repository.
2. Service **Settings**:
   - **Root Directory:** `google-workspace-mcp`
   - **Config-as-code / Railway config file:** `/google-workspace-mcp/railway.json` (Railway reads this path from the repo root, not from the root directory)
   - Builder should show **Dockerfile**. `railway.json` also sets the health check (`/healthz`), one replica, restart on failure, sleeping off, and a watch pattern so Groww-only commits do not redeploy.
3. **Variables** (mark the first three as sealed/secret):

| Variable | Value |
| --- | --- |
| `MCP_AUTH_TOKEN` | the token from 11.1 step 3 |
| `GOOGLE_CLIENT_SECRET_JSON` | the whole content of `credentials/client_secret.json` |
| `GOOGLE_TOKEN_JSON` | the whole content of `credentials/token.json` |
| `PUBLIC_HOST` | `${{RAILWAY_PUBLIC_DOMAIN}}` |

4. **Settings → Networking → Generate Domain.** Your endpoint is `https://<name>.up.railway.app/mcp`.
5. Deploy. In the logs you should see `Starting google-workspace MCP server on HTTP port ...`.

Check it from PowerShell (`curl.exe`, not the `curl` alias):

```powershell
curl.exe https://<name>.up.railway.app/healthz
```

That should return `{"status":"ok"}`. A `POST` to `/mcp` without the token returns `401`.

### 11.3 Connect Claude to the remote server

**Claude Code:**

```powershell
claude mcp add --transport http google-workspace https://<name>.up.railway.app/mcp --header "Authorization: Bearer <MCP_AUTH_TOKEN>"
```

**Claude Desktop** (needs [Node.js](https://nodejs.org/) for the `mcp-remote` bridge). In `claude_desktop_config.json`, use this entry instead of the local one, so the tools are not listed twice:

```json
{
  "mcpServers": {
    "google-workspace-remote": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<name>.up.railway.app/mcp", "--header", "Authorization:${GWS_MCP_AUTH}"],
      "env": { "GWS_MCP_AUTH": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

Confirmation works the same as locally: Claude previews, you confirm, and you approve each tool call.

### 11.4 Keeping it running

| Situation | What to do |
| --- | --- |
| Tools return `AUTH_REQUIRED` | On your PC: delete `credentials/token.json`, run `--auth`, paste the new `token.json` into `GOOGLE_TOKEN_JSON` on Railway |
| Token leaked or to rotate | New `MCP_AUTH_TOKEN` in Railway, then update every client config |
| Suspected misuse | Remove the Railway domain (or stop the service), revoke the app at myaccount.google.com/connections, rotate both tokens |
| Deploy broke something | Railway → Deployments → redeploy the last good one |

### 11.5 Try the hosted mode locally

```powershell
$env:MCP_AUTH_TOKEN = "<48+ random characters>"; $env:PUBLIC_HOST = "localhost"; $env:PORT = "8765"
```

```powershell
.\.venv\Scripts\python.exe server.py --http
```

Then `curl.exe http://localhost:8765/healthz`. Without `GOOGLE_TOKEN_JSON` it uses `credentials/token.json`, the same as stdio mode.

---

## 12. Deploy to Render (remote, optional)

[Render](https://render.com) runs the same Docker image as Railway; no code differs. Render sets `PORT` and `RENDER_EXTERNAL_HOSTNAME`, and the server uses them automatically.

> Same warning as section 11: the hosted server sends email **as you**, so treat `MCP_AUTH_TOKEN` like a password.

### 12.1 Before you deploy

Do 11.1 first: publish the consent screen, sign in again locally (`--auth`), and generate a bearer token.

### 12.2 Create the web service

1. Open your Render project → **New → Web Service** → connect GitHub and pick the MCP server repo, [`fxdarshan/MCP-Server-Groww-Reviews-DashBoard`](https://github.com/fxdarshan/MCP-Server-Groww-Reviews-DashBoard). The `Dockerfile` is at its top level, so leave **Root Directory** empty. (The Groww project repo, `03-Groww-Reviews-Dashboard`, is not the one to deploy.)
2. Settings:

| Field | Value |
| --- | --- |
| Language / Runtime | **Docker** (detected from the `Dockerfile`) |
| Branch | `main` |
| Region | the one closest to you (for example Singapore) |
| Dockerfile Path | `./Dockerfile` (relative to the root directory) |
| Instance type | **Free** works; see 12.4 for its limit |

3. **Environment variables** (Render keeps their values private). Paste the **whole content** of each file (open it in Notepad, Ctrl+A, Ctrl+C). Don't use Render's **Generate** button: it fills in random values the server can't use.

| Key | Value |
| --- | --- |
| `MCP_AUTH_TOKEN` | the token from 11.1 step 3 |
| `GOOGLE_CLIENT_SECRET_JSON` | the whole content of `credentials/client_secret.json` |
| `GOOGLE_TOKEN_JSON` | the whole content of `credentials/token.json` |

   `PUBLIC_HOST` and `PORT` are not needed on Render.
4. **Advanced → Health Check Path:** `/healthz`. Leave **Auto-Deploy** on.

   **Alternative:** instead of steps 1–4, use **New → Blueprint** with the same repo. Render reads [`render.yaml`](render.yaml) (Docker, `/healthz`, one instance) and asks you for the three secret values.
5. **Create Web Service.** The first build takes a few minutes. In the logs you should see `Starting google-workspace MCP server on HTTP port 10000 (hosts: <name>.onrender.com, commit: <sha>)`.

Check it from PowerShell:

```powershell
curl.exe https://<name>.onrender.com/healthz
```

That should return `{"status":"ok"}`. A `POST` to `/mcp` without the token returns `401`.

### 12.3 Connect Claude

Same as 11.3, with the Render URL `https://<name>.onrender.com/mcp`:

```powershell
claude mcp add --transport http google-workspace https://<name>.onrender.com/mcp --header "Authorization: Bearer <MCP_AUTH_TOKEN>"
```

For Claude Desktop, use the `mcp-remote` entry from 11.3 with this URL.

### 12.5 After upgrading to v2 (new tools and permissions)

v2 asks Google for two more permissions (`gmail.compose`, `drive.file`). The old token doesn't have them, so every tool answers `AUTH_REQUIRED` until you sign in again:

1. Enable the **Google Drive API** in your Google Cloud project.
2. On your PC: delete `credentials/token.json`, run `python server.py --auth`, and allow everything it asks for. `python server.py --check` lists the four scopes.
3. On Render → **Environment**, replace `GOOGLE_TOKEN_JSON` with the new `token.json` content and save (this redeploys).
4. Push the code to the standalone repo (Render auto-deploys `main`), then check `/healthz` and that the logs show the new commit.

### 12.4 Free plan notes

- A free service **sleeps after about 15 minutes without requests**. The next request wakes it in about a minute, so the first tool call after a pause can time out. Retry it, or open `/healthz` in a browser first. A paid instance never sleeps.
  - **Careful with retries:** if a `send_email` call timed out, first check Gmail **Sent**, so the email is not sent twice.
- Free instances have limited monthly hours. One service used now and then stays well inside them.
- Maintenance is the same as 11.4: update `GOOGLE_TOKEN_JSON` under **Environment** when tools return `AUTH_REQUIRED`, and rotate `MCP_AUTH_TOKEN` if it leaks. Render redeploys after you save the variables.

---

## 13. Tools for the Groww pulse (v2)

The Groww Weekly Review Pulse (`pulse publish` in the parent project) publishes through this server. It maps its operations to these tools in its `config/mcp.toml`:

| Pulse operation | Tool | Notes |
| --- | --- | --- |
| `docs.search` | `find_google_docs(title)` | Exact title; only docs this server created. Prevents a duplicate doc after a lost reply. |
| `docs.create` | `create_google_doc(title, content, folder_id?)` | Markdown headings, bullets, bold, italic and `https` links become Docs formatting. |
| `docs.update` | `replace_google_doc_content(document_id, content)` | Replaces the whole body in one atomic update. |
| `gmail.create_draft` | `create_gmail_draft(to, subject, body, html_body?)` | Plain text plus optional HTML. **Never sends.** |

The pulse never maps `send_email` (it refuses any tool with "send" in its name). It calls the hosted server with `Authorization: Bearer <MCP_AUTH_TOKEN>`, reading the token from its own `.env`.


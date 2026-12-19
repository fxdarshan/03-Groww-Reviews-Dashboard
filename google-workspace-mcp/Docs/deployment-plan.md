# Deployment Plan — Google Workspace MCP Server on Render (or Railway)

> Related: [architecture.md](architecture.md) (current local design) · [problem-statement.md](problem-statement.md) (v1 brief) · [README](../README.md)

**Status:** Deployed on **Render** (free web service) on 2026-12-19 at `https://mcp-server-groww-reviews-dashboard.onrender.com`, from the standalone repo `fxdarshan/MCP-Server-Groww-Reviews-DashBoard`. Smoke test items 1–4 and 6 pass; Claude Code is connected as `google-workspace-remote`. The Railway trial expired, so Railway (§4) is kept as an alternative; the same image runs on both. · **Last updated:** 2026-12-19

---

## 0. Read this first

**Scope change.** The v1 brief (§13) lists *hosted deployment* as out of scope, and the v1 server only runs locally over `stdio`. Deploying to Railway is a **v2** change. This plan describes it. When it is built, [architecture.md](architecture.md) gets a new section for the HTTP mode, and the README gets a "Remote (Railway)" section.

**Why it matters.** A deployed server can **send email as you** from a public URL. Locally, only Claude Desktop on your PC can reach it. On Railway, anyone who finds the URL could try to call it. So this plan treats three things as hard requirements, not extras:

1. **Every request to `/mcp` must be authenticated** (§5). No anonymous access, ever.
2. **Google secrets live only in Railway variables**, never in git or in the image (§6).
3. **The confirmation rules still apply.** Claude previews and you approve each tool call. Remote hosting must not add any autonomous or scheduled sending.

---

## 1. Goals and non-goals

### Goals

1. Run the same tools on Render (or Railway) over **Streamable HTTP** at `https://<service>.onrender.com/mcp`. v2 adds four tools for the Groww pulse (`create_gmail_draft`, `create_google_doc`, `replace_google_doc_content`, `find_google_docs`; README §13).
2. Keep the **local stdio mode working unchanged**: one codebase, two run modes.
3. Protect the endpoint with a **bearer token** that only you hold.
4. Load Google credentials from **Railway variables**. The server never opens a browser.
5. Expose a **health check**, redacted logs, and a one-click rollback.

### Non-goals (this plan)

- Multiple users or multiple Google accounts. It stays one account: yours.
- A full OAuth authorization server for the MCP endpoint (§5.3 keeps it as a later phase).
- Any scheduled or autonomous sending. (The pulse's weekly run only creates a doc and a draft.)
- Horizontal scaling. The service runs as **one replica** (§7.4).

---

## 2. Target architecture

```mermaid
flowchart LR
    subgraph Clients["MCP clients (yours)"]
        CD[Claude Desktop<br/>via mcp-remote bridge]
        CC[Claude Code<br/>remote HTTP + header]
    end

    subgraph Railway["Railway project: google-workspace-mcp"]
        direction TB
        EDGE[Railway edge<br/>HTTPS, *.up.railway.app]
        APP["server.py --http<br/>MCPServer + uvicorn<br/>0.0.0.0:$PORT"]
        VARS[(Variables<br/>MCP_AUTH_TOKEN<br/>GOOGLE_CLIENT_SECRET_JSON<br/>GOOGLE_TOKEN_JSON)]
        LOGS[(Deploy logs<br/>redacted, stderr)]
    end

    subgraph Google["Google APIs"]
        OA[OAuth token endpoint]
        GM[Gmail API]
        GD[Docs API]
    end

    CD -- "HTTPS + Authorization: Bearer" --> EDGE
    CC -- "HTTPS + Authorization: Bearer" --> EDGE
    EDGE --> APP
    VARS -. env .-> APP
    APP -. stderr .-> LOGS
    APP -- refresh access token --> OA
    APP --> GM & GD
```

| Concern | Local today | On Railway |
| --- | --- | --- |
| Transport | `stdio`, started by Claude Desktop | Streamable HTTP at `/mcp`, always on |
| Who can call it | Only processes on your PC | Anyone with the URL **and** the bearer token |
| Google client secret | `credentials/client_secret.json` | `GOOGLE_CLIENT_SECRET_JSON` variable |
| Google token | `credentials/token.json` (refreshed in place) | `GOOGLE_TOKEN_JSON` variable (refreshed in memory) |
| Sign-in (`--auth`) | Browser on your PC | **Still on your PC.** The resulting token is copied into the Railway variable. |
| Logs | Claude Desktop MCP log file | Railway deploy logs |

---

## 3. Code changes

These changes keep stdio as the default, so nothing changes for the local setup.

### 3.1 New run mode: `--http`

In `server.py`, add a third mode next to `--auth` and `--check`:

```python
mode.add_argument("--http", action="store_true", help="serve MCP over Streamable HTTP (Railway)")
...
if args.http:
    mcp.run(
        "streamable-http",
        host="0.0.0.0",  # Railway routes to the container's port
        port=int(os.environ.get("PORT", "8000")),
        streamable_http_path="/mcp",
        stateless_http=True,  # no server-side session state to lose on restart
        json_response=True,  # plain JSON replies; simpler through proxies
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[os.environ["PUBLIC_HOST"]],  # e.g. gws-mcp.up.railway.app
            allowed_origins=[],  # no browser origins expected
        ),
    )
```

- `PORT` is injected by Railway. `PUBLIC_HOST` is set from `RAILWAY_PUBLIC_DOMAIN` (§4.3), so the SDK's DNS-rebinding check accepts only your Railway hostname.
- `stateless_http=True` means each request stands alone. A redeploy or restart drops no client sessions, and there is no state to share if a second replica ever appears.
- Check these keyword names against the installed SDK when implementing. They match `mcp` 2.3.0 (`MCPServer.run_streamable_http_async`).

### 3.2 Bearer-token auth on `/mcp`

The SDK has a built-in hook for this: `MCPServer(token_verifier=..., auth=AuthSettings(...))`. Implement a tiny verifier:

```python
class StaticTokenVerifier:  # satisfies mcp.server.auth.provider.TokenVerifier
    def __init__(self, expected: str):
        self._expected = expected

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self._expected.encode()):
            return AccessToken(token=token, client_id="owner", scopes=["mcp"])
        return None
```

- Used only in `--http` mode. Requests without the right `Authorization: Bearer <MCP_AUTH_TOKEN>` get **401** before any tool runs.
- **Fail closed:** if `MCP_AUTH_TOKEN` is unset or shorter than 32 characters, `--http` refuses to start.
- `hmac.compare_digest` gives a constant-time comparison.
- Check the exact `AuthSettings` fields (`issuer_url`, `resource_server_url`, `required_scopes`) against the installed SDK. The SDK uses them for the 401 `WWW-Authenticate` metadata.

### 3.3 Google credentials from environment variables

Add two new variables in `google_auth.py`. They take priority over the file paths:

| Variable | Content |
| --- | --- |
| `GOOGLE_CLIENT_SECRET_JSON` | Full text of `client_secret.json` |
| `GOOGLE_TOKEN_JSON` | Full text of `token.json` produced by `--auth` on your PC |

Behaviour:

- `get_credentials()` loads `Credentials.from_authorized_user_info(json.loads(GOOGLE_TOKEN_JSON))` when the variable is set, and runs the same scope and validity checks as today.
- **Refresh in memory.** Refreshed access tokens are kept in the process. Google refresh tokens normally stay the same across refreshes, so the variable stays valid. Nothing is written to disk (Railway's container disk is ephemeral anyway).
- If refresh fails with `invalid_grant` → `AUTH_REQUIRED`, with a message saying to re-run `--auth` locally and update `GOOGLE_TOKEN_JSON` in Railway (runbook §9.2).
- `--auth` keeps working only locally. In `--http` mode it is never reachable.

### 3.4 Health check

Add `@mcp.custom_route("/healthz", methods=["GET"])` returning `200 {"status":"ok"}`.

- It does **not** need the bearer token. It reveals nothing, and it never touches Google.
- A deeper check ("can the token refresh?") stays in `--check`, which you run locally. Running it on every health ping would hit Google's token endpoint every few seconds.

### 3.5 Logging

- Keep logging to **stderr**. Railway collects both stdout and stderr. In HTTP mode stdout is no longer protocol-only, but keeping one rule is simpler.
- The redaction rules from architecture §11 still apply. Also make sure uvicorn's access log never prints the `Authorization` header (it does not by default). Turn uvicorn's access log off, or down to WARNING, to keep logs small.

### 3.6 Tests to add

- Requests to `/mcp` without the header, or with a wrong token → 401; the tool function is never called.
- Correct token → `tools/list` returns the two tools (in-process ASGI client, e.g. `httpx` + the Starlette app).
- `--http` refuses to start without `MCP_AUTH_TOKEN`, or with a short one.
- Host header not in `allowed_hosts` → rejected.
- `GOOGLE_TOKEN_JSON` path: valid, missing scope, damaged JSON, refresh failure (same cases as the file path).
- `/healthz` → 200 without auth.

### 3.7 Packaging

Add to `google-workspace-mcp/`:

**`Dockerfile`** (recommended over buildpacks, for a pinned Python and a reproducible build):

```dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
RUN useradd --create-home appuser
USER appuser
CMD ["python", "server.py", "--http"]
```

- Only `*.py` and `requirements.txt` go into the image. Add a **`.dockerignore`** for `credentials/`, `.venv/`, `tests/`, `Docs/`, `*.json`, `.git`, so no secret file can ever land in an image layer even if one exists locally.
- Runs as a non-root user.

**`railway.json`** (config as code, so the settings are reviewable in git):

```json
{
  "$schema": "https://railway.com/railway.schema.json",
  "build": { "builder": "DOCKERFILE", "dockerfilePath": "Dockerfile" },
  "deploy": {
    "healthcheckPath": "/healthz",
    "healthcheckTimeout": 60,
    "restartPolicyType": "ON_FAILURE",
    "restartPolicyMaxRetries": 5,
    "numReplicas": 1
  }
}
```

Check the key names against Railway's current config-as-code docs when implementing. Railway changes these over time.

---

## 4. Railway setup

### 4.1 Prerequisites

- A Railway account (the Hobby plan is enough for one small service).
- This repo on GitHub (already: `fxdarshan/03-Groww-Reviews-Dashboard`).
- Locally: a **working `token.json`** from `server.py --auth` (done).
- Google OAuth consent screen moved to **In production** (§6.2). Otherwise the deployed server stops working every 7 days.

### 4.2 Create the service

1. Railway dashboard → **New Project → Deploy from GitHub repo** → pick `03-Groww-Reviews-Dashboard`.
2. Service **Settings → Source → Root Directory**: `google-workspace-mcp`. Also set the **Railway config file** path to `/google-workspace-mcp/railway.json`: Railway reads it from the repo root, not from the root directory. The repo also holds the Groww pipeline, and this setting makes Railway build only this folder.
3. **Watch Paths** (optional): `google-workspace-mcp/**`, so Groww commits do not redeploy the MCP server.
4. **Branch**: `main` at first. A `deploy` branch would make deploys deliberate (§15, decision 4).
5. Railway detects `Dockerfile` and `railway.json`. Confirm the builder shows **Dockerfile**.

### 4.3 Variables

Set these in the service's **Variables** tab. Mark the three secrets as **sealed** where Railway offers it, so they cannot be read back in the UI.

| Variable | Value | Secret? |
| --- | --- | --- |
| `MCP_AUTH_TOKEN` | 48+ random characters. Generate locally: `python -c "import secrets; print(secrets.token_urlsafe(48))"` | **Yes** |
| `GOOGLE_CLIENT_SECRET_JSON` | Contents of `credentials/client_secret.json` (paste the whole JSON) | **Yes** |
| `GOOGLE_TOKEN_JSON` | Contents of `credentials/token.json` | **Yes** |
| `PUBLIC_HOST` | `${{RAILWAY_PUBLIC_DOMAIN}}` (reference variable) | No |
| `GWS_MCP_LOG_LEVEL` | `INFO` | No |

`PORT` is provided by Railway. Do not set it yourself.

### 4.4 Networking

1. **Settings → Networking → Generate Domain** gives `https://<name>.up.railway.app`. TLS is handled by Railway.
2. The MCP endpoint is `https://<name>.up.railway.app/mcp`.
3. A custom domain is optional. If you add one, add it to `allowed_hosts` too.

### 4.5 Keep it awake?

Railway's serverless / app-sleeping option stops idle services. With it on, the first call after a quiet period waits for a cold start, which can exceed a client's timeout. **Recommendation:** leave sleeping **off**. The service is tiny, and an always-on idle Python process costs little. Revisit if cost matters (§15, decision 3).

---

## 4R. Render setup (current host)

Render runs the same `Dockerfile` with no code changes. Differences from Railway, and how the code handles them:

| Topic | Render | Handled by |
| --- | --- | --- |
| Port | Render sets `PORT` (10000) | `http_server.load_config` reads `PORT` |
| Public hostname | Render sets `RENDER_EXTERNAL_HOSTNAME` (e.g. `<name>.onrender.com`) | Used for `allowed_hosts` when `PUBLIC_HOST` is unset, so no extra variable is needed |
| Deployed commit | Render sets `RENDER_GIT_COMMIT` | Logged at start-up (`commit: 057771e`), so you can tell which version is live |
| Config as code | `render.yaml` Blueprint at the repo root | `render.yaml` in this folder (the standalone repo's root) |
| TLS | Terminated at Render's edge | uvicorn `proxy_headers=True` |

### 4R.1 Repository

Deploy from the **standalone repo** `fxdarshan/MCP-Server-Groww-Reviews-DashBoard`. This folder is mirrored there with `git subtree split`, so the `Dockerfile` and `render.yaml` are at its root, and Groww commits never trigger a deploy. Do not deploy the Groww repo `03-Groww-Reviews-Dashboard`.

### 4R.2 Create the service

Either way works; the live service was created by hand.

- **By hand:** Render project → **New → Web Service** → the standalone repo. Language **Docker**, branch `main`, Root Directory empty, Dockerfile path `./Dockerfile`, instance **Free**. Under **Advanced**, set **Health Check Path** to `/healthz`.
- **From the Blueprint:** **New → Blueprint** → the standalone repo. Render reads `render.yaml` and asks for the three secrets (they are `sync: false`). Check `region` and `plan` in the file first. A Blueprint creates a *new* service; it does not adopt the hand-made one.

### 4R.3 Environment variables

Service → **Environment** → **+ Add Environment Variable**. Paste the **whole content** of each file (open it in Notepad, Ctrl+A, Ctrl+C). Do not use Render's **Generate** button: it fills in random values the server cannot use.

| Key | Value |
| --- | --- |
| `MCP_AUTH_TOKEN` | content of `credentials/mcp_auth_token.txt` (48 random bytes, URL-safe) |
| `GOOGLE_CLIENT_SECRET_JSON` | content of `credentials/client_secret.json` (starts with `{"installed":`) |
| `GOOGLE_TOKEN_JSON` | content of `credentials/token.json` (starts with `{"token":`) |

`PORT`, `PUBLIC_HOST` and `GWS_MCP_LOG_LEVEL` are not needed (`PUBLIC_HOST` only for a custom domain). Saving the variables redeploys.

### 4R.4 Free plan: sleeping

A free web service sleeps after about 15 minutes without traffic and takes about a minute to wake. The first tool call after a quiet period can time out in the client.

- Retry the call, or open `/healthz` first to wake the service.
- If `send_email` timed out, check Gmail **Sent** before retrying (§7.3).
- A paid instance (Starter or above) never sleeps; switch if timeouts become a nuisance (§15, decision 3).

### 4R.5 Verify

1. `curl.exe https://<name>.onrender.com/healthz` returns `{"status":"ok"}`.
2. The deploy log shows `Starting google-workspace MCP server on HTTP port 10000 (hosts: <name>.onrender.com, commit: <sha>)`.
3. Run §10, items 1–4 and 6. To prove the Google variables without sending anything, call `append_to_google_doc` with a well-formed but non-existent document ID: `[NOT_FOUND]` means the sign-in works; `[AUTH_REQUIRED]` means `GOOGLE_TOKEN_JSON` is wrong.

---

## 5. Protecting the endpoint

### 5.1 Phase 1: static bearer token (this plan)

- One long random token (`MCP_AUTH_TOKEN`), held by you and your MCP client configs only.
- Rotation: generate a new token, update the Railway variable (that redeploys), update your client configs. The old token stops working right after the redeploy.
- If the token leaks, rotate it **and** treat the Google token as exposed: revoke the app in your Google Account, run `--auth` again, and update `GOOGLE_TOKEN_JSON`.

### 5.2 Connecting clients with a bearer token

| Client | How |
| --- | --- |
| **Claude Code** | `claude mcp add --transport http google-workspace https://<name>.up.railway.app/mcp --header "Authorization: Bearer <MCP_AUTH_TOKEN>"` |
| **Claude Desktop** | Its custom-connector UI expects OAuth or no auth, not a static header. Use the `mcp-remote` bridge in `claude_desktop_config.json` instead (needs Node.js): |

```json
{
  "mcpServers": {
    "google-workspace-remote": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote",
        "https://<name>.up.railway.app/mcp",
        "--header", "Authorization:${GWS_MCP_AUTH}"
      ],
      "env": { "GWS_MCP_AUTH": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

- Writing the header as `Authorization:${GWS_MCP_AUTH}`, with no space, and putting the value in `env`, avoids an argument-quoting problem on Windows that `mcp-remote` documents. Check its README for the current syntax when implementing.
- Keep the local stdio entry or the remote one, not both, so Claude does not see two copies of each tool.

### 5.3 Phase 2 (later, optional): OAuth for the MCP endpoint

Claude's **custom connectors** (Settings → Connectors) work best with an MCP server that does OAuth. That would mean either:

- running an authorization server inside this service (the SDK has `auth_server_provider` hooks), using Google sign-in with an allowlist of **your** email address only, or
- putting a managed identity provider in front of it.

That is a project of its own, with its own threat model. Do it only if you need the server inside claude.ai or the mobile apps. Until then, Phase 1 plus the `mcp-remote` bridge covers Claude Desktop and Claude Code.

---

## 6. Google OAuth on a server

### 6.1 Why sign-in stays local

`--auth` needs a browser and a localhost redirect, and a container has neither. The flow is: **sign in on your PC → copy `token.json` into `GOOGLE_TOKEN_JSON`**. The token is tied to the OAuth client in `GOOGLE_CLIENT_SECRET_JSON`, so both must come from the same Google Cloud client.

### 6.2 Move the consent screen out of Testing

In **Testing** mode Google expires refresh tokens after **7 days**. On a server that means an outage every week. Before going live:

1. Google Cloud Console → **Google Auth Platform → Audience → Publish app** (status becomes **In production**).
2. Because `gmail.send`, `gmail.compose`, `documents` and `drive.file` are *sensitive* scopes and the app is unverified, Google keeps showing the "unverified app" warning at sign-in, and caps the app at 100 users. For a personal server that is fine: you are the only user. Formal verification is not needed for this use.
3. Run `--auth` again **after** publishing, so the new refresh token is not tied to the 7-day testing rule. Update `GOOGLE_TOKEN_JSON` with it.

### 6.3 Account constraints

- The account must stay **out of Google's Advanced Protection Program**. Re-enrolling cuts off this unverified app (README → Troubleshooting).
- Revoking the app in your Google Account, or changing the account password, can invalidate the refresh token. The fix is runbook §9.2.

---

## 7. Operational design

### 7.1 Health and restarts

- Render and Railway both call `/healthz` during each deploy and only switch traffic once it returns 200. A broken build never replaces a working one.
- Restart policy `ON_FAILURE`, up to 5 retries.

### 7.2 Logs and monitoring

- **Logs** (Render: service → **Logs**; Railway: deploy logs) show one redacted line per tool call (tool, outcome code, duration, message or document ID, masked recipient) plus auth failures (401s, without the token).
- Set up a notification for **deploy failed** and **service crashed** (Render: account **Notifications** settings; Railway: project notifications).
- Watch for: repeated 401s (someone probing the URL: rotate the token if it continues), `AUTH_REQUIRED` (the Google token needs renewing), `RATE_LIMITED`.

### 7.3 Ambiguous outcomes

Nothing changes from v1. There are no retries on send or append, and `OUTCOME_UNKNOWN` tells you to check Gmail Sent or the document. A Railway restart in the middle of a tool call is one more way to get an unknown outcome, and it is handled the same way.

### 7.4 One replica only

Keep `numReplicas: 1`. Several replicas would each refresh the Google access token on their own (harmless, but wasteful), and none of the v1 code assumes concurrency across processes.

### 7.5 Cost

**Render:** the free instance costs nothing but sleeps when idle (§4R.4) and has a monthly cap on running hours that one lightly used service stays within. A Starter instance stays awake for a small fixed monthly fee.

**Railway:** one small always-on service fits within the Hobby plan's included usage. Check the usage page after the first week.

---

## 8. Rollout phases

| Phase | Work | Exit criteria | Status |
| --- | --- | --- | --- |
| **D0. Prep** | Publish consent screen (§6.2); re-run `--auth`; generate `MCP_AUTH_TOKEN` | New `token.json` works locally with `--check` | Done 2026-12-19 |
| **D1. Code** | §3.1–3.6 on a branch; all old and new tests pass; stdio mode unchanged | `pytest` green; `server.py` (stdio) still works in Claude Desktop | Done |
| **D2. Container** | `Dockerfile`, `.dockerignore`, `railway.json`; build and run the image locally with the env vars | `docker run` locally: `/healthz` 200; `/mcp` 401 without a token; `tools/list` OK with one | Image built by Render (no local Docker) |
| **D3. Host** | Create the service (Render §4R, or Railway §4); set variables; generate a domain | Deploy succeeds; health check passes | Replaced by Render, done 2026-12-19 (§4R) |
| **D4. Smoke test** | §10 checklist against the service URL | All checks pass with a test recipient and a throwaway Doc | Items 1–4, 6 pass; 5, 7–10 to do |
| **D5. Switch clients** | Point Claude Desktop (via `mcp-remote`) and/or Claude Code at the remote URL; remove the local entry if no longer wanted | Both tools work from Claude with confirmation prompts | Claude Code done; Claude Desktop to do |
| **D6. Docs** | Update architecture.md (HTTP mode, auth, env credentials), README (remote setup), this file's status | Docs match what is deployed | Done |
| **D7. Pulse tools (v2)** | Add `create_gmail_draft`, `create_google_doc`, `replace_google_doc_content`, `find_google_docs` and the `gmail.compose` + `drive.file` scopes; enable the Drive API; re-run `--auth`; update `GOOGLE_TOKEN_JSON` on Render; push to the standalone repo | `--check` lists four scopes; `pulse publish --dry-run`, then one real publish, create a doc and a draft through the Render URL | Deployed and re-authorised 2026-12-19: the live server lists all the tools and `find_google_docs` reaches Drive. First real doc and draft to do |

---

## 9. Runbooks

### 9.1 Deploy a change

1. Push to `main` of the standalone repo (`git subtree split` from the Groww repo, see README). Render (or Railway) builds, runs the health check, then switches traffic.
2. Check the logs for `Starting google-workspace MCP server ... commit: <sha>` with the commit you pushed, and no errors.
3. Run the quick smoke test (§10, items 1–3).

### 9.2 Google token expired or revoked (`AUTH_REQUIRED`)

1. On your PC: delete `credentials/token.json`, then run `server.py --auth`.
2. Copy the new `token.json` content into `GOOGLE_TOKEN_JSON` (Render: **Environment**; Railway: **Variables**). Saving redeploys.
3. Run §10 item 3.

### 9.3 Rotate the MCP bearer token

1. Generate a new token and update `MCP_AUTH_TOKEN` on the host.
2. Update the token in every client config (Claude Code command, `mcp-remote` `env`).
3. Check that the old token now gets 401.

### 9.4 Roll back

Render → service → **Events** → pick the last good deploy → **Rollback**. Railway → service → **Deployments** → last good deployment → **Redeploy**. Variables are not versioned with deployments, so if a variable change caused the problem, set it back by hand.

### 9.5 Emergency stop

If you suspect misuse: on Render, **Suspend** the service (Settings, bottom of the page); on Railway, remove the public domain or scale to 0. Then revoke the app at `myaccount.google.com/connections` and rotate both tokens before turning it back on.

---

## 10. Smoke-test checklist (production)

Use a dedicated test recipient and a throwaway Google Doc only.

| # | Check | Expected |
| --- | --- | --- |
| 1 | `GET /healthz` | 200 `{"status":"ok"}` |
| 2 | `POST /mcp` without `Authorization` | 401; nothing in the logs except the rejection |
| 3 | Claude Code / Desktop: list tools | `send_email`, `append_to_google_doc` |
| 4 | Request with a `Host` header that is not the service's domain | Rejected (421) |
| 5 | Send a test email (preview → confirm → approve) | Arrives; message ID returned; in Gmail Sent |
| 6 | Invalid address | `[INVALID_INPUT]`; nothing sent |
| 7 | Append to the throwaway Doc | New last paragraph; earlier text unchanged |
| 8 | View-only Doc | `[PERMISSION_DENIED]` |
| 9 | Read the service logs | No bodies, document text, full addresses, tokens or secrets |
| 10 | Redeploy, then repeat item 3 | Works without reconfiguring clients (stateless) |

---

## 11. Security checklist

- [ ] `/mcp` rejects requests without the bearer token (tested, §3.6 and §10).
- [ ] `--http` refuses to start without a strong `MCP_AUTH_TOKEN`.
- [ ] DNS-rebinding protection is on, with `allowed_hosts` set to the service's domain only.
- [ ] Google secrets exist **only** as host environment variables (Render Environment / Railway sealed variables); `.dockerignore` excludes `credentials/` and `*.json`.
- [ ] No secrets in git: `git log --all -- '*client_secret*' '*token*.json'` is empty.
- [ ] Container runs as non-root.
- [ ] Only the two v1 tools are exposed; no read, delete or scheduled tools.
- [ ] Logs redacted (architecture §11 rules, plus no `Authorization` header).
- [ ] Consent screen **In production**; account **not** in Advanced Protection.
- [ ] You know the emergency stop (§9.5).

---

## 12. Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Bearer token leaks (config file, screenshot, shell history) | Someone can send email as you | Long random token; never in git; rotate (§9.3); watch for 401 bursts; emergency stop (§9.5) |
| Prompt injection while Claude uses other sources | Claude is tricked into emailing data out | Same as v1: preview plus explicit confirmation plus client tool approval; never "Always allow" `send_email` |
| Google refresh token expires (Testing mode) or is revoked | Tools return `AUTH_REQUIRED` | Publish the consent screen (§6.2); runbook §9.2 |
| Restart during a send | Unknown whether the email went | `OUTCOME_UNKNOWN`, no retries (v1 behaviour) |
| Host config keys (`render.yaml`, `railway.json`) or SDK parameters change | Deploy fails | Health check blocks bad deploys; check docs at implementation time; pin deps |
| Cold start (Render free plan, or Railway sleeping) | Client timeout on first call | Retry, wake with `/healthz` first, or move to an always-on instance (§4R.4, §4.5) |

---

## 13. Effort estimate

| Phase | Rough effort |
| --- | --- |
| D0 Prep | 30 min |
| D1 Code + tests | 0.5–1 day |
| D2 Container | 1–2 h |
| D3–D4 Railway + smoke test | 1–2 h |
| D5–D6 Clients + docs | 1–2 h |

---

## 14. Files this plan adds or changes

| File | Change |
| --- | --- |
| `server.py` | `--http` mode, token verifier, `/healthz`, transport security |
| `google_auth.py` | `GOOGLE_CLIENT_SECRET_JSON` / `GOOGLE_TOKEN_JSON` support, in-memory refresh |
| `http_server.py` (new) | Config loading, token verifier, `/healthz`, app and uvicorn start-up (kept out of `server.py` for clarity) |
| `tests/test_http.py` (new) | Auth, host check, health, config tests (env-credential tests are in `tests/test_google_auth.py`) |
| `Dockerfile`, `.dockerignore`, `railway.json` (new) | Build and deploy config |
| `render.yaml` (new) | Render Blueprint: Docker runtime, `/healthz`, one instance, secrets as `sync: false` |
| `http_server.py` (Render) | `RENDER_EXTERNAL_HOSTNAME` fallback for `allowed_hosts`; deployed commit in the start-up log |
| `requirements.txt` | No new deps: `uvicorn` and `starlette` come with `mcp`, and Starlette's test client works with the installed HTTP client |
| `README.md`, `Docs/architecture.md` | Remote setup and HTTP-mode design |

---

## 15. Open decisions

| # | Decision | Proposed default |
| --- | --- | --- |
| 1 | Endpoint auth: static bearer (Phase 1) or OAuth now (Phase 2) | Bearer now; OAuth only if needed for claude.ai or mobile |
| 2 | Builder: Dockerfile or Railway's default buildpack | Dockerfile (pinned Python, non-root, explicit file list) |
| 3 | App sleeping on or off | Render free plan sleeps (accepted for now); move to Starter if cold starts get in the way |
| 4 | Deploy from `main` or a dedicated `deploy` branch | **Decided:** `main` of the standalone repo; Groww work never reaches it |
| 5 | Keep the local stdio entry in Claude Desktop after going remote | Keep it as a fallback, but disabled, so tools are not listed twice |
| 6 | Custom domain | Not needed; the `onrender.com` domain is fine |
| 7 | Host | **Decided:** Render (the Railway trial expired); Railway config kept as a fallback |

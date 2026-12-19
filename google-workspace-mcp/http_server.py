"""Hosted mode: the same tools over Streamable HTTP, protected by a bearer token.

Started by ``python server.py --http`` (the Docker image's command on Railway or Render).

Environment:
    MCP_AUTH_TOKEN              required; at least 32 characters. Clients send
                                ``Authorization: Bearer <token>`` on every /mcp request.
    PUBLIC_HOST                 public hostname(s), comma-separated. Falls back to
                                RAILWAY_PUBLIC_DOMAIN, then RENDER_EXTERNAL_HOSTNAME (both
                                set by the platform). Requests to
                                /mcp with any other Host header are rejected.
    PORT                        listening port (Railway and Render set it); default 8000.
    GOOGLE_CLIENT_SECRET_JSON   client_secret.json content (see google_auth.py).
    GOOGLE_TOKEN_JSON           token.json content from ``--auth`` on your PC.

Routes:
    POST /mcp      MCP endpoint (bearer token + Host check; stateless, JSON responses)
    GET  /healthz  liveness check for the host platform; no auth, never calls Google
"""

from __future__ import annotations

import hmac
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

import uvicorn
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

import google_auth
from server import create_server

log = logging.getLogger("gws_mcp.http")

ENV_AUTH_TOKEN = "MCP_AUTH_TOKEN"
ENV_PUBLIC_HOST = "PUBLIC_HOST"
ENV_RAILWAY_DOMAIN = "RAILWAY_PUBLIC_DOMAIN"
ENV_RENDER_HOSTNAME = "RENDER_EXTERNAL_HOSTNAME"
MIN_TOKEN_LENGTH = 32
MCP_PATH = "/mcp"
HEALTH_PATH = "/healthz"


# Set by the host platform at build/run time; logged so you can tell which commit is live.
COMMIT_VARIABLES = ("RENDER_GIT_COMMIT", "RAILWAY_GIT_COMMIT_SHA")


def deployed_commit(environ: Mapping[str, str] | None = None) -> str:
    """Short commit hash of the running deploy, or "unknown" when run locally."""
    env = os.environ if environ is None else environ
    for name in COMMIT_VARIABLES:
        value = env.get(name, "").strip()
        if value:
            return value[:7]
    return "unknown"


class ConfigError(Exception):
    """The hosted mode is not configured safely; the server must not start."""


@dataclass(frozen=True)
class HttpConfig:
    auth_token: str
    allowed_hosts: tuple[str, ...]
    port: int


def load_config(environ: Mapping[str, str] | None = None) -> HttpConfig:
    """Read and check the hosted-mode settings. Fails closed with ConfigError."""
    env = os.environ if environ is None else environ

    token = env.get(ENV_AUTH_TOKEN, "").strip()
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(
            f"{ENV_AUTH_TOKEN} must be set to a random value of at least {MIN_TOKEN_LENGTH} "
            "characters. Generate one with Python's secrets.token_urlsafe(48) "
            "(see Docs/deployment-plan.md §4.3)."
        )

    raw_hosts = next(
        (
            env.get(name, "").strip()
            for name in (ENV_PUBLIC_HOST, ENV_RAILWAY_DOMAIN, ENV_RENDER_HOSTNAME)
            if env.get(name, "").strip()
        ),
        "",
    )
    hosts = tuple(h.strip().lower() for h in raw_hosts.split(",") if h.strip())
    if not hosts:
        raise ConfigError(
            f"{ENV_PUBLIC_HOST} must name the public hostname, e.g. "
            "my-service.onrender.com (Render and Railway normally provide it)."
        )
    if any("/" in h or " " in h for h in hosts):
        raise ConfigError(f"{ENV_PUBLIC_HOST} must be bare hostnames, without https:// or paths.")

    try:
        port = int(env.get("PORT", "8000"))
    except ValueError:
        raise ConfigError("PORT must be a number.") from None

    return HttpConfig(auth_token=token, allowed_hosts=hosts, port=port)


class StaticTokenVerifier:
    """Accepts exactly one bearer token (constant-time comparison)."""

    def __init__(self, expected: str) -> None:
        self._expected = expected.encode("utf-8")

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode("utf-8"), self._expected):
            return AccessToken(token=token, client_id="owner", scopes=[])
        log.warning("Rejected a request with an invalid bearer token")
        return None


async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def build_app(config: HttpConfig) -> Starlette:
    """The ASGI app: /mcp behind bearer auth and a Host check, plus /healthz."""
    primary = config.allowed_hosts[0]
    server = create_server(
        token_verifier=StaticTokenVerifier(config.auth_token),
        auth=AuthSettings(
            issuer_url=f"https://{primary}",
            # No protected-resource metadata: this server has no OAuth authorization
            # server, so clients should not be sent looking for one.
            resource_server_url=None,
        ),
    )
    server.custom_route(HEALTH_PATH, methods=["GET"], include_in_schema=False)(healthz)

    allowed_hosts: list[str] = []
    for host in config.allowed_hosts:
        allowed_hosts += [host, f"{host}:*"]

    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,  # nothing to lose on restart or redeploy
        json_response=True,  # plain JSON replies; simpler through proxies
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[],  # no browser clients
        ),
        host="0.0.0.0",
    )


def main(environ: Mapping[str, str] | None = None) -> int:
    try:
        config = load_config(environ)
    except ConfigError as exc:
        print(f"Refusing to start in --http mode: {exc}", file=sys.stderr, flush=True)
        return 2

    if not google_auth.using_env_token():
        log.warning(
            "%s is not set; tools will use the token file, if any. When hosted, set it.",
            google_auth.ENV_TOKEN_JSON,
        )

    # Stateless mode logs "Terminating session" after every request; keep logs readable.
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
    app = build_app(config)
    log.info(
        "Starting google-workspace MCP server on HTTP port %d (hosts: %s, commit: %s)",
        config.port,
        ", ".join(config.allowed_hosts),
        deployed_commit(environ),
    )
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=config.port,
        log_config=None,  # keep our stderr logging setup
        access_log=False,  # no per-request lines; nothing sensitive is logged anyway
        proxy_headers=True,
        forwarded_allow_ips="*",  # the platform's edge terminates TLS
    )
    return 0

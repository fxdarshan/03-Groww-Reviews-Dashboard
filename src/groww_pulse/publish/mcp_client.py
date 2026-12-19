"""MCP session and mapped tool calls, with list_tools checks. Phase 4, architecture §10.

The publisher only ever calls tools that `config/mcp.toml` maps to one of our operations
(`docs.create`, `docs.update`, `docs.search`, `gmail.create_draft`). On connect it lists
each server's tools and fails fast when a mapped tool is missing (PUB-04). Any tool whose
name contains "send" is refused here as well as in the config loader (PUB-06), so there
is no code path that sends mail. Google auth lives inside the MCP servers, never here.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from typing import Any

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from groww_pulse.config import McpConfig, McpServer, ToolBinding

log = logging.getLogger(__name__)

# A target the mcp SDK's Client accepts: an in-memory server (tests), stdio parameters,
# or a streamable-HTTP URL.
Target = Any

MAX_RETRIES = 3  # PUB-12
_TRANSIENT = re.compile(
    r"\b(429|500|502|503|504)\b|rate.?limit|quota|unavailable|timed? ?out|try again",
    re.IGNORECASE,
)
_AUTH = re.compile(
    r"\b(401|403)\b|unauthori[sz]ed|forbidden|invalid_grant|credential|"
    r"token (has )?expired|expired token|re-?auth|sign in again",
    re.IGNORECASE,
)


class PublishError(Exception):
    """Publishing can't go ahead. Messages carry ids and server messages, never note text."""


class ToolCallError(PublishError):
    def __init__(self, operation: str, message: str) -> None:
        super().__init__(message)
        self.operation = operation


def is_send_tool(name: str) -> bool:
    return "send" in name.lower()


def bearer_token(name: str, server: McpServer) -> str | None:
    """The token from the environment variable the config names (PUB-01 when missing)."""
    if not server.bearer_token_env:
        return None
    token = os.environ.get(server.bearer_token_env, "").strip()
    if not token:
        raise PublishError(
            f"The '{name}' MCP server needs a bearer token in the environment variable "
            f"{server.bearer_token_env} (put it in .env). Nothing was published."
        )
    return token


async def open_target(
    name: str,
    server: McpServer,
    stack: AsyncExitStack,
    statuses: dict[str, int] | None = None,
) -> Target:
    """How to reach a configured server. HTTP gets the bearer header and a long timeout.

    `statuses` records the last HTTP error status per server: the SDK reports a 401 only
    as a generic error, and the status is what tells a wrong token from a down server.
    """
    if server.transport == "stdio":
        assert server.command is not None
        return StdioServerParameters(command=server.command, args=list(server.args))
    assert server.url is not None
    token = bearer_token(name, server)
    headers = {"Authorization": f"Bearer {token}"} if token else None
    timeout = httpx2.Timeout(server.timeout_seconds, read=max(server.timeout_seconds, 300))
    http = await stack.enter_async_context(create_mcp_http_client(headers=headers, timeout=timeout))
    if statuses is not None:

        async def record(response: httpx2.Response) -> None:
            if response.status_code >= 400:
                statuses[name] = response.status_code

        http.event_hooks["response"] = [*http.event_hooks.get("response", []), record]
    return streamable_http_client(server.url, http_client=http)


class McpTools:
    """Open sessions to the mapped servers and call mapped operations.

    Use as `async with McpTools(config) as tools: await tools.call("docs.create", values)`.
    `targets` overrides how a server is reached (tests pass in-memory servers).
    """

    def __init__(
        self,
        config: McpConfig,
        targets: Mapping[str, Target] | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        for op, binding in config.tools.items():
            if is_send_tool(binding.tool):
                raise PublishError(f"{op} maps to '{binding.tool}', which looks like a send tool.")
        self.config = config
        self._targets = dict(targets or {})
        self._sleep = sleep
        self._stack = AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self.calls: list[str] = []  # operations called, in order (for reports and tests)
        self._statuses: dict[str, int] = {}

    async def __aenter__(self) -> McpTools:
        try:
            for name in sorted({b.server for b in self.config.tools.values()}):
                server = self.config.servers[name]
                target = self._targets.get(name)
                try:
                    if target is None:
                        target = await open_target(name, server, self._stack, self._statuses)
                    client = await self._stack.enter_async_context(Client(target))
                    tools = await _all_tools(client)
                except PublishError:
                    raise
                except Exception as exc:  # PUB-02: not running, refused, bad URL
                    brief = _brief(exc)
                    status = self._statuses.get(name)
                    if status:
                        brief = f"HTTP {status}; {brief}"
                    hint = "start the server and re-run `pulse publish`"
                    if status in (401, 403) or re.search(
                        r"\b401\b|unauthori[sz]ed", brief, re.IGNORECASE
                    ):
                        hint = (
                            f"check that {server.bearer_token_env or 'the bearer token variable'} "
                            "matches the server's MCP_AUTH_TOKEN"
                        )
                    raise PublishError(
                        f"Couldn't connect to the '{name}' MCP server ({brief}). Nothing was "
                        f"published; {hint}."
                    ) from None
                self._clients[name] = client
                missing = sorted(
                    f"{op} -> {b.tool}"
                    for op, b in self.config.tools.items()
                    if b.server == name and b.tool not in tools
                )
                if missing:  # PUB-04
                    raise PublishError(
                        f"The '{name}' MCP server doesn't offer the mapped tool(s) "
                        f"{', '.join(missing)}. Its tools are: {', '.join(sorted(tools))}. "
                        "Fix config/mcp.toml."
                    )
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    def has(self, operation: str) -> bool:
        return operation in self.config.tools

    def binding(self, operation: str) -> ToolBinding:
        try:
            return self.config.tools[operation]
        except KeyError:
            raise PublishError(f"'{operation}' isn't mapped in config/mcp.toml.") from None

    async def call(self, operation: str, arguments: dict[str, Any]) -> Any:
        """Call a mapped operation and return its parsed result (dict, list or text)."""
        binding = self.binding(operation)
        if is_send_tool(binding.tool):  # belt and braces: never reachable from a valid config
            raise PublishError(f"Refusing to call '{binding.tool}': it looks like a send tool.")
        client = self._clients[binding.server]
        for attempt in range(MAX_RETRIES + 1):
            self.calls.append(operation)
            try:
                result = await client.call_tool(binding.tool, arguments)
            except Exception as exc:
                message = _brief(exc)
            else:
                text = "\n".join(
                    getattr(block, "text", "") for block in (result.content or [])
                ).strip()
                if not getattr(result, "is_error", False):
                    structured = getattr(result, "structured_content", None)
                    return structured if structured is not None else _parse(text)
                message = text or "the tool reported an error with no message"
            if attempt < MAX_RETRIES and _TRANSIENT.search(message):
                wait = 2**attempt
                log.warning(
                    "%s failed (%s); retry %d in %ds", operation, message, attempt + 1, wait
                )
                await (self._sleep or anyio.sleep)(wait)
                continue
            hint = ""
            if _AUTH.search(message):  # PUB-03
                hint = " The server's Google sign-in may have expired: re-authenticate it."
            raise ToolCallError(operation, f"{operation} ({binding.tool}) failed: {message}.{hint}")
        raise AssertionError("unreachable")


async def _all_tools(client: Client) -> set[str]:
    names: set[str] = set()
    cursor = None
    while True:
        page = await (client.list_tools(cursor=cursor) if cursor else client.list_tools())
        names |= {t.name for t in page.tools}
        cursor = getattr(page, "next_cursor", None)
        if not cursor:
            return names


def _parse(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _brief(exc: BaseException) -> str:
    """One line about an exception, unwrapping exception groups from anyio task groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__

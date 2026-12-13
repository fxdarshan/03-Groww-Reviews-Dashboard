"""Google Workspace MCP server: two tools, send_email and append_to_google_doc.

Run modes:
    python server.py           MCP server over stdio (this is what Claude Desktop runs)
    python server.py --auth    one-time Google sign-in in the browser; saves the token
    python server.py --check   verify Python, OAuth client file and token (no Gmail/Docs calls)
    python server.py --http    MCP over Streamable HTTP with bearer-token auth (Railway; see
                               http_server.py and Docs/deployment-plan.md)

In stdio mode stdout carries only MCP protocol messages. All logs go to stderr.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import traceback
from collections.abc import Callable
from typing import Annotated, Any


def _configure_logging() -> None:
    # Configure before the MCP SDK is imported, so its own logging setup is a no-op
    # and nothing is ever written to stdout.
    level = os.environ.get("GWS_MCP_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        stream=sys.stderr,
        level=level if level in {"DEBUG", "INFO", "WARNING", "ERROR"} else "INFO",
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)


_configure_logging()

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp_types import ToolAnnotations  # noqa: E402
from pydantic import Field  # noqa: E402

import docs_service  # noqa: E402
import gmail_service  # noqa: E402
import google_auth  # noqa: E402
from errors import INTERNAL_ERROR, ToolFailure, mask_email, redact  # noqa: E402

log = logging.getLogger("gws_mcp.server")

SERVER_NAME = "google-workspace"
SERVER_INSTRUCTIONS = (
    "Sends plain-text email from the user's Gmail account and appends plain text to an "
    "existing Google Doc. Both tools act on the user's real account: always show the "
    "user exactly what will be sent or appended and get an explicit yes before calling "
    "them. Never invent recipients, document IDs or content."
)
_WRITE_TOOL = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)


def _run_tool(name: str, action: Callable[[], dict[str, Any]], detail: str) -> dict[str, Any]:
    """Run a tool action, log a redacted one-line outcome, and hide unexpected errors."""
    started = time.monotonic()
    try:
        result = action()
    except ToolFailure as failure:
        log.info("%s -> %s (%.1fs) %s", name, failure.code, time.monotonic() - started, detail)
        raise
    except Exception as exc:  # noqa: BLE001 - never let raw exception text reach Claude
        log.error(
            "%s -> %s (%.1fs) %s: %s\n%s",
            name,
            INTERNAL_ERROR,
            time.monotonic() - started,
            type(exc).__name__,
            redact(str(exc))[:500],
            redact("".join(traceback.format_exception(exc))),
        )
        raise ToolFailure(
            INTERNAL_ERROR,
            "Unexpected error in the MCP server. Details were written to the server log. "
            "Do not retry blindly: check Gmail Sent or the document first.",
        ) from None
    ref = result.get("message_id") or result.get("document_id") or ""
    log.info("%s -> OK (%.1fs) %s %s", name, time.monotonic() - started, ref, detail)
    return result


def send_email(
    to: Annotated[str, Field(description="Email address of the primary recipient (one address).")],
    subject: Annotated[str, Field(description="Email subject: one line, not blank.")],
    body: Annotated[str, Field(description="Plain-text email body, not blank.")],
    cc: Annotated[str | None, Field(description="Optional single CC email address.")] = None,
    bcc: Annotated[str | None, Field(description="Optional single BCC email address.")] = None,
) -> dict[str, Any]:
    """Send a plain-text email from the user's authorised Gmail account.

    Before calling this tool you MUST:
    1. Have every required value (to, subject, body) from the user. Never invent or guess
       a recipient, subject or body; ask for anything missing.
    2. Show the user the complete email exactly as it will be sent: From (their authorised
       Google account), To, Cc, Bcc, Subject and the full body.
    3. Get the user's explicit confirmation ("yes, send it") for that exact email. If
       anything changes, show the new version and ask for confirmation again.

    One bare email address per field (to, cc, bcc); no display names. Plain text only.
    The sender is always the authorised account. If this tool returns OUTCOME_UNKNOWN, do
    not call it again unless the user has checked their Gmail Sent folder and asks you to.
    """
    detail = f"to={mask_email(to)} cc={int(bool(cc))} bcc={int(bool(bcc))}"
    return _run_tool(
        "send_email",
        lambda: gmail_service.send_email(to=to, subject=subject, body=body, cc=cc, bcc=bcc),
        detail,
    )


def append_to_google_doc(
    document_id: Annotated[
        str,
        Field(
            description="ID of the existing Google Doc: the part between /d/ and /edit in "
            "https://docs.google.com/document/d/DOCUMENT_ID/edit. A full Docs URL also works."
        ),
    ],
    content: Annotated[str, Field(description="Plain text to append, exactly as confirmed.")],
) -> dict[str, Any]:
    """Append plain text to the end of an existing Google Doc the user can edit.

    Before calling this tool you MUST:
    1. Get the document ID (or full Google Docs URL) and the exact text from the user.
       Never guess a document ID or invent or reword the text.
    2. Show the user the document ID and the exact text that will be appended.
    3. Get the user's explicit confirmation for that exact append.

    The text is added as a new paragraph at the very end of the document (first tab).
    Existing content is never changed, replaced or reformatted. Trailing line breaks in the
    text are dropped. If this tool returns OUTCOME_UNKNOWN, do not call it again until the
    user has looked at the end of the document, to avoid appending the text twice.
    """
    detail = f"chars={len(content or '')}"
    return _run_tool(
        "append_to_google_doc",
        lambda: docs_service.append_to_google_doc(document_id=document_id, content=content),
        detail,
    )


def create_server(**kwargs: Any) -> MCPServer:
    """Build the MCP server with the two tools. kwargs pass through (e.g. HTTP auth)."""
    server = MCPServer(name=SERVER_NAME, instructions=SERVER_INSTRUCTIONS, **kwargs)
    server.add_tool(send_email, title="Send email (Gmail)", annotations=_WRITE_TOOL)
    server.add_tool(append_to_google_doc, title="Append to Google Doc", annotations=_WRITE_TOOL)
    return server


# The stdio server (what Claude Desktop runs locally).
mcp = create_server()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Google Workspace MCP server (Gmail send + Google Docs append).",
        epilog="With no option, runs the MCP server over stdio for Claude Desktop.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--auth", action="store_true", help="sign in to Google once and save the token"
    )
    mode.add_argument(
        "--check", action="store_true", help="check setup without calling Gmail or Docs"
    )
    mode.add_argument(
        "--http",
        action="store_true",
        help="serve MCP over Streamable HTTP with bearer-token auth (Railway)",
    )
    args = parser.parse_args(argv)

    if args.auth:
        return google_auth.cli_auth()
    if args.check:
        return google_auth.cli_check()
    if args.http:
        import http_server

        return http_server.main()

    log.info("Starting google-workspace MCP server on stdio")
    mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

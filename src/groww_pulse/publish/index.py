"""The living index doc: one Google Doc linking to every weekly pulse (Phase 6).

Off unless `[publish] index_doc = true`, or run by hand with `pulse index`. The doc is
rebuilt from the published runs in the database, so running it again is always safe. It
holds week labels, dates and links only: no review text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import date

import anyio

from groww_pulse.analyze.trends import Pulse, published_pulses
from groww_pulse.analyze.weeks import week_of
from groww_pulse.compose.render import TITLE_PREFIX, date_range
from groww_pulse.config import McpConfig, Settings
from groww_pulse.publish.docs import DocResult, publish_doc
from groww_pulse.publish.mcp_client import McpTools, PublishError, Target
from groww_pulse.publish.pipeline import check_config
from groww_pulse.store.db import get_meta, set_meta

INDEX_TITLE = f"{TITLE_PREFIX} — Index"
META_KEY = "index_doc_id"


def index_markdown(pulses: list[Pulse]) -> str:
    lines = [f"# {INDEX_TITLE}", "", "Every weekly pulse, newest first.", ""]
    for pulse in pulses:
        year, number = pulse.week.split("-W")
        week = week_of(date.fromisocalendar(int(year), int(number), 1))
        lines.append(f"- [{pulse.week}]({pulse.doc_url}) ({date_range(week.start, week.end)})")
    return "\n".join(lines) + "\n"


def update_index(
    settings: Settings,
    mcp: McpConfig,
    conn: sqlite3.Connection,
    *,
    dry_run: bool = False,
    targets: Mapping[str, Target] | None = None,
) -> tuple[int, DocResult | None]:
    """(weeks listed, the doc). The doc id is kept in the database, so its link never changes."""
    check_config(settings, mcp)
    assert settings.publish is not None
    pulses = published_pulses(conn)
    if not pulses:
        raise PublishError("No published pulse to list yet. Run `pulse publish` first.")
    if dry_run:
        return len(pulses), None
    folder_id = settings.publish.drive_folder_id
    doc_id = get_meta(conn, META_KEY)

    async def go() -> DocResult:
        async with McpTools(mcp, targets) as tools:
            return await publish_doc(
                tools,
                title=INDEX_TITLE,
                markdown=index_markdown(pulses),
                doc_id=doc_id,
                folder_id=folder_id,
            )

    doc = anyio.run(go)
    with conn:
        set_meta(conn, META_KEY, doc.doc_id)
    return len(pulses), doc

"""`pulse publish`: the validated note becomes a Google Doc and a Gmail draft, through MCP.

Order (architecture §10.1):
1. Pre-flight (G12, PUB-01), before any MCP call: a validated run with `pulse.md` and
   `pulse.html` for the week, a recipient alias, a Drive folder when the mapping needs one,
   and a clean PII lint over the doc body and both email bodies.
2. Connect and check every mapped tool exists (PUB-04).
3. The doc, saved to the manifest straight away, so a Gmail failure only needs the draft
   re-run (§11 failure table).
4. The draft, skipped when the manifest already has one (PUB-11). Updating a doc that
   already has a draft warns that the draft body may lag behind the doc (PUB-13).

`--dry-run` runs the pre-flight only and makes no MCP calls.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio

from groww_pulse.compose.pipeline import write_atomic
from groww_pulse.compose.render import TITLE_PREFIX
from groww_pulse.config import McpConfig, Settings
from groww_pulse.privacy.scrub import lint
from groww_pulse.publish.docs import DocResult, publish_doc
from groww_pulse.publish.gmail import DraftResult, create_draft, email_html, email_text
from groww_pulse.publish.mcp_client import McpTools, PublishError, Target, bearer_token


@dataclass
class PublishPlan:
    week: str
    title: str
    recipient: str
    out_dir: Path
    markdown: str
    html: str
    manifest: dict[str, Any]
    doc_id: str | None
    draft_id: str | None


@dataclass
class PublishReport:
    plan: PublishPlan
    dry_run: bool
    doc: DocResult | None = None
    draft: DraftResult | None = None
    calls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def doc_title(week: str) -> str:
    return f"{TITLE_PREFIX} — {week}"


def check_config(settings: Settings, mcp: McpConfig) -> None:
    """The settings publishing needs. `pulse run` checks them before paying for LLM calls."""
    if settings.publish is None:
        raise PublishError(
            "No [publish] section in config/settings.toml. Set draft_recipient (see "
            "config/settings.example.toml)."
        )
    used = {b.server for b in mcp.tools.values()}
    for name in sorted(used):
        bearer_token(name, mcp.servers[name])  # a missing token fails here, before any call

    uses_folder = any("$folder_id" in b.args.values() for b in mcp.tools.values())
    if uses_folder and not settings.publish.drive_folder_id:
        raise PublishError(
            "config/mcp.toml passes $folder_id but [publish] drive_folder_id isn't set."
        )


def preflight(settings: Settings, mcp: McpConfig, week: str) -> PublishPlan:
    """Everything that can fail without side effects, checked before any MCP call."""
    check_config(settings, mcp)
    assert settings.publish is not None
    out_dir = settings.paths.out_dir / week
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        raise PublishError(f"No run for {week}: run `pulse compose --week {week}` first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") not in ("validated", "published"):
        raise PublishError(
            f"The last compose for {week} is '{manifest.get('status')}', not validated. "
            "Nothing is published for a failed run (CMP-09); fix and re-run `pulse compose`."
        )
    md_path, html_path = out_dir / "pulse.md", out_dir / "pulse.html"
    if not md_path.exists() or not html_path.exists():
        raise PublishError(f"{md_path} or {html_path.name} is missing; re-run `pulse compose`.")
    markdown = md_path.read_text(encoding="utf-8")
    html = html_path.read_text(encoding="utf-8")

    # The doc link is added to the email by code from the server's reply; the lint covers
    # everything else in the doc and in both email parts. (URLs count as PII in review
    # text, so linting the link itself would always fail.)
    bodies = {"doc body": markdown, "email text": markdown, "email HTML": html}
    for name, body in bodies.items():
        hits = Counter(h.kind for h in lint(body))
        if hits:
            kinds = ", ".join(f"{k} ×{n}" for k, n in sorted(hits.items()))
            raise PublishError(f"PII lint failed on the {name} ({kinds}). Nothing was published.")

    publish = manifest.get("publish") or {}
    return PublishPlan(
        week=week,
        title=doc_title(week),
        recipient=settings.publish.draft_recipient,
        out_dir=out_dir,
        markdown=markdown,
        html=html,
        manifest=manifest,
        doc_id=publish.get("doc_id"),
        draft_id=publish.get("draft_id"),
    )


def publish_week(
    settings: Settings,
    mcp: McpConfig,
    week: str,
    *,
    conn: sqlite3.Connection | None = None,
    dry_run: bool = False,
    force_new_draft: bool = False,
    targets: Mapping[str, Target] | None = None,
) -> PublishReport:
    plan = preflight(settings, mcp, week)
    report = PublishReport(plan, dry_run)
    if dry_run:
        return report
    anyio.run(_publish, settings, mcp, plan, report, force_new_draft, targets, conn)
    return report


async def _publish(
    settings: Settings,
    mcp: McpConfig,
    plan: PublishPlan,
    report: PublishReport,
    force_new_draft: bool,
    targets: Mapping[str, Target] | None,
    conn: sqlite3.Connection | None,
) -> None:
    assert settings.publish is not None
    tools = McpTools(mcp, targets)
    try:
        async with tools:
            doc = await publish_doc(
                tools,
                title=plan.title,
                markdown=plan.markdown,
                doc_id=plan.doc_id,
                folder_id=settings.publish.drive_folder_id,
            )
            report.doc = doc
            report.warnings += doc.warnings
            _save(plan, conn, doc_id=doc.doc_id, doc_url=doc.doc_url)

            draft = await create_draft(
                tools,
                to=plan.recipient,
                subject=plan.title,
                text=email_text(plan.markdown, doc.doc_url),
                html=email_html(plan.html, doc.doc_url),
                existing_draft_id=plan.draft_id,
                force_new=force_new_draft,
            )
            report.draft = draft
            if draft.skipped and doc.action != "created":
                report.warnings.append(  # PUB-13
                    "The doc was updated but the existing draft wasn't, so its body may lag "
                    "behind the doc (the link still works). Use --force-new-draft for a new one."
                )
            _save(plan, conn, draft_id=draft.draft_id, published=True)
    finally:
        report.calls = list(tools.calls)


def _save(
    plan: PublishPlan, conn: sqlite3.Connection | None, *, published: bool = False, **ids: Any
) -> None:
    """Write the publish ids to the manifest (and the run row) after each side effect."""
    block = plan.manifest.setdefault("publish", {})
    block.update(ids)
    if published:
        block["published_at"] = datetime.now(UTC).isoformat()
        plan.manifest["status"] = "published"
    text = json.dumps(plan.manifest, indent=2, ensure_ascii=False)
    write_atomic(plan.out_dir / "manifest.json", text)
    run_id = plan.manifest.get("run_id")
    if conn is not None and run_id:
        with conn:
            conn.execute(
                "UPDATE runs SET manifest = ?, status = ?, doc_id = ?, doc_url = ?, draft_id = ? "
                "WHERE run_id = ?",
                (
                    json.dumps(plan.manifest),
                    plan.manifest["status"],
                    block.get("doc_id"),
                    block.get("doc_url"),
                    block.get("draft_id"),
                    run_id,
                ),
            )

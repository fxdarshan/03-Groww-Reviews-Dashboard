"""Puts `out/site.html` online by pushing it to the repo GitHub Pages serves.

`[publish] site_repo` names that repo. A private working copy lives beside the database and
is always reset to the remote first. Only `docs/index.html` is ever changed, and a page that
fails the PII audit is never committed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from groww_pulse.privacy.audit import audit_file
from groww_pulse.site import SiteError

PAGE = "docs/index.html"
TIMEOUT_S = 120


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_S,
        )
    except FileNotFoundError:
        raise SiteError("git isn't installed, so the page can't be put online.") from None
    except subprocess.TimeoutExpired:
        raise SiteError(f"git {args[0]} took longer than {TIMEOUT_S} seconds.") from None


def _run(*args: str, cwd: Path | None = None) -> None:
    done = _git(*args, cwd=cwd)
    if done.returncode:
        lines = done.stderr.strip().splitlines() or ["no message"]
        raise SiteError(f"git {args[0]} failed: {lines[-1]}")


def publish_site(page: Path, repo: str, clone: Path, week: str) -> bool:
    """Push the page. Returns False when the online copy is already the same."""
    finding = audit_file(page)
    if finding:
        kinds = ", ".join(sorted(finding.kinds))
        raise SiteError(f"The page failed the privacy audit ({kinds}); it was not put online.")
    if not (clone / ".git").is_dir():
        _run("clone", "--quiet", "--depth", "1", repo, str(clone))
    _run("remote", "set-url", "origin", repo, cwd=clone)
    _run("fetch", "--quiet", "origin", cwd=clone)
    _run("reset", "--quiet", "--hard", "@{upstream}", cwd=clone)
    target = clone / PAGE
    if not target.is_file():
        raise SiteError(f"{repo} has no {PAGE}; is it the repo that hosts the page?")
    target.write_bytes(page.read_bytes().replace(b"\r\n", b"\n"))
    _run("add", PAGE, cwd=clone)
    if _git("diff", "--cached", "--quiet", cwd=clone).returncode == 0:
        return False
    _run("commit", "--quiet", "-m", f"Update the dashboard to {week}", cwd=clone)
    _run("push", "--quiet", "origin", "HEAD", cwd=clone)
    return True

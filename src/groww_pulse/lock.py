"""One writer at a time: an operating-system lock on `data/.lock` (OPS-03, G14).

The lock belongs to the open file handle, so the system releases it when the process ends,
even after a crash or a power cut. There is no stale lock to detect or clean up. The file
itself stays behind and records who took the lock last; its presence means nothing.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

if os.name == "nt":
    import msvcrt

    # Windows locks block reads of the locked bytes, so lock one far past the content.
    _OFFSET = 1 << 30

    def _try_lock(fh: IO[str]) -> bool:
        fh.seek(_OFFSET)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fh: IO[str]) -> None:
        fh.seek(_OFFSET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fh: IO[str]) -> bool:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(fh: IO[str]) -> None:
        fcntl.flock(fh, fcntl.LOCK_UN)


class LockBusy(Exception):
    """Another pulse command is writing."""


def _holder(path: Path) -> str:
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        return f"`pulse {info['command']}`, process {info['pid']}, started {info['started_at']}"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown process"


@contextmanager
def run_lock(path: Path, command: str) -> Iterator[None]:
    """Hold the lock for the block, or raise LockBusy straight away."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        if not _try_lock(fh):
            raise LockBusy(
                f"Another pulse command is already running ({_holder(path)}). "
                "Nothing was changed; try again when it finishes."
            )
        try:
            started = datetime.now(UTC).isoformat(timespec="seconds")
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps({"pid": os.getpid(), "command": command, "started_at": started}))
            fh.flush()
            yield
        finally:
            _unlock(fh)

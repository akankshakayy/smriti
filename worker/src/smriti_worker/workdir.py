"""Temporary folders for a meeting's audio on the host (plan 10.80). A worker that dies
cannot delete its own, so each names its process and every start removes those whose
process is gone: on 29-Dec six copies of one recording were left behind that way."""

import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

NAME = re.compile(r"^smriti-(?:indic|indic-eval|separation)-(?:(\d+)-)?[a-z0-9_]{8}$")
UNNAMED_AFTER_S = 24 * 3600  # folders from before this carry no process id


def make(kind: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"smriti-{kind}-{os.getpid()}-"))


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep(root: Path | None = None) -> int:
    """Delete the folders of processes that no longer run; returns how many."""
    gone = 0
    for path in (root or Path(tempfile.gettempdir())).glob("smriti-*"):
        m = NAME.match(path.name)
        try:
            if m is None or path.is_symlink() or path.stat().st_uid != os.getuid():
                continue
            if m[1]:
                if _running(int(m[1])):
                    continue
            elif time.time() - path.stat().st_mtime < UNNAMED_AFTER_S:
                continue
        except FileNotFoundError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        gone += 1
    if gone:
        logger.info("removed %d temporary folder(s) of workers that had stopped", gone)
    return gone

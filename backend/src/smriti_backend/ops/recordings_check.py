"""Are the original recordings still what was uploaded (rule 2)? OPS_VERIFY_RECORDINGS:
at start-up every stored track is read once and compared with the checksum it was
uploaded with. Read-only; logs ids, sizes and counts, nothing of what was said.

Items "<bytes>:<sha256 prefix>" also say which recording a file elsewhere is a copy of
(the whole of one, or its beginning), so a leftover copy is removed only when its
original is known to be there (10.80)."""

import hashlib
import json
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

COPY = re.compile(r"^(\d{1,12}):([0-9a-f]{12,64})$")
PIECE = 1 << 20


def _digests(storage: Storage, key: str, cuts: list[int]) -> tuple[str, int, dict[int, str]]:
    """The file's SHA-256 and size, and the SHA-256 of its first `cut` bytes for each cut."""
    digest, size, found = hashlib.sha256(), 0, {}
    left = sorted(cuts)
    with storage.open(key) as f:
        while True:
            want = min(PIECE, left[0] - size) if left else PIECE
            piece = f.read(want) if want else b""
            digest.update(piece)
            size += len(piece)
            if left and size == left[0]:
                found[left.pop(0)] = digest.hexdigest()
            elif not piece:
                return digest.hexdigest(), size, found


def verify(db: Session, storage: Storage, spec: str) -> dict[str, Any]:
    copies = [(int(m[1]), m[2]) for s in spec.split(",") if (m := COPY.match(s.strip()))]
    rows = db.execute(
        select(
            AudioTrack.conversation_id,
            AudioTrack.storage_key,
            AudioTrack.size_bytes,
            AudioTrack.sha256,
        )
    ).all()
    intact, changed = 0, []
    matched: dict[str, dict[str, Any]] = {}
    for meeting, key, size, sha in rows:
        cuts = sorted({n for n, _ in copies if 0 < n <= size})
        try:
            got, length, starts = _digests(storage, key, cuts)
        except OSError:
            got, length, starts = "", 0, {}
        ok = got == sha and length == size
        intact += ok
        if not ok:
            changed.append(str(meeting))
        for n, prefix in copies:
            if starts.get(n, "").startswith(prefix):
                matched[f"{n}:{prefix}"] = {
                    "meeting": str(meeting),
                    "original_intact": ok,
                    "whole": n == size,
                }
    return {"checked": len(rows), "intact": intact, "changed": changed, "copies": matched}


def run(db: Session, storage: Storage, spec: str) -> dict[str, Any]:
    outcome = verify(db, storage, spec)
    logger.log(
        logging.ERROR if outcome["changed"] else logging.INFO,
        "RECORDINGS INTACT %s",
        json.dumps(outcome),
    )
    return outcome

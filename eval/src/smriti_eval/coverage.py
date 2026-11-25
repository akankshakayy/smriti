"""What the transcription golden set covers, as one line for every eval report.

Computed from the samples' meta.json (not hard-coded), so the line changes by
itself once meeting clips are added. Draft samples (the pipeline's own output,
never scored) do not count as coverage.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from smriti_eval.golden import GOLDEN_DIR, META_FILE

MEETING_TYPES = ("online", "in_room")
SAHAYAK = "sahayak_call"


def counts(root: Path = GOLDEN_DIR) -> dict[str, Any]:
    """Golden samples (to_correct or verified) by meeting type and source."""
    by_type: dict[str, int] = {}
    by_source: dict[str, int] = {}
    verified = 0
    if root.is_dir():
        for meta_path in sorted(root.glob(f"*/{META_FILE}")):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            status = meta.get("reference_status")
            if status == "draft":
                continue
            kind = meta.get("meeting_type") or "unknown"
            source = meta.get("source") or "smriti_meeting"
            by_type[kind] = by_type.get(kind, 0) + 1
            by_source[source] = by_source.get(source, 0) + 1
            verified += status == "verified"
    return {"by_meeting_type": by_type, "by_source": by_source, "verified": verified}


def note(summary: dict[str, Any]) -> str | None:
    """The warning to print, or None once the set holds meeting audio."""
    by_type = summary["by_meeting_type"]
    if any(by_type.get(kind) for kind in MEETING_TYPES):
        return None
    phone = by_type.get("phone", 0)
    if not phone:
        return (
            "Golden set has no samples yet. Results don't yet apply to phone calls, "
            "online or in-room meetings."
        )
    plural = "call" if phone == 1 else "calls"
    calls = (
        f"{phone} Sahayak {plural}"
        if summary["by_source"].get(SAHAYAK, 0) == phone
        else f"{phone} {plural}"
    )
    return (
        f"Golden set covers phone calls only ({calls}). No meeting audio yet — "
        "results don't yet apply to online or in-room meetings."
    )


def coverage(root: Path = GOLDEN_DIR) -> dict[str, Any]:
    """For result files: the counts plus the note (None when nothing to warn)."""
    summary = counts(root)
    return {**summary, "note": note(summary)}


def banner(root: Path = GOLDEN_DIR) -> str | None:
    """The note framed for terminal output."""
    text = note(counts(root))
    return f"NOTE: {text}" if text else None

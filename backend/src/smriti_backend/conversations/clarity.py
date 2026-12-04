"""Unclear lines (plan 10.37): lines the recognizer was unsure of, or too quiet to
trust. Unknown is better than wrong, so such a line

- shows "[unclear]" in the transcript (the model's text stays available behind
  "show what the model heard"),
- is not evidence: summaries and action points never cite it (the LLM sees
  "[unclear]" in its place), and
- is not used for voice matching (`speaker_id.decision`).

A line is unclear when its confidence (its own, or its raw line's for a diarized
line: `transcript_segments.confidence`, the geometric mean of its tokens'
probabilities) is below UNCLEAR_LINE_CONFIDENCE (`LOW_CONFIDENCE`), or its level is
below LOW_AUDIO_DBFS (`LOW_AUDIO`). A line a person corrected is never unclear: a
person heard it. Lines without a confidence (Sarvam, older meetings) are judged by
their level only. Numbers only; raw rows are never changed (rule 2).
"""

import uuid
from collections.abc import Sequence
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.conversations.corrections import corrected_texts
from smriti_backend.conversations.levels import levels_for
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.settings import Settings

UNCLEAR_TEXT = "[unclear]"


class UnclearReason(StrEnum):
    LOW_CONFIDENCE = "low_confidence"
    LOW_AUDIO = "low_audio"


def confidences(db: Session, segments: Sequence[TranscriptSegment]) -> dict[uuid.UUID, float]:
    """Each line's recognizer confidence: its own, else its raw line's."""
    out = {s.id: s.confidence for s in segments if s.confidence is not None}
    sources = {s.source_segment_id for s in segments if s.id not in out and s.source_segment_id}
    if sources:
        raw = dict(
            db.execute(
                select(TranscriptSegment.id, TranscriptSegment.confidence).where(
                    TranscriptSegment.id.in_(sources), TranscriptSegment.confidence.is_not(None)
                )
            ).all()
        )
        for s in segments:
            if s.id not in out and s.source_segment_id in raw:
                out[s.id] = raw[s.source_segment_id]
    return out


def unclear_lines(
    db: Session, segments: Sequence[TranscriptSegment], settings: Settings
) -> dict[uuid.UUID, UnclearReason]:
    """The unclear lines among `segments`, with why (low confidence first)."""
    if not segments:
        return {}
    known = confidences(db, segments)
    levels = levels_for(db, [s.id for s in segments])
    corrected = corrected_texts(db, [s.id for s in segments])
    out: dict[uuid.UUID, UnclearReason] = {}
    for s in segments:
        if s.id in corrected:
            continue
        if s.id in known and known[s.id] < settings.unclear_line_confidence:
            out[s.id] = UnclearReason.LOW_CONFIDENCE
        elif s.id in levels and levels[s.id] < settings.low_audio_dbfs:
            out[s.id] = UnclearReason.LOW_AUDIO
    return out

"""Stored instruction flags of a transcript version (computed by the screen stage)."""

import uuid
from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.guardrails.injection import DETECTOR_VERSION, instruction_patterns
from smriti_backend.guardrails.models import InstructionFlag


def flag_transcript(db: Session, conversation_id: uuid.UUID, transcript_id: uuid.UUID) -> int:
    """(Re)compute the flags of one version. Idempotent; the caller commits."""
    db.execute(delete(InstructionFlag).where(InstructionFlag.transcript_id == transcript_id))
    count = 0
    for segment in db.scalars(
        select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
    ):
        patterns = instruction_patterns(segment.text)
        if patterns:
            db.add(
                InstructionFlag(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    segment_id=segment.id,
                    patterns=patterns,
                    detector_version=DETECTOR_VERSION,
                )
            )
            count += 1
    db.flush()
    return count


def flagged_segments(db: Session, segment_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
    return {
        segment_id: patterns
        for segment_id, patterns in db.execute(
            select(InstructionFlag.segment_id, InstructionFlag.patterns).where(
                InstructionFlag.segment_id.in_(list(segment_ids))
            )
        )
    }

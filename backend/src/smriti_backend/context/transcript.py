"""A meeting's current transcript version as lines, read through the access
check (rule 4)."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.conversations.clarity import UNCLEAR_TEXT, unclear_lines
from smriti_backend.conversations.models import Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.pii.service import redacted_texts
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.labels import effective_labels


@dataclass(frozen=True)
class TranscriptLine:
    segment_id: str
    start_ms: int
    source: str | None
    speaker_label: str | None
    text: str
    # 10.37: the recognizer was unsure (or the audio too quiet): the text reads
    # "[unclear]" and the line is never cited as evidence.
    unclear: bool = False

    def render(self, ref: str) -> str:
        """The line as the LLM sees it (the same format summarization uses)."""
        seconds = self.start_ms // 1000
        stamp = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        who = self.speaker_label or "unknown speaker"
        track = f", {self.source}" if self.source else ""
        return f"[{ref}] {stamp} {who}{track}: {self.text}"


@dataclass(frozen=True)
class MeetingTranscript:
    conversation_id: uuid.UUID
    transcript_id: uuid.UUID
    lines: list[TranscriptLine]


def load_transcript(
    db: Session, user: User, conversation_id: uuid.UUID
) -> MeetingTranscript | None:
    """The current version's lines in time order, or None if `user` cannot access
    the meeting (or it has no transcript yet)."""
    stmt = select(Transcript.id).where(
        Transcript.conversation_id == conversation_id, Transcript.id.in_(current_transcript_ids())
    )
    transcript_id = db.scalars(
        restrict_to_accessible(stmt, user, Transcript.conversation_id)
    ).first()
    if transcript_id is None:
        return None
    segments = db.scalars(
        restrict_to_accessible(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id),
            user,
            TranscriptSegment.conversation_id,
        )
    ).all()
    ordered = sorted(segments, key=lambda s: (s.start_ms, s.source.value if s.source else ""))
    texts = redacted_texts(db, ordered)  # PII never reaches a prompt (plan 6.2)
    labels = effective_labels(db, ordered)  # speakers as corrected (10.14)
    unclear = unclear_lines(db, ordered, get_settings())  # never evidence (10.37)
    return MeetingTranscript(
        conversation_id,
        transcript_id,
        [
            TranscriptLine(
                str(s.id),
                s.start_ms,
                s.source.value if s.source else None,
                labels[s.id],
                UNCLEAR_TEXT if s.id in unclear else " ".join(texts[s.id].split()),
                unclear=s.id in unclear,
            )
            for s in ordered
        ],
    )

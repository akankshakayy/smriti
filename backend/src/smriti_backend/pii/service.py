"""Stored PII spans and the redacted view (plan task 6.2.2).

Everything that shows or sends transcript text uses `redacted_texts`:
- the segments API (unless the owner or an editor asks for `view=raw`);
- Q&A citations and context;
- summarization prompts;
- search chunks, and so the search index and its embeddings.

Corrected lines (plan 14.3) are shown with their newest correction.

A version screened by the current detector uses its stored spans. Any other
version (not screened yet, or screened by an older detector) is redacted by
detecting on the fly, so unredacted text is never served while the `screen`
stage is pending.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from smriti_backend.access.models import AccessLevel
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.auth.models import User
from smriti_backend.conversations.corrections import corrected_texts
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.pii.detect import DETECTOR_VERSION, detect, redact
from smriti_backend.pii.models import PiiScreening, PiiSpan


def screen_transcript(db: Session, conversation_id: uuid.UUID, transcript_id: uuid.UUID) -> int:
    """(Re)compute and store the spans of one transcript version. Idempotent.
    Returns the number of spans; the caller commits."""
    db.execute(delete(PiiSpan).where(PiiSpan.transcript_id == transcript_id))
    count = 0
    for segment in db.scalars(
        select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
    ):
        for span in detect(segment.text):
            db.add(
                PiiSpan(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    segment_id=segment.id,
                    start=span.start,
                    end=span.end,
                    kind=span.kind.value,
                    detector_version=DETECTOR_VERSION,
                )
            )
            count += 1
    screening = db.get(PiiScreening, transcript_id)
    if screening is None:
        db.add(
            PiiScreening(
                transcript_id=transcript_id,
                conversation_id=conversation_id,
                detector_version=DETECTOR_VERSION,
                span_count=count,
            )
        )
    else:
        screening.detector_version, screening.span_count = DETECTOR_VERSION, count
    db.flush()
    return count


def redacted_texts(db: Session, segments: Iterable[TranscriptSegment]) -> dict[uuid.UUID, str]:
    """{segment id: its text with PII replaced by markers such as "[PHONE]"}."""
    segments = list(segments)
    if not segments:
        return {}
    transcripts = {s.transcript_id for s in segments}
    screened = set(
        db.scalars(
            select(PiiScreening.transcript_id).where(
                PiiScreening.transcript_id.in_(transcripts),
                PiiScreening.detector_version == DETECTOR_VERSION,
            )
        )
    )
    stored: dict[uuid.UUID, list[tuple[int, int, str]]] = defaultdict(list)
    ids = [s.id for s in segments if s.transcript_id in screened]
    if ids:
        for segment_id, start, end, kind in db.execute(
            select(PiiSpan.segment_id, PiiSpan.start, PiiSpan.end, PiiSpan.kind).where(
                PiiSpan.segment_id.in_(ids)
            )
        ):
            stored[segment_id].append((start, end, kind))
    # People's corrections replace a line's text (plan 14.3); stored spans were found
    # in the old text, so a corrected line is screened on the fly.
    corrected = corrected_texts(db, [s.id for s in segments])
    out = {}
    for s in segments:
        if s.id in corrected:
            out[s.id] = redact(corrected[s.id], detect(corrected[s.id]))
        elif s.transcript_id in screened:
            out[s.id] = redact(s.text, stored.get(s.id, []))
        else:
            out[s.id] = redact(s.text, detect(s.text))
    return out


def redacted_text(db: Session, segment: TranscriptSegment) -> str:
    return redacted_texts(db, [segment])[segment.id]


def pii_kinds(db: Session, segment_ids: Iterable[uuid.UUID]) -> Mapping[uuid.UUID, list[str]]:
    """The stored PII kinds per segment (for showing that something was hidden)."""
    out: dict[uuid.UUID, list[str]] = defaultdict(list)
    for segment_id, kind in db.execute(
        select(PiiSpan.segment_id, PiiSpan.kind).where(PiiSpan.segment_id.in_(list(segment_ids)))
    ):
        out[segment_id].append(kind)
    return out


def can_see_raw(db: Session, user: User, conversation_id: uuid.UUID) -> bool:
    """Raw PII is for the meeting's owner and editors only (not viewers, and not
    admins under break-glass, which is read-only)."""
    stmt = select(Conversation.id).where(Conversation.id == conversation_id)
    return (
        db.scalars(restrict_to_accessible(stmt, user, Conversation.id, AccessLevel.EDITOR)).first()
        is not None
    )

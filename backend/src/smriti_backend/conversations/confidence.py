"""Per-word recognition confidence (plans 4.6, 14.1).

Whisper gives every word a probability. They are kept in `segment_words`, one row
per raw ASR segment, written by the `transcribe` stage. Meetings transcribed
before this was added are filled in by `backfill_words` from the raw ASR output
in Storage. The raw transcript itself is never changed: this is derived data.

Readers (`low_confidence_spans`) turn the words below
ASR_LOW_CONFIDENCE_THRESHOLD into character spans of the text actually shown (a
diarized line uses its raw segment's words within its time range; a word that
can't be found in the shown text, e.g. inside redacted PII, is skipped).
"""

import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from smriti_backend.conversations.models import Transcript, TranscriptKind, TranscriptSegment
from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped
from smriti_backend.storage import Storage

Word = list  # [start_ms, end_ms, word, probability]


class SegmentWords(OrgScoped, Base):
    __tablename__ = "segment_words"

    segment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcript_segments.id", ondelete="CASCADE"), primary_key=True
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE"), index=True
    )
    # [[start_ms, end_ms, word, probability], ...] in order.
    words: Mapped[list[list[object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def words_rows(
    segment_id: uuid.UUID, transcript_id: uuid.UUID, words: Iterable[object]
) -> SegmentWords:
    """A row from ASR words (objects with start_ms, end_ms, word, probability)."""
    return SegmentWords(
        segment_id=segment_id,
        transcript_id=transcript_id,
        words=[[w.start_ms, w.end_ms, w.word, round(float(w.probability), 4)] for w in words],  # type: ignore[attr-defined]
    )


def backfill_words(sessions: sessionmaker[Session], storage: Storage) -> int:
    """Fill `segment_words` for raw transcripts made before it existed. Returns
    how many segments got their words."""
    filled = 0
    with sessions() as db:
        transcripts = db.scalars(
            select(Transcript).where(
                Transcript.kind == TranscriptKind.RAW_ASR,
                Transcript.raw_output_key.is_not(None),
                ~select(SegmentWords.segment_id)
                .where(SegmentWords.transcript_id == Transcript.id)
                .exists(),
            )
        ).all()
        work = [(t.id, t.raw_output_key) for t in transcripts]
    for transcript_id, key in work:
        try:
            with storage.open(key) as f:  # type: ignore[arg-type]
                raw = json.loads(f.read())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        with sessions.begin() as db:
            for track in raw.get("tracks", []):
                rows = db.scalars(
                    select(TranscriptSegment)
                    .where(
                        TranscriptSegment.transcript_id == transcript_id,
                        TranscriptSegment.source == track.get("source"),
                    )
                    .order_by(TranscriptSegment.start_ms, TranscriptSegment.end_ms)
                ).all()
                by_time = {(s.start_ms, s.end_ms, s.text): s for s in rows}
                for seg in track.get("segments", []):
                    row = by_time.get((seg.get("start_ms"), seg.get("end_ms"), seg.get("text")))
                    if row is None or not seg.get("words"):
                        continue
                    db.add(
                        SegmentWords(
                            segment_id=row.id,
                            transcript_id=transcript_id,
                            words=[
                                [
                                    w["start_ms"],
                                    w["end_ms"],
                                    w["word"],
                                    round(float(w["probability"]), 4),
                                ]
                                for w in seg["words"]
                            ],
                        )
                    )
                    filled += 1
    return filled


def words_for(db: Session, segments: Sequence[TranscriptSegment]) -> dict[uuid.UUID, list[Word]]:
    """{segment id: its words}; a derived (diarized) segment gets its raw segment's
    words within its own time range."""
    sources = {s.id: (s.source_segment_id or s.id) for s in segments}
    rows = {
        r.segment_id: r.words
        for r in db.scalars(
            select(SegmentWords).where(SegmentWords.segment_id.in_(set(sources.values())))
        )
    }
    out = {}
    for s in segments:
        words = rows.get(sources[s.id])
        if words is None:
            continue
        if s.source_segment_id is not None:
            words = [w for w in words if w[1] > s.start_ms and w[0] < s.end_ms]  # type: ignore[operator]
        out[s.id] = words
    return out


def low_confidence_spans(text: str, words: Sequence[Word], threshold: float) -> list[list[float]]:
    """[[start, end, probability], ...] character spans in `text` of words below
    `threshold`, found in order (a word not found is skipped)."""
    spans: list[list[float]] = []
    cursor = 0
    for w in words:
        token = str(w[2]).strip()
        if not token:
            continue
        at = text.find(token, cursor)
        if at < 0:
            continue
        cursor = at + len(token)
        if float(w[3]) < threshold:  # type: ignore[arg-type]
            spans.append([at, cursor, round(float(w[3]), 2)])  # type: ignore[arg-type]
    return spans

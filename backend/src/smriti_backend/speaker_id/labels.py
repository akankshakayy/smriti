"""A line's speaker as people see it (plan 10.14).

Diarized lines keep their anonymous label forever (CLAUDE.md rule 2). The speaker
editor's moves and merges are `segment_speaker_overrides` on the `corrected` version;
the newest override of a line is its speaker. Every reader of `speaker_label` uses
`effective_labels` (segments API, sources, search chunks, summaries, action points,
Q&A context), the way corrected text reaches them through `redacted_texts`. A newer
diarized version (re-transcription) has new line ids, so it starts clean.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import Transcript, TranscriptKind, TranscriptSegment
from smriti_backend.speaker_id.models import SegmentSpeakerOverride, SpeakerEdit, SpeakerEditKind


def overridden_labels(db: Session, segment_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """{line id: its newest corrected speaker} for the lines that were moved or merged."""
    ids = list(segment_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(SegmentSpeakerOverride.segment_id, SegmentSpeakerOverride.speaker_label)
        .where(SegmentSpeakerOverride.segment_id.in_(ids))
        .ext(distinct_on(SegmentSpeakerOverride.segment_id))
        .order_by(SegmentSpeakerOverride.segment_id, SegmentSpeakerOverride.created_at.desc())
    ).all()
    return dict(rows)


def effective_labels(
    db: Session, segments: Iterable[TranscriptSegment]
) -> dict[uuid.UUID, str | None]:
    """{line id: its speaker label as corrected, else as diarized}."""
    items = list(segments)
    moved = overridden_labels(db, [s.id for s in items])
    return {s.id: moved.get(s.id, s.speaker_label) for s in items}


def label_of(db: Session, segment: TranscriptSegment) -> str | None:
    return effective_labels(db, [segment])[segment.id]


def speakers_of(
    db: Session, segments: Iterable[TranscriptSegment]
) -> dict[uuid.UUID, tuple[str | None, str | None]]:
    """{line id: (its effective label, the confirmed name of that label or None)}."""
    from smriti_backend.conversations.models import SpeakerName

    items = list(segments)
    labels = effective_labels(db, items)
    meetings = {s.conversation_id for s in items}
    names: dict[tuple[uuid.UUID, str], str] = {}
    if meetings:
        names = {
            (cid, label): name
            for cid, label, name in db.execute(
                select(
                    SpeakerName.conversation_id, SpeakerName.speaker_label, SpeakerName.display_name
                ).where(SpeakerName.conversation_id.in_(meetings))
            )
        }
    out: dict[uuid.UUID, tuple[str | None, str | None]] = {}
    for s in items:
        label = labels[s.id]
        out[s.id] = (label, names.get((s.conversation_id, label)) if label else None)
    return out


# The edits that say who a speaker is; merges, moves and rejections do not.
NAMING_KINDS = (
    SpeakerEditKind.RENAME,
    SpeakerEditKind.ACCEPT,
    SpeakerEditKind.UNKNOWN,
    SpeakerEditKind.NOT_ENROLLED,
    SpeakerEditKind.MIXED,
)


def naming_states(db: Session, base_id: uuid.UUID) -> dict[str, SpeakerEditKind]:
    """{speaker label: its newest naming edit} on the corrected version over `base_id`
    (the current diarized or raw version). Edits made on an older version (before
    re-identification) do not apply: its labels were other voices."""
    rows = db.execute(
        select(SpeakerEdit.speaker_label, SpeakerEdit.kind)
        .join(Transcript, Transcript.id == SpeakerEdit.transcript_id)
        .where(
            Transcript.derived_from_id == base_id,
            Transcript.kind == TranscriptKind.CORRECTED,
            SpeakerEdit.kind.in_(NAMING_KINDS),
        )
        .order_by(SpeakerEdit.created_at, SpeakerEdit.id)
    ).all()
    out: dict[str, SpeakerEditKind] = {}
    for label, kind in rows:
        out[label] = kind
    return out

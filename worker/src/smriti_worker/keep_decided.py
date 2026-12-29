"""Re-identify keeps what people decided (plan 10.53).

Re-identify used to clear every confirmed name of the meeting, because the old labels
meant other voices after clustering again. Now the speakers people decided keep their
speech and their naming, and only the rest is clustered again:

- **decided lines**: every line of the current version whose speaker has a confirmed
  name (`speaker_names`) or a naming edit (named, accepted, Not enrolled; not
  "unknown", which is nobody's name), and every line a person moved to a speaker;
- in the new diarization, a piece lying mostly (PIN_SHARE) inside decided lines of one
  speaker on its track keeps that speaker's label; the other pieces take the new
  clustering's labels, numbered after every label the meeting ever had (no old label
  is reused for another voice);
- the confirmed names stay (`speaker_names` rows of the kept labels); each kept label's
  newest naming edit is copied, marked `carried_from`, to the `corrected` version over
  the new diarized version (the answer key reads it there); a text correction is copied
  when its line comes back with exactly the same span.

Nothing is guessed: a piece that is not clearly inside a decided speaker's lines is
left to the clustering, and a name never moves to speech nobody gave it.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from smriti_backend.conversations.models import Transcript

PIN_SHARE = 0.5
# Kept speakers get track-speaker ids from here down (clear of ME = 0 and ECHO = -1).
PIN_BASE = -1000
MIC_LABEL = "Me"


@dataclass(frozen=True)
class DecidedLine:
    source: str
    start_ms: int
    end_ms: int
    label: str


@dataclass(frozen=True)
class CarriedEdit:
    label: str
    kind: str
    details: dict[str, Any]
    edited_by: uuid.UUID | None
    edit_id: uuid.UUID


@dataclass(frozen=True)
class CarriedCorrection:
    source_segment_id: uuid.UUID | None
    start_ms: int
    end_ms: int
    before_text: str
    text: str
    edited_by: uuid.UUID | None


@dataclass
class Decided:
    lines: list[DecidedLine] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)  # decided (named) labels
    all_labels: set[str] = field(default_factory=set)  # every label the meeting had
    edits: list[CarriedEdit] = field(default_factory=list)
    corrections: list[CarriedCorrection] = field(default_factory=list)


def load_decided(db: Session, conversation_id: uuid.UUID) -> Decided:
    """What people decided on the meeting's current version."""
    from smriti_backend.conversations.corrections import SegmentCorrection
    from smriti_backend.conversations.models import (
        SpeakerName,
        Transcript,
        TranscriptKind,
        TranscriptSegment,
    )
    from smriti_backend.conversations.versions import current_transcript_ids
    from smriti_backend.speaker_id.labels import NAMING_KINDS, overridden_labels
    from smriti_backend.speaker_id.models import SpeakerEdit, SpeakerEditKind

    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()
    out = Decided()
    if base is None:
        return out
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
    )
    moved = overridden_labels(db, [s.id for s in segments])
    edits = db.execute(
        select(SpeakerEdit)
        .join(Transcript, Transcript.id == SpeakerEdit.transcript_id)
        .where(
            Transcript.derived_from_id == base.id,
            Transcript.kind == TranscriptKind.CORRECTED,
            SpeakerEdit.kind.in_(NAMING_KINDS),
        )
        .order_by(SpeakerEdit.created_at, SpeakerEdit.id)
    ).scalars()
    newest: dict[str, Any] = {}
    for e in edits:
        newest[e.speaker_label] = e
    named = set(
        db.scalars(
            select(SpeakerName.speaker_label).where(SpeakerName.conversation_id == conversation_id)
        )
    )
    # Clustering may change these again: nobody knows them, or they are several people.
    undecided = (SpeakerEditKind.UNKNOWN, SpeakerEditKind.MIXED)
    decided = named | {lb for lb, e in newest.items() if e.kind not in undecided}
    decided.discard(MIC_LABEL)
    out.labels = decided
    for s in segments:
        label = moved.get(s.id, s.speaker_label)
        if label:
            out.all_labels.add(label)
        if s.speaker_label:
            out.all_labels.add(s.speaker_label)
        if not label or label == MIC_LABEL or s.source is None:
            continue
        if label in decided or s.id in moved:
            out.lines.append(DecidedLine(s.source.value, s.start_ms, s.end_ms, label))
    kept = {x.label for x in out.lines}
    out.edits = [
        CarriedEdit(lb, e.kind.value, dict(e.details or {}), e.edited_by, e.id)
        for lb, e in newest.items()
        if lb in kept and e.kind != SpeakerEditKind.UNKNOWN
    ]
    by_id = {s.id: s for s in segments}
    corrections = db.execute(
        select(SegmentCorrection)
        .where(SegmentCorrection.segment_id.in_(list(by_id)))
        .order_by(SegmentCorrection.created_at, SegmentCorrection.id)
    ).scalars()
    latest: dict[uuid.UUID, Any] = {}
    for c in corrections:
        latest[c.segment_id] = c
    for sid, c in latest.items():
        s = by_id[sid]
        out.corrections.append(
            CarriedCorrection(
                s.source_segment_id, s.start_ms, s.end_ms, c.before_text, c.text, c.edited_by
            )  # fmt: skip
        )
    return out


def pin_decided_pieces(
    pieces: Sequence[Any],
    labels: dict[tuple[Any, int], str],
    decided: Decided,
) -> tuple[list[Any], dict[tuple[Any, int], str], dict[str, Any]]:
    """Pieces lying mostly inside one decided speaker's lines keep that speaker; the
    other speakers are renumbered after every label the meeting ever had."""
    by_source: dict[str, list[DecidedLine]] = defaultdict(list)
    for x in decided.lines:
        by_source[x.source].append(x)
    pinned_ids: dict[tuple[Any, str], int] = {}
    out_pieces: list[Any] = []
    pinned_ms = 0
    for p in pieces:
        label = labels.get((p.source, p.speaker)) if p.speaker is not None else None
        length = p.end_ms - p.start_ms
        if label == MIC_LABEL or p.speaker is None or length <= 0:
            out_pieces.append(p)
            continue
        overlap: Counter[str] = Counter()
        for x in by_source.get(p.source.value, ()):
            ms = min(p.end_ms, x.end_ms) - max(p.start_ms, x.start_ms)
            if ms > 0:
                overlap[x.label] += ms
        if overlap:
            best, ms = overlap.most_common(1)[0]
            if ms >= PIN_SHARE * length:
                sid = pinned_ids.setdefault((p.source, best), PIN_BASE - len(pinned_ids))
                out_pieces.append(replace(p, speaker=sid))
                pinned_ms += length
                continue
        out_pieces.append(p)
    used_keys = {(p.source, p.speaker) for p in out_pieces if p.speaker is not None}
    new_labels: dict[tuple[Any, int], str] = {
        (src, sid): lb for (src, lb), sid in pinned_ids.items()
    }
    avoid = set(decided.all_labels) | set(new_labels.values())
    number = 0
    first_seen = sorted(
        (k for k in labels if k in used_keys and labels[k] != MIC_LABEL),
        key=lambda k: min(p.start_ms for p in out_pieces if (p.source, p.speaker) == k),
    )
    for k in first_seen:
        number += 1
        while f"Speaker {number}" in avoid:
            number += 1
        new_labels[k] = f"Speaker {number}"
        avoid.add(new_labels[k])
    for k, lb in labels.items():
        if lb == MIC_LABEL and k in used_keys:
            new_labels[k] = lb
    stats = {
        "kept_speakers": len({lb for (_, lb) in pinned_ids}),
        "kept_pieces": sum(
            1 for p in out_pieces if p.speaker is not None and p.speaker <= PIN_BASE
        ),
        "kept_seconds": round(pinned_ms / 1000, 1),
        "decided_speakers": len(decided.labels),
    }
    return out_pieces, new_labels, stats


def carry(
    db: Session,
    conversation_id: uuid.UUID,
    new_base: Transcript,
    segments: Sequence[Any],
    decided: Decided,
    kept_labels: set[str],
) -> dict[str, int]:
    """Copy naming edits and exactly-matching text corrections to the new version;
    keep confirmed names of kept speakers and remove only names of speakers that are
    gone (their speech no longer has that label)."""
    from smriti_backend.conversations.corrections import SegmentCorrection, corrected_version
    from smriti_backend.conversations.models import SpeakerName
    from smriti_backend.speaker_id.models import SpeakerEdit, SpeakerEditKind

    stats = {"names_kept": 0, "names_removed": 0, "edits_carried": 0, "corrections_carried": 0,
             "corrections_dropped": 0}  # fmt: skip
    for name in db.scalars(
        select(SpeakerName).where(SpeakerName.conversation_id == conversation_id)
    ):
        if name.speaker_label in kept_labels or name.speaker_label == MIC_LABEL:
            stats["names_kept"] += 1
        else:
            db.delete(name)
            stats["names_removed"] += 1
    edits = [e for e in decided.edits if e.label in kept_labels]
    spans = {(s.source_segment_id, s.start_ms, s.end_ms): s for s in segments}
    corrections = [
        (c, spans.get((c.source_segment_id, c.start_ms, c.end_ms))) for c in decided.corrections
    ]
    stats["corrections_dropped"] = sum(1 for _, s in corrections if s is None)
    if not edits and not any(s is not None for _, s in corrections):
        return stats
    version = corrected_version(db, new_base)
    for e in edits:
        db.add(
            SpeakerEdit(
                transcript_id=version.id,
                conversation_id=conversation_id,
                kind=SpeakerEditKind(e.kind),
                speaker_label=e.label,
                details={**e.details, "carried_from": str(e.edit_id)},
                edited_by=e.edited_by,
            )
        )
        stats["edits_carried"] += 1
    for c, s in corrections:
        if s is None:
            continue
        db.add(
            SegmentCorrection(
                transcript_id=version.id,
                segment_id=s.id,
                conversation_id=conversation_id,
                before_text=c.before_text,
                text=c.text,
                edited_by=c.edited_by,
            )
        )
        stats["corrections_carried"] += 1
    return stats

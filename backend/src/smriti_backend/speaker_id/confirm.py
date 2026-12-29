"""Confirm speakers (plan 10.74): after each meeting its owner is asked who each speaker
is, one short clip per speaker. The answers are the speaker editor's own edits (name,
not enrolled, merge, unknown, mixed), so confirming an enrolled person teaches their
voiceprint through `learn_voice` and its held-out check. Times and counts only."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.conversations.clarity import unclear_lines
from smriti_backend.conversations.models import Conversation, TrackSource, TranscriptSegment
from smriti_backend.notifications.models import Notification
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.decision import overlapping
from smriti_backend.speaker_id.editor import editor_view
from smriti_backend.speaker_id.service import load_meeting

KIND = "speakers_to_confirm"
CLIPS = 3
CLIP_MS = 8000
MIN_CLIP_MS = 1500
# Matching runs again on older meetings after a model change: only a fresh meeting asks.
FRESH = timedelta(days=2)


class ClipOut(BaseModel):
    source: TrackSource
    start_ms: int
    end_ms: int


def clips(lines: Sequence[TranscriptSegment], avoid: set[uuid.UUID]) -> list[ClipOut]:
    """Up to CLIPS stretches of one speaker, the longest first and the next ones far from
    it in time, so that two people under one label can be heard. Unclear and overlapped
    lines are used only when the speaker has nothing better."""
    usable = [x for x in lines if x.source is not None and x.end_ms - x.start_ms >= MIN_CLIP_MS]
    pool = [x for x in usable if x.id not in avoid] or usable
    chosen: list[TranscriptSegment] = []
    while pool and len(chosen) < CLIPS:
        best = max(
            pool,
            key=lambda x: (
                min((abs(x.start_ms - c.start_ms) // 60_000 for c in chosen), default=0),
                min(x.end_ms - x.start_ms, CLIP_MS),
                -x.start_ms,
            ),
        )
        chosen.append(best)
        pool = [x for x in pool if x.id != best.id]
    out = []
    for x in chosen:
        start = max(x.start_ms, (x.start_ms + x.end_ms) // 2 - CLIP_MS // 2)
        out.append(
            ClipOut(source=x.source, start_ms=start, end_ms=min(x.end_ms, start + CLIP_MS))  # type: ignore[arg-type]
        )
    return out


def speaker_clips(
    db: Session, conversation: Conversation, settings: Settings
) -> dict[str, list[ClipOut]]:
    meeting = load_meeting(db, conversation)
    lines = {label: meeting.lines_of(label) for label in meeting.all_labels()}
    every = [x for own in lines.values() for x in own]
    avoid = set(unclear_lines(db, every, settings)) | overlapping(
        every, meeting.labels, lambda s: s.source
    )
    return {label: clips(own, avoid) for label, own in lines.items()}


def ask_owner(db: Session, conversation: Conversation, transcript_id: uuid.UUID) -> bool:
    """One notification per diarized version of a fresh meeting, only while a speaker
    still has no decision."""
    done = conversation.recording_completed_at
    if conversation.owner_id is None or done is None or datetime.now(UTC) - done > FRESH:
        return False
    asked = db.scalars(
        select(Notification.payload).where(
            Notification.conversation_id == conversation.id, Notification.kind == KIND
        )
    ).all()
    if any((p or {}).get("transcript_id") == str(transcript_id) for p in asked):
        return False
    waiting = [s for s in editor_view(db, conversation).speakers if s.state == "unconfirmed"]
    if not waiting:
        return False
    db.add(
        Notification(
            user_id=conversation.owner_id,
            kind=KIND,
            conversation_id=conversation.id,
            payload={
                "transcript_id": str(transcript_id),
                "speakers": len(waiting),
                "suggested": sum(1 for s in waiting if s.suggestion is not None),
            },
        )
    )
    return True

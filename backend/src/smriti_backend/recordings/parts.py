"""Which audio stands for a meeting's track (plan 10.22).

A recording with one part reads its uploaded tracks. A recording continued later
reads, per source, the joined timeline of all its parts (`track_audio`, built by the
worker before transcribing the new part); until that exists, the newest joined
audio there is, else the first part. Every reader of a meeting's audio (diarization,
voice matching, levels, playback, the Indic worker) goes through `current_audio`.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import TrackSource
from smriti_backend.recordings.models import AudioTrack, TrackAudio

JOINED_CONTENT_TYPE = "audio/wav"


@dataclass(frozen=True)
class AudioRef:
    # The uploaded track's id, or the joined audio's.
    id: uuid.UUID
    source: TrackSource
    storage_key: str
    content_type: str
    size_bytes: int
    sha256: str
    # How many parts it covers (1: an uploaded track).
    parts: int


def part_count(db: Session, conversation_id: uuid.UUID) -> int:
    """How many parts have audio (0: none yet)."""
    top = db.scalar(
        select(func.max(AudioTrack.part)).where(AudioTrack.conversation_id == conversation_id)
    )
    return 0 if top is None else int(top) + 1


def current_audio(db: Session, conversation_id: uuid.UUID) -> dict[TrackSource, AudioRef]:
    firsts = db.scalars(
        select(AudioTrack).where(
            AudioTrack.conversation_id == conversation_id, AudioTrack.part == 0
        )
    ).all()
    out = {
        t.source: AudioRef(t.id, t.source, t.storage_key, t.content_type, t.size_bytes, t.sha256, 1)
        for t in firsts
    }
    if part_count(db, conversation_id) <= 1:
        return out
    joined = db.scalars(
        select(TrackAudio)
        .where(TrackAudio.conversation_id == conversation_id)
        .order_by(TrackAudio.parts.desc())
    ).all()
    for j in joined:
        if j.source in out and out[j.source].parts >= j.parts:
            continue
        out[j.source] = AudioRef(
            j.id, j.source, j.storage_key, JOINED_CONTENT_TYPE, j.size_bytes, j.sha256, j.parts
        )
    return out

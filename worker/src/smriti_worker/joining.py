"""A recording continued later (plan 10.22): each source's parts joined into one
timeline.

Part p starts where the longest track of part p-1 ended, so mic and system stay
aligned; a source missing from a part, or shorter than the other one, is silence
there. The joined audio is derived (16 kHz mono WAV, `track_audio`); the uploaded
originals are never changed (rule 2). Built once per number of parts, then reused by
transcription (offsets), diarization, voice matching, levels and playback.
"""

import hashlib
import logging
import os
import tempfile
import uuid
import wave
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import TrackSource
from smriti_backend.recordings.models import AudioTrack, TrackAudio
from smriti_backend.storage import Storage
from smriti_worker.asr import SAMPLE_RATE, decode_stream

logger = logging.getLogger(__name__)

PER_MS = SAMPLE_RATE // 1000


@dataclass(frozen=True)
class Joined:
    parts: int
    # Where each part starts on the joined timeline (ms).
    offsets_ms: list[int]
    # The joined audio per source.
    keys: dict[TrackSource, str]


def _existing(db: Session, conversation_id: uuid.UUID, parts: int) -> list[TrackAudio]:
    return list(
        db.scalars(
            select(TrackAudio).where(
                TrackAudio.conversation_id == conversation_id, TrackAudio.parts == parts
            )
        )
    )


def _decode(storage: Storage, key: str) -> np.ndarray:
    with storage.open(key) as audio:
        chunks = list(decode_stream(audio))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def ensure_joined(
    sessions: sessionmaker[Session], storage: Storage, conversation_id: uuid.UUID, parts: int
) -> Joined:
    """The joined audio of parts 0..parts-1 (built now if it does not exist yet)."""
    with sessions() as db:
        rows = db.execute(
            select(AudioTrack.source, AudioTrack.part, AudioTrack.storage_key).where(
                AudioTrack.conversation_id == conversation_id, AudioTrack.part < parts
            )
        ).all()
        done = _existing(db, conversation_id, parts)
    sources = sorted({r.source for r in rows}, key=lambda s: s.value)
    if done and {d.source for d in done} >= set(sources):
        return Joined(parts, list(done[0].offsets_ms), {d.source: d.storage_key for d in done})

    keys = {r.source: {} for r in rows}
    for r in rows:
        keys[r.source][r.part] = r.storage_key
    # Closed and removed in the finally below.
    tmp = {s: tempfile.NamedTemporaryFile(suffix=".wav", delete=False) for s in sources}  # noqa: SIM115
    writers = {}
    for s, f in tmp.items():
        w = wave.open(f, "wb")  # noqa: SIM115 (closed after the last part)
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        writers[s] = w
    offsets: list[int] = []
    position = 0
    try:
        for part in range(parts):
            # One part at a time: memory holds one part of each source, not the meeting.
            pcm = {s: _decode(storage, keys[s][part]) if part in keys[s] else None for s in sources}
            length = max((len(x) for x in pcm.values() if x is not None), default=0)
            # Whole milliseconds, so offsets stay exact.
            length = -(-length // PER_MS) * PER_MS
            offsets.append(position // PER_MS)
            for s in sources:
                data = pcm[s] if pcm[s] is not None else np.zeros(0, dtype=np.int16)
                padded = np.zeros(length, dtype=np.int16)
                padded[: len(data)] = data[:length]
                writers[s].writeframes(padded.astype("<i2").tobytes())
            position += length
            del pcm
        for w in writers.values():
            w.close()
        saved: dict[TrackSource, tuple[str, int, str]] = {}
        for s, f in tmp.items():
            f.close()
            digest = hashlib.sha256()
            with open(f.name, "rb") as fh:
                while block := fh.read(1 << 20):
                    digest.update(block)
            name = f"joined-{s.value}-{parts}-{uuid.uuid4()}.wav"
            key = f"conversations/{conversation_id}/audio/{name}"
            with open(f.name, "rb") as fh:
                storage.save(key, fh)
            saved[s] = (key, os.path.getsize(f.name), digest.hexdigest())
    finally:
        for f in tmp.values():
            f.close()
            if os.path.exists(f.name):
                os.unlink(f.name)

    duration_ms = position // PER_MS
    with sessions.begin() as db:
        for s, (key, size, sha) in saved.items():
            db.execute(
                insert(TrackAudio)
                .values(
                    id=uuid.uuid4(),
                    conversation_id=conversation_id,
                    source=s,
                    parts=parts,
                    storage_key=key,
                    size_bytes=size,
                    sha256=sha,
                    duration_ms=duration_ms,
                    offsets_ms=offsets,
                )
                .on_conflict_do_nothing(constraint="uq_track_audio_parts")
            )
    with sessions() as db:
        done = _existing(db, conversation_id, parts)
    kept = {d.storage_key for d in done}
    for key, _, _ in saved.values():
        if key not in kept:  # another run joined them first
            storage.delete(key)
    logger.info(
        "conversation %s: %d parts joined (%d ms; parts start at %s ms)",
        conversation_id,
        parts,
        duration_ms,
        offsets,
    )
    return Joined(parts, list(done[0].offsets_ms), {d.source: d.storage_key for d in done})

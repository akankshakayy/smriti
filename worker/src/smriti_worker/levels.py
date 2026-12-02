"""The `measure_levels` stage (plan 10.21): how loud each line of a meeting's current
transcript version was, from the audio (`conversations.levels`). Queued by `diarize`
for every new current version, and by `OPS_RUN_STAGES` for older meetings. Numbers
only; lines already measured are skipped, so a retry does not duplicate anything."""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.levels import SegmentLevel
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import Storage
from smriti_worker.asr import decode_stream
from smriti_worker.loudness import SAMPLE_RATE, level_dbfs

logger = logging.getLogger(__name__)
STAGE = "measure_levels"


def measure_levels(
    conversation_id: uuid.UUID, sessions: sessionmaker[Session], storage: Storage
) -> int:
    import numpy as np

    with sessions() as db:
        segments = db.scalars(
            select(TranscriptSegment).where(
                TranscriptSegment.conversation_id == conversation_id,
                TranscriptSegment.transcript_id.in_(current_transcript_ids()),
            )
        ).all()
        done = set(
            db.scalars(
                select(SegmentLevel.segment_id).where(
                    SegmentLevel.segment_id.in_([s.id for s in segments])
                )
            )
        )
        todo = [(s.id, s.source, s.start_ms, s.end_ms) for s in segments if s.id not in done]
        tracks = {
            t.source: t.storage_key
            for t in db.scalars(
                select(AudioTrack).where(AudioTrack.conversation_id == conversation_id)
            )
        }
    if not todo:
        return 0
    rows = []
    per_ms = SAMPLE_RATE // 1000
    for source, key in tracks.items():
        wanted = [t for t in todo if t[1] == source]
        if not wanted:
            continue
        with storage.open(key) as audio:
            chunks = list(decode_stream(audio))
        pcm = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
        for seg_id, _, start, end in wanted:
            rows.append(
                SegmentLevel(
                    segment_id=seg_id,
                    conversation_id=conversation_id,
                    level_dbfs=level_dbfs(pcm[start * per_ms : end * per_ms]),
                )
            )
        del pcm
    with sessions.begin() as db:
        db.add_all(rows)
    logger.info("conversation %s: levels of %d line(s) measured", conversation_id, len(rows))
    return len(rows)

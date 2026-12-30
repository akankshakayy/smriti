"""Cutting a short excerpt of a meeting for the release check (plan 10.80). The sound goes
from the meeting's stored audio, in memory, into one sealed file in the meeting's folder."""

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import TrackSource
from smriti_backend.recordings.parts import current_audio
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_backend.test_excerpts.models import TestExcerpt
from smriti_backend.test_excerpts.service import Spec, past_retention, specs, store
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.candidates.base import decode_pcm
from smriti_worker.stages import PermanentError
from smriti_worker.turn_cuts import wav_bytes

logger = logging.getLogger(__name__)


def cut(
    payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage, settings: Settings
) -> None:
    spec = Spec(
        uuid.UUID(payload["conversation_id"]),
        int(payload["start_ms"]),
        int(payload["end_ms"]),
        str(payload["kind"]),
    )
    if spec not in specs(settings):
        return  # taken off the list meanwhile
    with sessions() as db:
        audio = current_audio(db, spec.conversation_id).get(TrackSource.MIC)
        if audio is None or past_retention(db, spec.conversation_id):
            return
        key = audio.storage_key
    per_ms = SAMPLE_RATE // 1000
    with storage.open(key) as f:
        piece = decode_pcm(f)[spec.start_ms * per_ms : spec.end_ms * per_ms]
    if len(piece) < (spec.end_ms - spec.start_ms) * per_ms * 0.9:
        raise PermanentError("the excerpt lies outside the recording")
    with sessions.begin() as db:
        done = db.scalar(
            select(TestExcerpt.id).where(
                TestExcerpt.conversation_id == spec.conversation_id,
                TestExcerpt.start_ms == spec.start_ms,
                TestExcerpt.end_ms == spec.end_ms,
            )
        )
        if done is None:
            store(db, storage, settings, spec, wav_bytes(piece).read())
    logger.info("TEST EXCERPT kept: %.1f s (%s)", len(piece) / SAMPLE_RATE, spec.kind)

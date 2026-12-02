"""The `ingest_transcription` stage (10.17): the Indic worker's result becomes the
meeting's new raw ASR version, exactly as a local provider's would (same writer,
metrics, audits; then `diarize`, which reuses the worker's speaker turns).

The result was stored by the app without the speaker embeddings (they were used for
voice matching in memory and dropped); it holds segments, turns, speaker scores and
numbers. It is deleted once the raw version holds it.
"""

import json
import logging
import time
import uuid
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs import JobQueue
from smriti_backend.remote_asr.service import PROVIDER
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_worker.asr import AsrResult, AsrSegment
from smriti_worker.transcribe import TranscriptionInputError, load_tracks, write_raw_version

logger = logging.getLogger(__name__)

# Numbers from the worker kept as columns of the transcription run.
RUN_COLUMNS = {"peak_memory_mb": float, "threads": int}


def _result(track: dict[str, Any]) -> AsrResult:
    return AsrResult(
        language=track.get("language"),
        language_probability=None,
        duration_ms=int(track["duration_ms"]),
        segments=[
            AsrSegment(
                start_ms=int(s["start_ms"]),
                end_ms=int(s["end_ms"]),
                text=str(s["text"]),
                language=track.get("language"),
                avg_logprob=None,
                no_speech_prob=None,
                window_token_limit_reached=bool(s.get("window_token_limit_reached")),
                replacement_chars_removed=int(s.get("replacement_chars_removed") or 0),
            )
            for s in track["segments"]
            if str(s["text"]).strip()
        ],
    )


def ingest_transcription(
    conversation_id: uuid.UUID,
    result_key: str,
    replaces: uuid.UUID | None,
    sessions: sessionmaker[Session],
    storage: Storage,
    queue: JobQueue,
    settings: Settings,
) -> uuid.UUID | None:
    if not storage.exists(result_key):
        logger.info("conversation %s: remote result already ingested", conversation_id)
        return None
    with storage.open(result_key) as f:
        data = json.loads(f.read())
    tracks = load_tracks(sessions, conversation_id, replaces)
    if tracks is None:
        logger.info("conversation %s: raw transcript already done", conversation_id)
        storage.delete(result_key)
        return None
    by_id = {str(t.id): t for t in tracks}
    results = []
    track_ms = []
    for t in data["tracks"]:
        track = by_id.get(str(t["track_id"]))
        if track is None:
            raise TranscriptionInputError(f"result names a track not in {conversation_id}")
        results.append((track, _result(t)))
        track_ms.append(int(t.get("recognition_ms") or 0))
    metrics = data.get("metrics") or {}
    total_seconds = float(metrics.get("total_seconds") or 0.0)
    transcript_id = write_raw_version(
        sessions,
        storage,
        queue,
        settings,
        conversation_id,
        replaces,
        results,
        track_ms,
        provider=PROVIDER,
        model=str(data.get("model") or PROVIDER),
        attempts=[{"provider": PROVIDER, "outcome": "used"}],
        recognition_ms=sum(track_ms),
        began=time.monotonic() - total_seconds,
        is_cloud=False,
        provider_output={
            "remote_job_id": data.get("job_id"),
            "diarization_model": data.get("diarization_model"),
            "embedding_model": data.get("embedding_model"),
            "turns": {t["source"]: t.get("turns") or [] for t in data["tracks"]},
            "speakers": {t["source"]: t.get("speakers") or [] for t in data["tracks"]},
            "speaker_scores": data.get("speaker_scores"),
            "metrics": metrics,
        },
        run_extra={
            name: kind(metrics[name])
            for name, kind in RUN_COLUMNS.items()
            if metrics.get(name) is not None
        },
    )
    storage.delete(result_key)
    return transcript_id

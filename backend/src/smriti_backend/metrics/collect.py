"""Collecting transcription numbers: the transcribe stage writes one TranscriptionRun
per raw version; `backfill_runs` fills older versions from their raw output."""

import json
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import Transcript, TranscriptKind
from smriti_backend.metrics.models import TranscriptionRun
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

# Only these attempt fields are kept: error messages can quote a provider's reply.
ATTEMPT_FIELDS = ("provider", "outcome", "reason")


class TrackResult(Protocol):
    duration_ms: int
    language: str | None
    language_probability: float | None
    billed_seconds: float | None


def _attempts(attempts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: a.get(k) for k in ATTEMPT_FIELDS if a.get(k) is not None} for a in attempts]


def _track(source: str, r: Mapping[str, Any], recognition_ms: int | None) -> dict[str, Any]:
    prob = r.get("language_probability")
    return {
        "source": source,
        "duration_ms": int(r.get("duration_ms") or 0),
        "language": r.get("language"),
        "language_probability": round(float(prob), 3) if prob is not None else None,
        "recognition_ms": recognition_ms,
        "billed_seconds": r.get("billed_seconds"),
    }


def _row(
    transcript_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    provider: str,
    model: str | None,
    fallback_reason: str | None,
    attempts: Iterable[Mapping[str, Any]],
    tracks: list[dict[str, Any]],
    recognition_ms: int | None,
    total_ms: int | None,
) -> TranscriptionRun:
    billed = [t["billed_seconds"] for t in tracks if t.get("billed_seconds") is not None]
    return TranscriptionRun(
        transcript_id=transcript_id,
        conversation_id=conversation_id,
        provider=provider,
        model=model,
        fallback_reason=fallback_reason,
        attempts=_attempts(attempts),
        audio_ms=sum(t["duration_ms"] for t in tracks),
        recognition_ms=recognition_ms,
        total_ms=total_ms,
        billed_seconds=float(sum(billed)) if billed else None,
        tracks=tracks,
    )


def run_metrics(
    transcript_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    provider: str,
    model: str | None,
    fallback_reason: str | None,
    attempts: Iterable[Mapping[str, Any]],
    tracks: Sequence[tuple[str, TrackResult, int]],
    recognition_ms: int,
    total_ms: int,
) -> TranscriptionRun:
    """The row for a version the transcribe stage just made. `tracks`: (source,
    the recognizer's result, milliseconds it took)."""
    return _row(
        transcript_id,
        conversation_id,
        provider=provider,
        model=model,
        fallback_reason=fallback_reason,
        attempts=attempts,
        tracks=[
            _track(
                source,
                {
                    "duration_ms": r.duration_ms,
                    "language": r.language,
                    "language_probability": r.language_probability,
                    "billed_seconds": r.billed_seconds,
                },
                ms,
            )
            for source, r, ms in tracks
        ],
        recognition_ms=recognition_ms,
        total_ms=total_ms,
    )


def from_raw_output(transcript: Transcript, raw: Mapping[str, Any]) -> TranscriptionRun:
    """The row for an older version, from its raw output (recognition time unknown)."""
    return _row(
        transcript.id,
        transcript.conversation_id,
        provider=transcript.provider or str(raw.get("provider") or "faster_whisper"),
        model=transcript.model or raw.get("model"),
        fallback_reason=transcript.fallback_reason,
        attempts=raw.get("attempts") or [],
        tracks=[_track(str(t.get("source")), t, None) for t in raw.get("tracks") or []],
        recognition_ms=None,
        total_ms=None,
    )


def backfill_runs(sessions: sessionmaker[Session], storage: Storage) -> int:
    """TranscriptionRun rows for raw versions made before they were collected."""
    stmt = (
        select(Transcript)
        .outerjoin(TranscriptionRun, TranscriptionRun.transcript_id == Transcript.id)
        .where(
            Transcript.kind == TranscriptKind.RAW_ASR,
            Transcript.raw_output_key.is_not(None),
            TranscriptionRun.transcript_id.is_(None),
        )
    )
    filled = 0
    with sessions() as db:
        transcripts = list(db.scalars(stmt))
    for transcript in transcripts:
        try:
            with storage.open(transcript.raw_output_key or "") as f:
                raw = json.loads(f.read())
        except (OSError, ValueError, FileNotFoundError):
            logger.warning("transcript %s: raw output unreadable; skipped", transcript.id)
            continue
        with sessions.begin() as db:
            if db.get(TranscriptionRun, transcript.id) is None:
                db.add(from_raw_output(transcript, raw))
                filled += 1
    return filled

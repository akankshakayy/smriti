"""New speaker versions (plan 10.58): queue another diarizer on the R730 host for a
meeting, take its turns back, and read the result with open-set voice matching.

Nothing here changes the meeting's current transcript version, its speakers, speaker
names or suggestions: the result lives in `speaker_versions` (numbers and user ids) and
a turns file in Storage, and the Speakers tab shows it beside "current"."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.recordings.parts import part_count
from smriti_backend.speaker_id.attendees import speaker_hint
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import Storage

DIARIZE_STAGE = "diarize_candidate"  # claimed by the R730 host (remote stage)
MATCH_STAGE = "match_candidate"  # the app's worker: open-set voice matching
PYANNOTE = "pyannote/speaker-diarization-community-1"
ACTIVE = ("queued", "separating", "matching")
MEASUREMENTS = ("voice_eval", "diar_eval")


def target_of(db: Session, conversation: Conversation) -> int | None:
    return conversation.expected_speakers or speaker_hint(db, conversation)


def request(
    db: Session,
    queue: JobQueue,
    conversation: Conversation,
    model: str = PYANNOTE,
    actor_id: uuid.UUID | None = None,
) -> tuple[SpeakerVersion | None, str]:
    """Queue a new speaker version (once: not while one is on its way)."""
    if part_count(db, conversation.id) > 1:
        return None, "recording has several parts (not supported yet)"
    busy = db.scalars(
        select(SpeakerVersion).where(
            SpeakerVersion.conversation_id == conversation.id,
            SpeakerVersion.model == model,
            SpeakerVersion.status.in_(ACTIVE),
        )
    ).first()
    if busy is not None:
        return busy, "already on its way"
    version = SpeakerVersion(
        conversation_id=conversation.id,
        model=model,
        status="queued",
        target_speakers=target_of(db, conversation),
        speakers=[],
        summary={},
    )
    db.add(version)
    db.flush()
    version.job_id = queue.enqueue(
        DIARIZE_STAGE,
        {
            "conversation_id": str(conversation.id),
            "version_id": str(version.id),
            "model": model,
            "num_speakers": version.target_speakers,
        },
        session=db,
    )
    record(
        db,
        actor_id=actor_id,
        action=AuditAction.CREATE,
        resource_type="speaker_version",
        resource_id=version.id,
        details={
            "conversation_id": str(conversation.id),
            "model": model,
            "target_speakers": version.target_speakers,
        },
    )
    return version, "queued"


def cancel_measurements(db: Session) -> int:
    """Stop the long voice / separation measurements so a speaker version the owner is
    waiting for is not held up behind them (they can be queued again)."""
    jobs = db.scalars(
        select(Job)
        .where(Job.stage.in_(MEASUREMENTS), Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]))
        .with_for_update()
    ).all()
    now = datetime.now(UTC)
    for job in jobs:
        job.transition(JobStatus.CANCELLED)
        job.finished_at = now
        job.lease_token = job.lease_expires_at = None
    return len(jobs)


def mark_separating(db: Session, job: Job) -> None:
    version = db.get(SpeakerVersion, uuid.UUID(job.payload["version_id"]))
    if version is not None and version.status == "queued":
        version.status = "separating"


def ingest(
    db: Session,
    storage: Storage,
    queue: JobQueue,
    job: Job,
    turns: dict[str, list[list[int]]],
    metrics: dict[str, Any],
) -> SpeakerVersion:
    """The host's turns ({source: [[start_ms, end_ms, speaker], ...]}): labelled
    "Voice 1..N" by first appearance across tracks, stored, and matching queued."""
    version = db.get(SpeakerVersion, uuid.UUID(job.payload["version_id"]), with_for_update=True)
    if version is None:
        raise LookupError("speaker version not found")
    order: dict[tuple[str, int], str] = {}
    flat = sorted(
        ((src, int(s), int(e), int(spk)) for src, rows in turns.items() for s, e, spk in rows),
        key=lambda t: (t[1], t[0]),
    )
    labelled = []
    for src, s, e, spk in flat:
        if e <= s:
            continue
        label = order.setdefault((src, spk), f"Voice {len(order) + 1}")
        labelled.append({"source": src, "start_ms": s, "end_ms": e, "label": label})
    key = f"conversations/{version.conversation_id}/speaker_versions/{version.id}.json"
    storage.save(
        key, json.dumps({"model": version.model, "turns": labelled}).encode(), overwrite=True
    )
    version.turns_key = key
    version.status = "matching"
    version.summary = {
        **(version.summary or {}),
        "separation": metrics,
        "voices_found": len(order),
        "turns": len(labelled),
    }
    queue.enqueue(
        MATCH_STAGE,
        {"conversation_id": str(version.conversation_id), "version_id": str(version.id)},
        session=db,
    )
    return version


def fail(db: Session, version_id: uuid.UUID, error: str) -> None:
    version = db.get(SpeakerVersion, version_id)
    if version is not None and version.status in ACTIVE:
        version.status = "failed"
        version.error = error[:200]
        version.finished_at = datetime.now(UTC)

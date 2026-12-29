"""New speaker versions (plan 10.58): queue another diarizer on the R730 host for a
meeting, take its turns back, and read the result with open-set voice matching.

Nothing here changes the meeting's current transcript version, its speakers, speaker
names or suggestions: the result lives in `speaker_versions` (numbers and user ids) and
a turns file in Storage, and the Speakers tab shows it beside "current"."""

from __future__ import annotations

import json
import logging
import statistics
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.recordings.parts import part_count
from smriti_backend.speaker_id.attendees import speaker_hint
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

DIARIZE_STAGE = "diarize_candidate"  # claimed by the R730 host (remote stage)
MATCH_STAGE = "match_candidate"  # the app's worker: open-set voice matching
PYANNOTE = "pyannote/speaker-diarization-community-1"
LIVE = "smriti/live-cam++"  # as live meetings are separated today (10.72)
BATCH = "smriti/batch"  # as uploads and Re-identify are (10.73)
STAGE_FOR = {PYANNOTE: DIARIZE_STAGE, LIVE: "separate_live", BATCH: "separate_batch"}
ACTIVE = ("queued", "separating", "matching")
MEASUREMENTS = ("voice_eval", "diar_eval")
DEFAULT_SPEED = 1.7  # hours of work per hour of audio, until a version was measured
JOINT = "joint"  # 10.66: the joint-naming method (`speaker_id.joint`)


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
        STAGE_FOR[model],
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


def timing(db: Session, version: SpeakerVersion) -> tuple[datetime | None, datetime | None]:
    """When this version's work started and about when the separation should end: the
    recording's length times the median speed of the organization's last versions."""
    job = db.get(Job, version.job_id) if version.job_id else None
    started = (job.first_started_at or job.started_at) if job else None
    if started is None or version.status != "separating":
        return started, None
    speeds = [
        float(rtf)
        for (summary,) in db.execute(
            select(SpeakerVersion.summary)
            .where(
                SpeakerVersion.organization_id == version.organization_id,
                SpeakerVersion.model == version.model,
                SpeakerVersion.status == "ready",
            )
            .order_by(SpeakerVersion.created_at.desc())
            .limit(10)
        )
        if (rtf := ((summary or {}).get("separation") or {}).get("rtf"))
    ]
    length_ms = db.scalar(
        select(func.max(TranscriptSegment.end_ms)).where(
            TranscriptSegment.conversation_id == version.conversation_id
        )
    )
    if not length_ms:
        return started, None
    speed = statistics.median(speeds) if speeds else DEFAULT_SPEED
    return started, started + timedelta(seconds=length_ms / 1000 * speed)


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


def is_joint(v: SpeakerVersion) -> bool:
    return ((v.summary or {}).get("method") or {}).get("name") == JOINT


def has_active(db: Session, conversation_id: uuid.UUID) -> bool:
    return (
        db.scalars(
            select(SpeakerVersion.id).where(
                SpeakerVersion.conversation_id == conversation_id,
                SpeakerVersion.status.in_(ACTIVE),
            )
        ).first()
        is not None
    )


def newest_ready_base(db: Session, conversation_id: uuid.UUID) -> SpeakerVersion | None:
    """The newest ready version made by a diarizer (not itself a joint version)."""
    for v in db.scalars(
        select(SpeakerVersion)
        .where(SpeakerVersion.conversation_id == conversation_id, SpeakerVersion.status == "ready")
        .order_by(SpeakerVersion.created_at.desc())
    ):
        if not is_joint(v):
            return v
    return None


def voice_model_of(v: SpeakerVersion) -> str | None:
    """The voice model a ready version was named with (None: before 10.73)."""
    return ((v.summary or {}).get("matching") or {}).get("voice_model")


def joint_of(db: Session, base: SpeakerVersion) -> SpeakerVersion | None:
    for v in db.scalars(
        select(SpeakerVersion).where(
            SpeakerVersion.conversation_id == base.conversation_id,
            SpeakerVersion.status != "failed",
        )
    ):
        if not is_joint(v) or (v.summary or {}).get("base_version") != str(base.id):
            continue
        # One named with another voice model than its base is out of date (10.73).
        if v.status != "ready" or voice_model_of(v) == voice_model_of(base):
            return v
    return None


def request_joint(db: Session, queue: JobQueue, base: SpeakerVersion) -> SpeakerVersion:
    """10.66: a joint version made from a ready base version's turns (read, never moved:
    the joint version writes its own turns file)."""
    existing = joint_of(db, base)
    if existing is not None:
        return existing
    version = SpeakerVersion(
        conversation_id=base.conversation_id,
        model=base.model,
        status="matching",
        target_speakers=base.target_speakers,
        turns_key=base.turns_key,
        speakers=[],
        summary={
            "method": {"name": JOINT},
            "base_version": str(base.id),
            "separation": (base.summary or {}).get("separation", {}),
        },
    )
    db.add(version)
    db.flush()
    version.job_id = queue.enqueue(
        MATCH_STAGE,
        {
            "conversation_id": str(base.conversation_id),
            "version_id": str(version.id),
            "joint": True,
        },
        session=db,
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="speaker_version",
        resource_id=version.id,
        details={"conversation_id": str(base.conversation_id), "method": JOINT},
    )
    return version


def rematch_outdated(
    db: Session, queue: JobQueue, conversation_id: uuid.UUID, voice_model: str
) -> int:
    """10.73: the meeting's diarizer versions named with another voice model are matched
    again with the current voiceprints (same turns; a new joint version follows)."""
    count = 0
    for v in db.scalars(
        select(SpeakerVersion).where(
            SpeakerVersion.conversation_id == conversation_id, SpeakerVersion.status == "ready"
        )
    ).all():
        if is_joint(v) or (v.summary or {}).get("method") or voice_model_of(v) == voice_model:
            continue
        v.status = "matching"
        queue.enqueue(
            MATCH_STAGE,
            {"conversation_id": str(conversation_id), "version_id": str(v.id)},
            session=db,
        )
        count += 1
    return count


def _not_scored(why: str) -> bool:
    logger.info("KEY SCORE not queued: %s", why)
    return False


def score_version(db: Session, queue: JobQueue, version_id: uuid.UUID) -> bool:
    """10.70: score the meeting's speakers and speaker versions on its answer key once a
    version is ready, when the key has a fully labelled stretch and this version has no
    score for the newest key yet. The key itself is only read."""
    from smriti_backend.answer_key.models import AnswerKeyScore
    from smriti_backend.answer_key.service import latest

    version = db.get(SpeakerVersion, version_id)
    if version is None or version.status != "ready":
        return _not_scored("version not ready")
    key = latest(db, version.conversation_id)
    if key is None or not key.labelled:
        return _not_scored("no labelled stretch")
    scored = db.scalars(
        select(AnswerKeyScore.result).where(
            AnswerKeyScore.conversation_id == version.conversation_id,
            AnswerKeyScore.key_number == key.number,
            AnswerKeyScore.kind == "speaker_version",
        )
    )
    if any(
        r.get("version_id") == str(version.id)
        and "separation" in r
        and r.get("voice_model") == voice_model_of(version)
        for r in scored
    ):
        return _not_scored("already scored")
    waiting = db.scalars(
        select(Job.id).where(
            Job.stage == "key_eval",
            Job.conversation_id == version.conversation_id,
            Job.status == JobStatus.PENDING,
        )
    ).first()
    if waiting is not None:
        return _not_scored("a score is already waiting")
    queue.enqueue(
        "key_eval",
        {"conversation_id": str(version.conversation_id), "key_number": key.number},
        session=db,
    )
    return True

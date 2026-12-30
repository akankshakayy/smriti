"""Voice enrollment and voice matching checks at start-up (10.40, 10.41, 10.42).

No shell reaches the deployed containers, so these run at start-up and write
**numbers only** to the log (no names, titles, meeting text or audio; meeting and user
ids stay in the database and the audit log):

- `VOICE ENROLLMENT REPORT {...}`: since enrollment went live, enrollments that failed
  as too short (from `voice_enrollment_events`), people who never got an accepted
  voiceprint, and what the too-short recordings looked like (speech seconds, upload
  sizes) so the long-recording bug (10.41) can be checked.
- `send_rerecord_notice` (OPS_VOICE_RERECORD_NOTICE): once, after the fix is live, one
  in-app notification to each person who tried and never got an accepted voiceprint
  (not to anyone who deleted theirs), audited.
- `VOICE MATCHING REPORT {...}` (OPS_RERUN_VOICE_MATCHING_SINCE): the operator
  organization's enrolled people, meetings since that day that had matching run, their
  speakers, suggestions, unknowns by reason, suggestions confirmed vs rejected and the
  current threshold; before and after 10.40.
- `rerun_matching` (10.40): once per day given, `identify_speakers` for every one of
  those meetings with a diarized transcript, with the current rules.
- `MEETING SPEAKERS {...}` (OPS_REIDENTIFY_MEETING, a meeting title): its speakers,
  saved speaker count and whether Re-identify ran since it was saved; if not, Re-identify
  with the saved count (a target, never a cap), voice matching follows; before and after.
"""

import hashlib
import json
import logging
import statistics
import time
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.config import operator
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.calibration import current_threshold
from smriti_backend.speaker_id.labels import effective_labels
from smriti_backend.speaker_id.matching import ORGANIZATION, threshold_for
from smriti_backend.speaker_id.models import (
    SpeakerMatchResult,
    SpeakerSuggestion,
    VoiceEnrollment,
    VoiceEnrollmentEvent,
    VoiceEventKind,
    VoiceProfile,
    VoiceQuality,
)

logger = logging.getLogger(__name__)

NOTICE_KIND = "voice_rerecord_request"
NOTICE_TEXT = (
    "We fixed a problem with long voice recordings. Please record your voice again on My voice."
)
NOTICE_RESOURCE = "ops_voice_rerecord_notice"
RERUN_RESOURCE = "ops_rerun_voice_matching"
REIDENTIFY_RESOURCE = "ops_reidentify_meeting"
ACCEPTED_KINDS = (
    VoiceEventKind.ENROLLED.value,
    VoiceEventKind.RE_RECORDED.value,
    VoiceEventKind.DEVICE_ADDED.value,
)
TRIED_KINDS = (*ACCEPTED_KINDS, VoiceEventKind.NEEDS_RE_RECORDING.value)
TERMINAL = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


def _done(db: Session, resource: str, digest: str) -> bool:
    return (
        db.scalar(
            select(AuditLog.id).where(
                AuditLog.resource_type == resource,
                cast(AuditLog.details["request"].astext, String) == digest,
            )
        )
        is not None
    )


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


# --- 10.41: enrollments -----------------------------------------------------------------


@dataclass
class EnrollmentFacts:
    tried: set[uuid.UUID] = field(default_factory=set)
    accepted: set[uuid.UUID] = field(default_factory=set)
    too_short: set[uuid.UUID] = field(default_factory=set)
    deleted: set[uuid.UUID] = field(default_factory=set)


def _facts(db: Session, organization_id: uuid.UUID | None = None) -> EnrollmentFacts:
    stmt = select(
        VoiceEnrollmentEvent.user_id, VoiceEnrollmentEvent.kind, VoiceEnrollmentEvent.quality
    )
    if organization_id is not None:
        stmt = stmt.where(VoiceEnrollmentEvent.organization_id == organization_id)
    f = EnrollmentFacts()
    for user_id, kind, quality in db.execute(stmt):
        if kind in TRIED_KINDS:
            f.tried.add(user_id)
        if kind in ACCEPTED_KINDS and quality in (None, VoiceQuality.ACCEPTED.value):
            f.accepted.add(user_id)
        if kind == VoiceEventKind.NEEDS_RE_RECORDING.value and quality == "too_short":
            f.too_short.add(user_id)
        if kind == VoiceEventKind.DELETED.value:
            f.deleted.add(user_id)
    return f


def rerecord_recipients(db: Session) -> list[uuid.UUID]:
    """Active people who tried to enroll and never got an accepted voiceprint, have
    none now and never deleted one."""
    f = _facts(db)
    with_print = set(db.scalars(select(VoiceProfile.user_id)))
    active = set(db.scalars(select(User.id).where(User.is_active.is_(True))))
    wanted = (f.tried - f.accepted - f.deleted - with_print) & active
    return sorted(wanted, key=str)


def enrollment_report(db: Session, organization_id: uuid.UUID, settings: Settings) -> dict:
    """Numbers only (10.41)."""
    zone = ZoneInfo(settings.local_timezone)
    first = db.scalar(
        select(func.min(VoiceEnrollmentEvent.created_at)).where(
            VoiceEnrollmentEvent.organization_id == organization_id
        )
    )
    failed = Counter(
        q or "unknown"
        for q in db.scalars(
            select(VoiceEnrollmentEvent.quality).where(
                VoiceEnrollmentEvent.organization_id == organization_id,
                VoiceEnrollmentEvent.kind == VoiceEventKind.NEEDS_RE_RECORDING.value,
            )
        )
    )
    accepted_events = db.scalar(
        select(func.count()).where(
            VoiceEnrollmentEvent.organization_id == organization_id,
            VoiceEnrollmentEvent.kind.in_(ACCEPTED_KINDS),
        )
    )
    f = _facts(db, organization_id)
    with_print = set(
        db.scalars(
            select(VoiceProfile.user_id)
            .join(User, User.id == VoiceProfile.user_id)
            .where(User.organization_id == organization_id, User.is_active.is_(True))
        )
    )
    # What the too-short recordings looked like: speech heard, and the upload size
    # (from the upload's audit entry), so a long recording cut short can be spotted.
    short_rows = list(
        db.execute(
            select(VoiceEnrollment.id, VoiceEnrollment.seconds, VoiceEnrollment.content_type)
            .join(User, User.id == VoiceEnrollment.user_id)
            .where(
                User.organization_id == organization_id,
                VoiceEnrollment.quality == VoiceQuality.TOO_SHORT.value,
            )
        )
    )
    ids = {str(r.id) for r in short_rows}
    sizes: list[float] = []
    if ids:
        for details in db.scalars(
            select(AuditLog.details).where(
                AuditLog.resource_type == "voice_profile",
                cast(AuditLog.details["enrollment_id"].astext, String).in_(ids),
            )
        ):
            if isinstance(details, dict) and details.get("bytes"):
                sizes.append(float(details["bytes"]) / 1000)
    speech = [float(r.seconds) for r in short_rows if r.seconds is not None]
    return {
        "live_since": first.astimezone(zone).date().isoformat() if first else None,
        "failed_too_short": failed.get("too_short", 0),
        "failed_by_quality": dict(sorted(failed.items())),
        "accepted_enrollments": int(accepted_events or 0),
        "people_tried": len(f.tried),
        "people_with_too_short": len(f.too_short),
        "people_too_short_then_accepted": len(f.too_short & f.accepted),
        "people_never_accepted": len(f.tried - f.accepted),
        "people_deleted": len(f.deleted),
        "people_with_voiceprint_now": len(with_print),
        "too_short_speech_seconds": {
            "n": len(speech),
            "median": _median(speech),
            "max": max(speech) if speech else None,
            "under_26": sum(1 for s in speech if s < 26),
        },
        "too_short_upload_kb": {
            "n": len(sizes),
            "median": _median(sizes),
            "max": round(max(sizes), 1) if sizes else None,
        },
        "too_short_content_types": dict(Counter(r.content_type for r in short_rows)),
    }


def send_rerecord_notice(db: Session) -> dict:
    """Once (audited): the re-record notice to every recipient, once per person."""
    digest = _digest({"notice": NOTICE_KIND, "text": NOTICE_TEXT})
    if _done(db, NOTICE_RESOURCE, digest):
        return {"status": "already done"}
    people = rerecord_recipients(db)
    had = set(db.scalars(select(Notification.user_id).where(Notification.kind == NOTICE_KIND)))
    sent = [p for p in people if p not in had]
    for person in sent:
        db.add(Notification(user_id=person, kind=NOTICE_KIND, payload={"message": NOTICE_TEXT}))
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type=NOTICE_RESOURCE,
        details={"request": digest, "sent": len(sent), "user_ids": [str(p) for p in sent]},
    )
    return {"status": "sent", "recipients": len(people), "sent": len(sent)}


# --- 10.40 / 10.42: voice matching -------------------------------------------------------


def _day_start(day: date, settings: Settings) -> datetime:
    return datetime.combine(day, dtime(0), ZoneInfo(settings.local_timezone))


def meetings_since(db: Session, organization_id: uuid.UUID, day: date, settings: Settings) -> list:
    return list(
        db.scalars(
            select(Conversation.id)
            .where(
                Conversation.organization_id == organization_id,
                Conversation.created_at >= _day_start(day, settings),
            )
            .order_by(Conversation.created_at)
        )
    )


def _newest_runs(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list]:
    rows = list(
        db.scalars(
            select(SpeakerMatchResult)
            .where(SpeakerMatchResult.conversation_id.in_(list(ids)))
            .order_by(SpeakerMatchResult.created_at)
        )
    )
    newest: dict[uuid.UUID, uuid.UUID] = {}
    for r in rows:
        newest[r.conversation_id] = r.run_id  # the last one wins
    out: dict[uuid.UUID, list] = {}
    for r in rows:
        if newest[r.conversation_id] == r.run_id:
            out.setdefault(r.conversation_id, []).append(r)
    return out


def _reason(r: SpeakerMatchResult) -> str:
    if r.outcome == "suggested":
        return "suggested"
    if r.reason == "not_enrolled":
        # Nobody enrolled to compare with, or nobody's voice close enough.
        return "not_enrolled_no_candidates" if not r.candidates else "not_enrolled_below_threshold"
    return r.reason or "unknown"


def matching_report(db: Session, organization_id: uuid.UUID, day: date, settings: Settings) -> dict:
    """Numbers only (10.42)."""
    ids = meetings_since(db, organization_id, day, settings)
    runs = _newest_runs(db, ids)
    results = [r for rows in runs.values() for r in rows]
    outcomes = Counter(_reason(r) for r in results)
    suggestions = list(
        db.execute(
            select(SpeakerSuggestion.status, SpeakerSuggestion.outcome).where(
                SpeakerSuggestion.conversation_id.in_(ids)
            )
        )
    )
    status = Counter(str(s.status) for s in suggestions)
    outcome = Counter(str(s.outcome) for s in suggestions if s.outcome is not None)
    enrolled = db.scalar(
        select(func.count(VoiceProfile.user_id))
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == organization_id, User.is_active.is_(True))
    )
    base = current_threshold(db, organization_id, settings)
    clean = [float(r.clean_seconds or 0) for r in results]
    return {
        "since": day.isoformat(),
        "enrolled_accepted": int(enrolled or 0),
        "meetings_since": len(ids),
        "meetings_matched": len(runs),
        "speakers": len(results),
        "suggested": outcomes.get("suggested", 0),
        "unknown_by_reason": {k: v for k, v in sorted(outcomes.items()) if k != "suggested"},
        "scope": dict(Counter(r.scope for r in results)),
        "clean_seconds_median": _median(clean),
        "suggestions_all_runs": dict(sorted(status.items())),
        "confirmed": status.get("accepted", 0),
        "rejected": status.get("rejected", 0),
        "outcome": dict(sorted(outcome.items())),
        "threshold": round(base, 3),
        "threshold_no_attendees": round(threshold_for(ORGANIZATION, settings, base), 3),
        "margin": settings.speaker_match_margin,
        "min_speech_seconds": settings.speaker_match_min_speech,
        "calibrated": base != settings.speaker_match_threshold,
    }


def rerun_matching(
    db: Session,
    queue: JobQueue,
    organization_id: uuid.UUID,
    day: date,
    settings: Settings,
    skip: Iterable[uuid.UUID] = (),
) -> dict:
    """10.40: once per day given (audited), `identify_speakers` with the current rules
    for every meeting since `day` that has a diarized transcript; a meeting whose
    labelling is already queued or running (it is matched then anyway) is skipped."""
    digest = _digest(
        {
            "since": day.isoformat(),
            "organization": str(organization_id),
            "voice_model": settings.voice_model_name,  # 10.73: once per model
        }
    )
    if _done(db, RERUN_RESOURCE, digest):
        return {"status": "already done", "jobs": []}
    ids = meetings_since(db, organization_id, day, settings)
    diarized = set(
        db.scalars(
            select(Transcript.conversation_id).where(
                Transcript.conversation_id.in_(ids), Transcript.kind == TranscriptKind.DIARIZED
            )
        )
    )
    busy = set(
        db.scalars(
            select(Job.conversation_id).where(
                Job.conversation_id.in_(ids),
                Job.stage.in_(["diarize", "identify_speakers"]),
                Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            )
        )
    )
    left_out = set(skip)
    jobs = []
    for cid in ids:
        if cid in diarized and cid not in busy and cid not in left_out:
            jobs.append(
                queue.enqueue("identify_speakers", {"conversation_id": str(cid)}, session=db)
            )
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type=RERUN_RESOURCE,
        details={
            "request": digest,
            "since": day.isoformat(),
            "meetings": len(ids),
            "queued": len(jobs),
            "jobs": [str(j) for j in jobs],
        },
    )
    return {
        "status": "queued",
        "meetings_since": len(ids),
        "without_diarized_transcript": len(set(ids) - diarized),
        "already_running": len(busy),
        "left_out": len(left_out & set(ids)),
        "jobs": jobs,
    }


# --- 10.42: one meeting's speakers ---------------------------------------------------------


def find_meeting(db: Session, organization_id: uuid.UUID, title: str) -> list[uuid.UUID]:
    """By title, or by conversation id."""
    try:
        wanted = uuid.UUID(title.strip())
    except ValueError:
        pass
    else:
        return list(
            db.scalars(
                select(Conversation.id).where(
                    Conversation.organization_id == organization_id, Conversation.id == wanted
                )
            )
        )
    return list(
        db.scalars(
            select(Conversation.id).where(
                Conversation.organization_id == organization_id,
                func.trim(Conversation.title) == title.strip(),
            )
        )
    )


def _count_set_at(db: Session, cid: uuid.UUID) -> datetime | None:
    return db.scalar(
        select(func.max(AuditLog.occurred_at)).where(
            AuditLog.resource_type == "expected_speakers",
            AuditLog.resource_id == str(cid),
        )
    )


def _reidentify_jobs(db: Session, cid: uuid.UUID, after: datetime | None) -> list[Job]:
    stmt = select(Job).where(
        Job.conversation_id == cid,
        Job.stage == "diarize",
        Job.payload.has_key("reidentify"),
    )
    if after is not None:
        stmt = stmt.where(Job.created_at >= after)
    return list(db.scalars(stmt.order_by(Job.created_at)))


def meeting_speakers(db: Session, cid: uuid.UUID) -> dict:
    """Numbers only: the current transcript's speakers, lines and clean speech per
    speaker (from the newest matching run on it), suggestions, reasons."""
    conversation = db.get(Conversation, cid)
    assert conversation is not None
    current = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == cid, Transcript.id.in_(current_transcript_ids())
        )
    ).first()
    set_at = _count_set_at(db, cid)
    redone = _reidentify_jobs(db, cid, set_at)
    out: dict[str, Any] = {
        "expected_speakers": conversation.expected_speakers,
        "count_saved_at": set_at.astimezone(UTC).isoformat(timespec="minutes") if set_at else None,
        "reidentify_since_saved": [
            {
                "num_speakers": (j.payload.get("reidentify") or {}).get("num_speakers"),
                "status": j.status.value,
            }
            for j in redone
        ],
        "transcript": current.kind.value if current else None,
        "speakers_requested": current.speakers_requested if current else None,
    }
    if current is None:
        return out
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == current.id))
    )
    labels = effective_labels(db, segments)
    lines = Counter(lb for lb in labels.values() if lb)
    runs = list(
        db.scalars(
            select(SpeakerMatchResult)
            .where(
                SpeakerMatchResult.conversation_id == cid,
                SpeakerMatchResult.transcript_id == current.id,
            )
            .order_by(SpeakerMatchResult.created_at)
        )
    )
    newest = runs[-1].run_id if runs else None
    match = {r.speaker_label: r for r in runs if r.run_id == newest}
    pending = db.scalar(
        select(func.count()).where(
            SpeakerSuggestion.conversation_id == cid,
            SpeakerSuggestion.transcript_id == current.id,
            SpeakerSuggestion.status == "pending",
        )
    )

    def order(label: str) -> tuple[int, str]:
        tail = label.rsplit(" ", 1)[-1]
        return (int(tail) if tail.isdigit() else -1, label)

    speakers = []
    for label in sorted(lines, key=order):
        m = match.get(label)
        speakers.append(
            {
                "label": label,  # anonymous ("Speaker 3", "Me"), never a name
                "lines": lines[label],
                "total_seconds": m.total_seconds if m else None,
                "clean_seconds": m.clean_seconds if m else None,
                "outcome": _reason(m) if m else "not_matched",
                "best_score": round(m.best_score, 3) if m and m.best_score is not None else None,
            }
        )
    out.update(
        {
            "speakers_found": len(lines),
            "matching_runs": len({r.run_id for r in runs}),
            "suggested": sum(1 for m in match.values() if m.outcome == "suggested"),
            "pending_suggestions": int(pending or 0),
            "unknown_by_reason": dict(
                Counter(_reason(m) for m in match.values() if m.outcome != "suggested")
            ),
            "per_speaker": speakers,
        }
    )
    return out


def reidentify_with_saved_count(db: Session, queue: JobQueue, cid: uuid.UUID) -> dict:
    """Re-identify with the meeting's saved speaker count (a target, never a cap), once
    per meeting and count (audited), only when it has not run since the count was saved
    and nothing is transcribing or labelling the meeting."""
    conversation = db.get(Conversation, cid)
    assert conversation is not None
    n = conversation.expected_speakers
    if not n:
        return {"status": "no speaker count saved: nothing done"}
    if _reidentify_jobs(db, cid, _count_set_at(db, cid)):
        return {"status": "re-identify already ran since the count was saved: nothing done"}
    digest = _digest({"conversation": str(cid), "num_speakers": n})
    if _done(db, REIDENTIFY_RESOURCE, digest):
        return {"status": "already done"}
    busy = db.scalar(
        select(Job.id).where(
            Job.conversation_id == cid,
            Job.stage.in_(["transcribe", "transcribe_indic", "ingest_transcription", "diarize"]),
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    )
    if busy is not None:
        return {"status": "transcription or speaker labelling is running: nothing done"}
    job_id = queue.enqueue(
        "diarize",
        {
            "conversation_id": str(cid),
            "reidentify": {
                "num_speakers": n,
                "requested_at": datetime.now(UTC).isoformat(),
                "actor_id": None,
            },
        },
        session=db,
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.EDIT,
        resource_type=REIDENTIFY_RESOURCE,
        resource_id=cid,
        details={"request": digest, "num_speakers": n, "job_id": str(job_id)},
    )
    return {"status": "queued", "num_speakers": n, "job": job_id}


# --- 10.43: the answer key of labelled meetings ----------------------------------------------


def answer_key_report(db: Session, organization_id: uuid.UUID, title: str, index: int) -> dict:
    """Numbers only (the title is not logged: `meeting` is its position in the list)."""
    from smriti_backend.speaker_id.answer_key import meeting_key

    found = find_meeting(db, organization_id, title)
    if len(found) != 1:
        return {"meeting": index, "matches": len(found)}
    key = meeting_key(db, found[0])
    if key is None:
        return {"meeting": index, "matches": 1, "transcript": False}
    return {"meeting": index, "matches": 1, **key.counts()}


def queue_voice_eval(db: Session, queue: JobQueue) -> dict:
    """10.43-10.46: the open-set voice matching eval, unless one is waiting or running
    (so every release measures the labels as they are then)."""
    busy = db.scalar(
        select(func.count()).where(
            Job.stage == "voice_eval", Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING])
        )
    )
    if busy:
        return {"status": "already queued"}
    job = queue.enqueue("voice_eval", {}, session=db)
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="voice_eval",
        details={"job": str(job)},
    )
    return {"status": "queued"}


def queue_diar_eval(db: Session, queue: JobQueue, org: uuid.UUID, title: str) -> dict:
    """10.49-10.50: speaker separation of the meeting with this title measured against
    its corrected lines, once per release (unless one is waiting or running for it)."""
    found = find_meeting(db, org, title)
    if len(found) != 1:
        return {"matches": len(found)}
    busy = db.scalar(
        select(func.count()).where(
            Job.stage == "diar_eval",
            Job.conversation_id == found[0],
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    )
    if busy:
        return {"status": "already queued"}
    job = queue.enqueue("diar_eval", {"conversation_id": str(found[0])}, session=db)
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="diar_eval",
        resource_id=found[0],
        details={"job": str(job)},
    )
    return {"status": "queued"}


def queue_speaker_version(db: Session, queue: JobQueue, org: uuid.UUID, title: str) -> dict:
    """10.58: a new speaker version (pyannote community-1 on the R730 host, open-set
    voice matching) for the meeting with this title, once per meeting; the long
    measurements are stopped so it is not held up behind them."""
    from smriti_backend.speaker_versions import service as speaker_versions
    from smriti_backend.speaker_versions.models import SpeakerVersion

    # "<title or id>@live": separated as live meetings are today (10.72); "@batch": as
    # uploads and Re-identify are (10.73).
    title, _, how = title.partition("@")
    model = {"live": speaker_versions.LIVE, "batch": speaker_versions.BATCH}.get(
        how, speaker_versions.PYANNOTE
    )
    found = find_meeting(db, org, title)
    if len(found) != 1:
        return {"matches": len(found)}
    done = db.scalar(
        select(func.count()).where(
            SpeakerVersion.conversation_id == found[0],
            SpeakerVersion.model == model,
            SpeakerVersion.status == "ready",
        )
    )
    if done:
        return {"status": "already made"}
    stopped = speaker_versions.cancel_measurements(db)
    conversation = db.get(Conversation, found[0])
    assert conversation is not None
    version, state = speaker_versions.request(db, queue, conversation, model=model)
    return {
        "model": model,
        "status": state,
        "target_speakers": version.target_speakers if version else None,
        "measurements_stopped": stopped,
    }


TEST_SET_RESOURCE = "ops_separation_test_set"


def queue_test_set(db: Session, queue: JobQueue, org: uuid.UUID, label: str) -> dict:
    """10.76: the fixed test set, once per label and answer keys (so again after a change
    of the separation, and again when more blocks were labelled)."""
    keys = [
        [s["meeting"], s["with_stretch"][0]]
        for s in key_states(db, org)
        if s["with_stretch"] and s["with_stretch"][0] == s["newest"]
    ]
    if not keys:
        return {"status": "nothing labelled", "meetings": 0}
    digest = _digest([label, sorted(keys)])
    if _done(db, TEST_SET_RESOURCE, digest):
        return {"status": "already run", "meetings": len(keys)}
    queue.enqueue("separation_set", {"meetings": sorted(m for m, _ in keys)}, session=db)
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type=TEST_SET_RESOURCE,
        details={"request": digest, "meetings": len(keys)},
    )
    return {"status": "queued", "meetings": len(keys)}


def last_test_set(db: Session) -> list[dict]:
    """The newest stored test-set result, one row per method and meeting (numbers only):
    logged at every start, as the log of the run itself is gone within an hour."""
    from smriti_backend.metrics.models import EvalRun

    newest = db.scalars(
        select(EvalRun)
        .where(EvalRun.suite == "separation-test-set")
        .order_by(EvalRun.run_at.desc())
        .limit(1)
    ).first()
    if newest is None:
        return []
    shown = ("wrong", "missed", "false", "confusion", "people", "speakers", "holding_two",
             "voices_named", "voices_wrong", "named_seconds", "wrong_seconds")  # fmt: skip
    return [
        {
            "run_at": newest.run_at.isoformat(timespec="seconds"),
            "method": s["method"],
            "meeting": s["meeting"],
            "seconds": s["seconds"],
            **{x: s[x] for x in shown},
            "blocks": [
                {"from_minute": b["from_minute"], "held_out": b["held_out"],
                 **{x: b[x] for x in shown}}
                for b in s["blocks"]
            ],
        }
        for s in newest.samples
    ]  # fmt: skip


REBUILD_RESOURCE = "ops_rebuild_voiceprints"


def queue_rebuild(db: Session, queue: JobQueue, org: uuid.UUID, settings: Settings) -> dict:
    """10.73: voiceprints of the current voice model for everyone enrolled, from speech
    people already labelled: confirmed names first (a meeting with a labelled answer key
    is left to its key), then the answer keys. Once per voice model; each step has its
    held-out check. Nobody is asked to record; old voiceprints stay stored, unused."""
    from smriti_backend.answer_key.models import AnswerKeyVersion
    from smriti_backend.conversations.models import SpeakerName
    from smriti_backend.speaker_id.service import LEARN_STAGE, MIC_LABEL

    model = settings.voice_model_name
    digest = _digest({"organization": str(org), "voice_model": model})
    if _done(db, REBUILD_RESOURCE, digest):
        return {"status": "already done", **coverage(db, org, model)}
    keys: dict[uuid.UUID, AnswerKeyVersion] = {}
    for k in db.scalars(
        select(AnswerKeyVersion)
        .join(Conversation, Conversation.id == AnswerKeyVersion.conversation_id)
        .where(Conversation.organization_id == org)
        .order_by(AnswerKeyVersion.number)
    ):
        keys[k.conversation_id] = k  # the newest wins
    keys = {c: k for c, k in keys.items() if k.labelled}
    names = db.scalars(
        select(SpeakerName)
        .join(VoiceProfile, VoiceProfile.user_id == SpeakerName.user_id)
        .join(Conversation, Conversation.id == SpeakerName.conversation_id)
        .where(Conversation.organization_id == org, SpeakerName.speaker_label != MIC_LABEL)
        .order_by(Conversation.created_at, SpeakerName.speaker_label)
    ).all()
    taught = 0
    for n in names:
        if n.conversation_id in keys:
            continue
        queue.enqueue(
            LEARN_STAGE,
            {
                "conversation_id": str(n.conversation_id),
                "speaker_label": n.speaker_label,
                "user_id": str(n.user_id),
                "taught_by": str(n.set_by) if n.set_by else None,
            },
            session=db,
        )
        taught += 1
    for cid, k in keys.items():
        queue.enqueue(
            "learn_from_key", {"conversation_id": str(cid), "key_number": k.number}, session=db
        )
    out = {
        "status": "queued",
        "voice_model": model,
        "confirmed_names": taught,
        "answer_keys": len(keys),
        "meetings": len({n.conversation_id for n in names} | set(keys)),
    }
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type=REBUILD_RESOURCE,
        details={"request": digest, **out},
    )
    return {**out, **coverage(db, org, model)}


def key_states(db: Session, org: uuid.UUID) -> list[dict]:
    """Each answer key's newest version and its newest one with a fully labelled stretch
    (only that is scored and taught): numbers and labelled seconds."""
    from smriti_backend.answer_key.models import AnswerKeyVersion

    out: dict[uuid.UUID, dict] = {}
    for cid, number, labelled in db.execute(
        select(AnswerKeyVersion.conversation_id, AnswerKeyVersion.number, AnswerKeyVersion.labelled)
        .join(Conversation, Conversation.id == AnswerKeyVersion.conversation_id)
        .where(Conversation.organization_id == org)
        .order_by(AnswerKeyVersion.number)
    ):
        seconds = round(sum(e - s for s, e in labelled) / 1000)
        row = out.setdefault(cid, {"meeting": str(cid), "with_stretch": None})
        row |= {"newest": number, "labelled_seconds": seconds}
        if seconds:
            row["with_stretch"] = [number, seconds]
    return list(out.values())


def coverage(db: Session, org: uuid.UUID, model: str) -> dict:
    """How many enrolled people have a voiceprint of the voice model in use."""
    rows = db.execute(
        select(VoiceProfile.model, func.count())
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == org, User.is_active.is_(True))
        .group_by(VoiceProfile.model)
    ).all()
    counts = {m: int(n) for m, n in rows}
    return {"enrolled": sum(counts.values()), "with_current_model": counts.get(model, 0)}


def joint_targets(db: Session, org: uuid.UUID, spec: str) -> list[uuid.UUID | None]:
    """OPS_JOINT_SPEAKER_MEETINGS: titles (one match each, else None) and "latest:N"
    (the N newest meetings of the organization whose recording is complete)."""
    out: list[uuid.UUID | None] = []
    for item in (t.strip() for t in spec.split(",")):
        if not item:
            continue
        if item.lower().startswith("latest:"):
            n = int(item.split(":", 1)[1])
            out += list(
                db.scalars(
                    select(Conversation.id)
                    .where(
                        Conversation.organization_id == org,
                        Conversation.recording_completed_at.is_not(None),
                    )
                    .order_by(Conversation.recording_completed_at.desc())
                    .limit(n)
                )
            )
        else:
            found = find_meeting(db, org, item)
            out.append(found[0] if len(found) == 1 else None)
    return out


def queue_joint_version(db: Session, queue: JobQueue, cid: uuid.UUID) -> dict:
    """10.66: a joint speaker version of this meeting, once: from its newest ready
    diarizer version; with none, a new pyannote version first (its matching queues the
    joint one by itself). Numbers and states only."""
    from smriti_backend.speaker_versions import service as speaker_versions

    base = speaker_versions.newest_ready_base(db, cid)
    if base is None:
        if speaker_versions.has_active(db, cid):
            return {"status": "speaker version on its way"}
        conversation = db.get(Conversation, cid)
        assert conversation is not None
        version, state = speaker_versions.request(db, queue, conversation)
        return {"status": f"diarizer first: {state}", "made": version is not None}
    if speaker_versions.joint_of(db, base) is not None:
        return {"status": "already made"}
    speaker_versions.request_joint(db, queue, base)
    return {"status": "queued", "base_voices": len(base.speakers or [])}


def queue_voice_diag(db: Session, queue: JobQueue, org: uuid.UUID, title: str) -> dict:
    """10.59: the voice matching diagnosis of the meeting with this title, once (not
    while one is waiting or running, nor after it made its speaker version)."""
    from smriti_backend.speaker_versions.models import SpeakerVersion

    found = find_meeting(db, org, title)
    if len(found) != 1:
        return {"matches": len(found)}
    made = [
        v
        for v in db.scalars(
            select(SpeakerVersion).where(
                SpeakerVersion.conversation_id == found[0], SpeakerVersion.status == "ready"
            )
        )
        if (v.summary or {}).get("method")
    ]
    if made:
        return {"status": "already made"}
    busy = db.scalar(
        select(func.count()).where(
            Job.stage == "voice_diag", Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING])
        )
    )
    if busy:
        return {"status": "already queued"}
    job = queue.enqueue(
        "voice_diag", {"conversation_id": str(found[0]), "title": title}, session=db
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="voice_diag",
        resource_id=found[0],
        details={"job": str(job)},
    )
    return {"status": "queued"}


# --- start-up orchestration ---------------------------------------------------------------


def _log(tag: str, data: dict) -> None:
    logger.info("%s %s", tag, json.dumps(data, sort_keys=True, default=str, separators=(",", ":")))


def _settled(db: Session, jobs: list[uuid.UUID], meetings: list[uuid.UUID]) -> bool:
    if jobs and db.scalar(
        select(func.count()).where(Job.id.in_(jobs), Job.status.not_in(TERMINAL))
    ):
        return False
    return not meetings or not db.scalar(
        select(func.count()).where(
            Job.conversation_id.in_(meetings),
            Job.stage.in_(["diarize", "identify_speakers"]),
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    )


def _log_coverage(sessions: sessionmaker[Session], org: uuid.UUID, settings: Settings) -> None:
    """10.73: how many enrolled people have a voiceprint in use, and what to label next."""
    from smriti_backend.ops.speaker_count import label_next

    if not settings.ops_rebuild_voiceprints:
        return
    model = settings.voice_model_name
    with sessions() as db:
        _log("VOICEPRINT COVERAGE", {"voice_model": model, **coverage(db, org, model)})
        _log("LABEL NEXT", label_next(db, org, model))
        for state in key_states(db, org):
            _log("ANSWER KEY STATE", state)


def run_voice_check(
    sessions: sessionmaker[Session],
    queue: JobQueue,
    settings: Settings,
    poll_seconds: float = 60.0,
    max_wait_seconds: float = 12 * 3600,
) -> None:
    """Everything above, in order; then waits for the queued work and logs the
    'after' numbers. Each step is logged; one failing does not stop the others."""
    with sessions.begin() as db:
        org = operator(db).id
        _log("VOICE ENROLLMENT REPORT", enrollment_report(db, org, settings))
    for i, title in enumerate(
        t.strip() for t in (settings.ops_answer_key_meetings or "").split(",") if t.strip()
    ):
        with sessions() as db:
            _log("ANSWER KEY", answer_key_report(db, org, title, i))
    if settings.ops_voice_eval:
        with sessions.begin() as db:
            _log("VOICE EVAL QUEUED", queue_voice_eval(db, queue))
    if settings.ops_rebuild_voiceprints:
        with sessions.begin() as db:
            _log("VOICEPRINT REBUILD", queue_rebuild(db, queue, org, settings))
    if settings.ops_separation_test_set:
        with sessions.begin() as db:
            _log(
                "SEPARATION TEST SET QUEUED",
                queue_test_set(db, queue, org, settings.ops_separation_test_set),
            )
            for row in last_test_set(db):
                _log("SEPARATION TEST SET LAST", row)
    if settings.ops_expected_speakers:  # before the versions: their target
        from smriti_backend.ops.one_meeting import set_speaker_count

        with sessions.begin() as db:
            _log("EXPECTED SPEAKERS", set_speaker_count(db, org, settings.ops_expected_speakers))
    for title in (t.strip() for t in (settings.ops_speaker_version_meetings or "").split(",")):
        if title:
            with sessions.begin() as db:
                _log("SPEAKER VERSION QUEUED", queue_speaker_version(db, queue, org, title))
    if settings.ops_speaker_count_days or settings.ops_key_blocks_meetings:
        from smriti_backend.ops.speaker_count import run as speaker_counts

        speaker_counts(sessions, queue, org, settings)
    from smriti_backend.speaker_versions.promotion import joint_default

    if settings.speaker_joint_default or settings.ops_joint_speaker_meetings:
        with sessions() as db:
            allowed, why = joint_default(db, org, settings)
            _log("SPEAKER JOINT DEFAULT", {"allowed": allowed, **why})
    if settings.ops_joint_speaker_meetings:
        with sessions.begin() as db:
            for i, cid in enumerate(joint_targets(db, org, settings.ops_joint_speaker_meetings)):
                if cid is None:
                    _log("SPEAKER VERSION JOINT QUEUED", {"meeting": i, "matches": 0})
                    continue
                _log("SPEAKER VERSION JOINT QUEUED",
                     {"meeting": i, **queue_joint_version(db, queue, cid)})  # fmt: skip
    for title in (t.strip() for t in (settings.ops_voice_diag_meetings or "").split(",")):
        if title:
            with sessions.begin() as db:
                _log("VOICE DIAG QUEUED", queue_voice_diag(db, queue, org, title))
    for title in (t.strip() for t in (settings.ops_diar_eval_meetings or "").split(",")):
        if title:
            with sessions.begin() as db:
                _log("DIAR EVAL QUEUED", queue_diar_eval(db, queue, org, title))
    if settings.ops_voice_rerecord_notice:
        with sessions.begin() as db:
            _log("VOICE RERECORD NOTICE", send_rerecord_notice(db))
    day = settings.ops_rerun_voice_matching_since
    title = settings.ops_reidentify_meeting
    if day is None and not title:
        _log_coverage(sessions, org, settings)
        return
    jobs: list[uuid.UUID] = []
    meeting: uuid.UUID | None = None
    redone: uuid.UUID | None = None
    if title:
        with sessions.begin() as db:
            found = find_meeting(db, org, title)
            if len(found) != 1:
                _log("MEETING SPEAKERS", {"phase": "before", "matches": len(found)})
            else:
                meeting = found[0]
                _log("MEETING SPEAKERS", {"phase": "before", **meeting_speakers(db, meeting)})
                outcome = reidentify_with_saved_count(db, queue, meeting)
                if outcome.get("job"):
                    jobs.append(outcome["job"])
                    redone = meeting  # its own diarize queues matching
                _log("MEETING REIDENTIFY", outcome)
    if day is not None:
        with sessions.begin() as db:
            _log(
                "VOICE MATCHING REPORT",
                {"phase": "before", **matching_report(db, org, day, settings)},
            )
        with sessions.begin() as db:
            outcome = rerun_matching(db, queue, org, day, settings, skip=[redone] if redone else [])
            jobs += outcome["jobs"]
            _log("VOICE MATCHING RERUN", {**outcome, "jobs": len(outcome["jobs"])})
    if not jobs:
        _log_coverage(sessions, org, settings)
        return
    involved: list[uuid.UUID] = [meeting] if meeting else []
    waited = 0.0
    while waited < max_wait_seconds:
        with sessions() as db:
            if _settled(db, jobs, involved):
                break
        time.sleep(poll_seconds)
        waited += poll_seconds
    _log_coverage(sessions, org, settings)
    with sessions() as db:
        states = Counter(s.value for s in db.scalars(select(Job.status).where(Job.id.in_(jobs))))
        if meeting is not None:
            _log("MEETING SPEAKERS", {"phase": "after", **meeting_speakers(db, meeting)})
        if day is not None:
            _log(
                "VOICE MATCHING REPORT",
                {"phase": "after", "jobs": dict(states), **matching_report(db, org, day, settings)},
            )

"""Opt-in voice enrollment (plan 10.12): my voiceprint, and nobody else's.

- GET  /me/voice/consent: the consent text (version VOICE_CONSENT_VERSION, marked
  [decide] until compliance approves it), the speaking prompt (free speech, not
  reading) and the speech minimum / target.
- GET  /me/voice: status only (enrolled or not, since when, consent, how many
  confirmed meetings refined it, the last recording's state). Never the voiceprint.
- POST /me/voice/enrollment: free speech (at least VOICE_ENROLL_MIN_SPEECH_SECONDS of
  detected speech, checked by the worker), with explicit consent to the current
  version. The audio is encrypted (AES-256-GCM) into Storage and a worker job makes
  the voiceprint, then deletes the audio. kind=replace (default) makes a new
  voiceprint; kind=add adds an optional second recording on another device to it
  (up to VOICE_MAX_RECORDINGS).
- DELETE /me/voice: deletes the voiceprint, its update log, its versions and any
  recording waiting, at once.
- GET  /me/voice/versions: every version of my voiceprint (10.38: enrolled,
  re-recorded, device added, learned from a meeting, rolled back), numbers and dates
  only (never which meeting, never the voiceprint).
- POST /me/voice/rollback: go back to an earlier version (as a new version).
Only the person themself: admins see status only (`enrollment_admin_api`), and no
response anywhere carries a voiceprint or audio. Every action is audited (rule 5),
never with audio or vectors.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import func, select

from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import crypto, learning
from smriti_backend.speaker_id.consent import CONSENT_TEXT, SPEAKING_PROMPT
from smriti_backend.speaker_id.enrollment_admin import record_event
from smriti_backend.speaker_id.models import (
    EnrollmentKind,
    EnrollmentStatus,
    VoiceEnrollment,
    VoiceEventKind,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceProfileVersion,
)
from smriti_backend.storage import get_storage

router = APIRouter(prefix="/me/voice", tags=["voice enrollment"])
ENROLL_STAGE = "enroll_voice"
ALLOWED_TYPES = ("audio/webm", "audio/ogg", "audio/wav", "audio/x-wav", "audio/mpeg", "audio/mp4")


class ConsentOut(BaseModel):
    version: str
    text: str
    # What to talk about (free speech, shown while recording).
    prompt: str
    enabled: bool
    # Detected speech needed (silences do not count), the target, and the cut-off.
    min_speech_seconds: float
    target_speech_seconds: float
    max_seconds: float
    max_recordings: int


class EnrollmentOut(BaseModel):
    status: EnrollmentStatus
    kind: EnrollmentKind
    # The quality check: accepted, or why to record again (too_short, too_quiet,
    # too_loud, too_noisy, unreadable); `error` says it in plain words.
    quality: str | None = None
    error: str | None
    # Numbers only: speech seconds, loudness, clipping, noise and signal-to-noise.
    quality_metrics: dict[str, float | None] | None = None
    created_at: datetime
    finished_at: datetime | None


class VoiceStatusOut(BaseModel):
    # False: VOICEPRINT_KEY is not configured, enrollment is switched off.
    enabled: bool
    enrolled: bool
    consent_version: str | None = None
    consent_at: datetime | None = None
    enrolled_at: datetime | None = None
    updated_at: datetime | None = None
    # Confirmed meetings that refined the voiceprint (learning from corrections).
    learned_meetings: int = 0
    # The current version (10.38).
    version: int | None = None
    # Seconds of speech the voiceprint was made from, and from how many recordings.
    enrolled_seconds: float | None = None
    recordings: int = 0
    # 10.73: the voiceprint is of an older voice model, stored but unused: no name
    # suggestions until people confirm this person in a meeting (no new recording).
    waiting_for_meeting: bool = False
    last_enrollment: EnrollmentOut | None = None


def _audit(
    db: DbSession, user: CurrentUser, request: Request, action: AuditAction, **d: object
) -> None:
    record(
        db,
        actor_id=user.id,
        action=action,
        resource_type="voice_profile",
        resource_id=user.id,
        details=d or None,
        request=request,
    )


@router.get("/consent", response_model=ConsentOut)
def consent(settings: AppSettings, user: CurrentUser) -> ConsentOut:
    return ConsentOut(
        version=settings.voice_consent_version,
        text=CONSENT_TEXT,
        prompt=SPEAKING_PROMPT,
        enabled=crypto.enabled(settings),
        min_speech_seconds=settings.voice_enroll_min_speech_seconds,
        target_speech_seconds=settings.voice_enroll_target_speech_seconds,
        max_seconds=settings.voice_enroll_max_seconds,
        max_recordings=settings.voice_max_recordings,
    )


def voice_status(db: DbSession, user_id: uuid.UUID, enabled: bool) -> VoiceStatusOut:
    settings = get_settings()
    profile = db.get(VoiceProfile, user_id)
    last = db.scalars(
        select(VoiceEnrollment)
        .where(VoiceEnrollment.user_id == user_id)
        .order_by(VoiceEnrollment.created_at.desc())
    ).first()
    learned = db.scalar(
        select(func.count(func.distinct(VoiceProfileUpdate.conversation_id))).where(
            VoiceProfileUpdate.user_id == user_id,
            VoiceProfileUpdate.applied.is_(True),
            VoiceProfileUpdate.model == (profile.model if profile else ""),
        )
    )
    return VoiceStatusOut(
        enabled=enabled,
        enrolled=profile is not None,
        consent_version=profile.consent_version if profile else None,
        consent_at=profile.consent_at if profile else None,
        enrolled_at=profile.created_at if profile else None,
        updated_at=profile.updated_at if profile else None,
        learned_meetings=int(learned or 0),
        version=profile.version if profile else None,
        enrolled_seconds=round(profile.enrolled_seconds, 1) if profile else None,
        recordings=profile.recordings if profile else 0,
        waiting_for_meeting=(profile is not None and profile.model != settings.voice_model_name),
        last_enrollment=EnrollmentOut.model_validate(last, from_attributes=True) if last else None,
    )


@router.get("", response_model=VoiceStatusOut)
def my_voice(
    user: CurrentUser, db: DbSession, settings: AppSettings, request: Request
) -> VoiceStatusOut:
    out = voice_status(db, user.id, crypto.enabled(settings))
    _audit(db, user, request, AuditAction.READ, enrolled=out.enrolled)
    db.commit()
    return out


@router.post("/enrollment", response_model=VoiceStatusOut, status_code=status.HTTP_202_ACCEPTED)
async def enroll(
    file: UploadFile,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    queue: AppJobQueue,
    request: Request,
    consent_version: str = Form(...),
    agree: bool = Form(...),
    kind: Annotated[EnrollmentKind, Form()] = EnrollmentKind.REPLACE,
) -> VoiceStatusOut:
    """Always the signed-in person's own voice: the account comes from the session,
    never from the request."""
    if not crypto.enabled(settings):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail="voice enrollment is not configured"
        )
    if not agree or consent_version != settings.voice_consent_version:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="consent to the current text is needed",
        )
    if kind == EnrollmentKind.ADD:
        profile = db.get(VoiceProfile, user.id)
        if profile is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="make your first recording before adding one"
            )
        if profile.recordings >= settings.voice_max_recordings:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"your voiceprint already has {profile.recordings} recordings; "
                "record again to replace it",
            )
    content_type = (file.content_type or "").split(";")[0].strip()
    if content_type not in ALLOWED_TYPES:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="an audio recording")
    data = await file.read(settings.voice_enroll_max_bytes + 1)
    if len(data) > settings.voice_enroll_max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="the recording is too long")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="empty recording")
    now = datetime.now(UTC)
    row = VoiceEnrollment(
        id=uuid.uuid4(),
        user_id=user.id,
        content_type=content_type,
        consent_version=consent_version,
        consent_at=now,
        status=EnrollmentStatus.PENDING,
        kind=kind.value,
    )
    row.storage_key = f"voice/{user.id}/enrollment-{row.id}.bin"
    # Encrypted at rest from the first byte; deleted by the worker once processed.
    get_storage().save(row.storage_key, crypto.encrypt(data, user.id, settings))
    db.add(row)
    db.flush()
    queue.enqueue(ENROLL_STAGE, {"enrollment_id": str(row.id)}, session=db)
    _audit(
        db,
        user,
        request,
        AuditAction.CREATE,
        enrollment_id=str(row.id),
        consent_version=consent_version,
        kind=kind.value,
        bytes=len(data),
    )
    db.commit()
    return voice_status(db, user.id, True)


@router.delete("", response_model=VoiceStatusOut)
def delete_my_voice(
    user: CurrentUser, db: DbSession, settings: AppSettings, request: Request
) -> VoiceStatusOut:
    """Delete my voiceprint now (and any recording still waiting). Audited."""
    profile = db.get(VoiceProfile, user.id)
    waiting = list(db.scalars(select(VoiceEnrollment).where(VoiceEnrollment.user_id == user.id)))
    keys = [e.storage_key for e in waiting if e.storage_key]
    if profile is not None:
        db.delete(profile)  # its update log cascades
    for e in waiting:
        db.delete(e)
    if profile is not None or waiting:
        # Kept (no audio, no voiceprint) so admins see "deleted by the person".
        record_event(db, user.id, VoiceEventKind.DELETED)
    _audit(
        db,
        user,
        request,
        AuditAction.DELETE,
        had_voiceprint=profile is not None,
        recordings_deleted=len(waiting),
    )
    db.commit()
    storage = get_storage()
    for key in keys:
        if storage.exists(key):
            storage.delete(key)
    return voice_status(db, user.id, crypto.enabled(settings))


class VersionOut(BaseModel):
    version: int
    # enrolled / re_recorded / device_added / learned / rolled_back
    change: str
    created_at: datetime
    current: bool
    # A rollback: the version it went back to.
    restored_version: int | None = None
    # Recordings and confirmed meetings it averages.
    samples: int
    recordings: int
    # Made with the voice model in use now: can be gone back to (10.73).
    usable: bool = True


class RollbackIn(BaseModel):
    version: int


@router.get("/versions", response_model=list[VersionOut])
def my_voice_versions(user: CurrentUser, db: DbSession, request: Request) -> list[VersionOut]:
    profile = db.get(VoiceProfile, user.id)
    rows = (
        db.scalars(
            select(VoiceProfileVersion)
            .where(VoiceProfileVersion.user_id == user.id)
            .order_by(VoiceProfileVersion.version.desc())
        ).all()
        if profile is not None
        else []
    )
    _audit(db, user, request, AuditAction.READ, versions=len(rows))
    db.commit()
    return [
        VersionOut(
            version=r.version,
            change=r.change,
            created_at=r.created_at,
            current=profile is not None and r.version == profile.version,
            restored_version=r.restored_version,
            samples=r.samples,
            recordings=r.recordings,
            usable=profile is not None and r.model == profile.model,
        )
        for r in rows
    ]


@router.post("/rollback", response_model=VoiceStatusOut)
def rollback_my_voice(
    body: RollbackIn, user: CurrentUser, db: DbSession, settings: AppSettings, request: Request
) -> VoiceStatusOut:
    """Go back to an earlier version of my voiceprint (e.g. after a meeting taught it
    the wrong voice). Always my own; audited with the versions."""
    profile = db.get(VoiceProfile, user.id, with_for_update=True)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="you have no voiceprint")
    before = profile.version
    try:
        row = learning.rollback(db, profile, body.version, user.id)
    except learning.NoSuchVersion:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="no such earlier version"
        ) from None
    _audit(db, user, request, AuditAction.EDIT, rollback={"from": before, "to": body.version},
           version=row.version)  # fmt: skip
    db.commit()
    return voice_status(db, user.id, crypto.enabled(settings))

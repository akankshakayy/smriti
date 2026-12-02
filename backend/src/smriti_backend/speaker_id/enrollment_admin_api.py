"""Admin "Voice enrollment" page (10.12 follow-up): status only, for the admins of
the person's organization.

- GET  /admin/voice-enrollment: one row per active user of the admin's organization
  (enrolled or not, since when, devices, the last recording's quality check, last
  updated, processing / needs re-recording / deleted by the person, last reminder).
- POST /admin/voice-enrollment/{user_id}/remind: an in-app reminder to enroll for
  someone who has no voiceprint (not to someone who deleted theirs: enrolling is
  their choice; at most once per REMIND_EVERY).

Never any audio or voiceprint: the response models below have no field that could
hold one, and a test checks every endpoint. Every read and reminder is audited.
"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.scope import same_org_user
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.enrollment_admin import (
    REMINDER_KIND,
    overview,
    record_event,
)
from smriti_backend.speaker_id.enrollment_admin import counts as count_rows
from smriti_backend.speaker_id.models import VoiceEventKind

router = APIRouter(prefix="/admin/voice-enrollment", tags=["voice enrollment admin"])
REMIND_EVERY = timedelta(hours=24)
REMINDABLE = ("not_enrolled", "needs_re_recording")


class PersonOut(BaseModel):
    user_id: uuid.UUID
    username: str
    display_name: str | None
    status: str
    enrolled: bool
    enrolled_at: datetime | None
    devices: int
    quality: str | None
    last_updated: datetime | None
    last_reminded_at: datetime | None
    can_remind: bool


class OverviewOut(BaseModel):
    # False: VOICEPRINT_KEY is not set, nobody can enroll on this install.
    enabled: bool
    users: int
    enrolled: int
    by_status: dict[str, int]
    people: list[PersonOut]


class RemindOut(BaseModel):
    user_id: uuid.UUID
    reminded_at: datetime


def _can_remind(state: str, last: datetime | None, now: datetime) -> bool:
    return state in REMINDABLE and (last is None or now - last >= REMIND_EVERY)


@router.get("", response_model=OverviewOut)
def voice_enrollment(
    admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> OverviewOut:
    rows = overview(db, admin)
    now = datetime.now(UTC)
    totals = count_rows(rows)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="voice_enrollment_overview",
        details={"users": totals["users"], "enrolled": totals["enrolled"]},
        request=request,
    )
    db.commit()
    return OverviewOut(
        enabled=crypto.enabled(settings),
        **totals,
        people=[
            PersonOut(**vars(r), can_remind=_can_remind(r.status, r.last_reminded_at, now))
            for r in rows
        ],
    )


@router.post("/{user_id}/remind", response_model=RemindOut)
def remind(user_id: uuid.UUID, admin: AdminUser, db: DbSession, request: Request) -> RemindOut:
    person = same_org_user(db, admin, user_id)
    if person is None or not person.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="user not found")
    [row] = [r for r in overview(db, admin) if r.user_id == user_id]
    now = datetime.now(UTC)
    if row.status not in REMINDABLE:
        detail = {
            "enrolled": "already enrolled",
            "processing": "a recording is being processed",
            "deleted_by_person": "they deleted their voiceprint; enrolling again is their choice",
        }.get(row.status, "cannot be reminded")
        raise HTTPException(status.HTTP_409_CONFLICT, detail=detail)
    if not _can_remind(row.status, row.last_reminded_at, now):
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="already reminded in the last 24 hours"
        )
    db.add(
        Notification(
            user_id=person.id,
            kind=REMINDER_KIND,
            payload={"reminded_by": admin.display_name or admin.username},
        )
    )
    record_event(db, person.id, VoiceEventKind.REMINDED, actor_id=admin.id)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.CREATE,
        resource_type="voice_enroll_reminder",
        resource_id=person.id,
        details={"status": row.status},
        request=request,
    )
    db.commit()
    return RemindOut(user_id=person.id, reminded_at=now)

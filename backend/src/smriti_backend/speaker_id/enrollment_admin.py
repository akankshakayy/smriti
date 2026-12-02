"""Voice enrollment visibility for admins (10.12 follow-up). Status only: no audio
and no voiceprint ever appears here, in a notification or in an API response.

- `record_event`: one `voice_enrollment_events` row per thing that happened to a
  person's enrollment (enrolled, re-recorded, device added, needs re-recording,
  deleted by the person, reminded by an admin).
- `notify_enrollment`: an in-app notification to the admins of the person's
  organization for every new enrollment, re-recording or added device.
- `ensure_daily_digest` / `send_digest`: once per IST day, one summary per
  organization of the previous day (new enrollments, re-recordings, samples needing
  re-recording, deletions), only when something happened.
- `overview`: one row per active user of the admin's organization, for the admin
  "Voice enrollment" page.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.jobs import Job, JobQueue
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.models import Organization
from smriti_backend.speaker_id.models import (
    EnrollmentStatus,
    VoiceEnrollment,
    VoiceEnrollmentEvent,
    VoiceEventKind,
    VoiceProfile,
)

DIGEST_STAGE = "voice_enrollment_digest"
NOTIFY_KIND = "voice_enrollment"
DIGEST_KIND = "voice_enrollment_digest"
REMINDER_KIND = "voice_enroll_reminder"
# Events that tell an admin something new about a voiceprint (notified one by one).
NOTIFIED = (VoiceEventKind.ENROLLED, VoiceEventKind.RE_RECORDED, VoiceEventKind.DEVICE_ADDED)
# Events that decide a person's current status (a reminder does not).
STATUS_EVENTS = tuple(k.value for k in VoiceEventKind if k != VoiceEventKind.REMINDED)


def record_event(
    db: Session,
    user_id: uuid.UUID,
    kind: VoiceEventKind,
    *,
    quality: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> None:
    db.add(
        VoiceEnrollmentEvent(user_id=user_id, kind=kind.value, quality=quality, actor_id=actor_id)
    )


def notify_enrollment(db: Session, user: User, kind: VoiceEventKind, quality: str) -> int:
    """Tell the admins of the person's organization (in the caller's transaction)."""
    return notify_admins(
        db,
        NOTIFY_KIND,
        {
            "user_id": str(user.id),
            "display_name": user.display_name or user.username,
            "event": kind.value,
            "quality": quality,
        },
        organization_id=user.organization_id,
    )


# --- the daily summary -----------------------------------------------------------


def ensure_daily_digest(db: Session, queue: JobQueue, today: date) -> bool:
    """Queue today's digest job unless one exists for today (the caller commits)."""
    day = today.isoformat()
    exists = db.scalars(
        select(Job.id).where(
            Job.stage == DIGEST_STAGE, cast(Job.payload["day"].astext, String) == day
        )
    ).first()
    if exists:
        return False
    queue.enqueue(DIGEST_STAGE, {"day": day}, session=db)
    return True


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def digest_counts(
    db: Session, organization_id: uuid.UUID, lo: datetime, hi: datetime
) -> dict[str, int]:
    rows = db.execute(
        select(VoiceEnrollmentEvent.kind, func.count())
        .where(
            VoiceEnrollmentEvent.organization_id == organization_id,
            VoiceEnrollmentEvent.created_at >= lo,
            VoiceEnrollmentEvent.created_at < hi,
        )
        .group_by(VoiceEnrollmentEvent.kind)
    ).all()
    counts = {str(kind): int(n) for kind, n in rows}
    return {
        "new_enrollments": counts.get(VoiceEventKind.ENROLLED.value, 0),
        "re_recordings": counts.get(VoiceEventKind.RE_RECORDED.value, 0)
        + counts.get(VoiceEventKind.DEVICE_ADDED.value, 0),
        "needs_re_recording": counts.get(VoiceEventKind.NEEDS_RE_RECORDING.value, 0),
        "deletions": counts.get(VoiceEventKind.DELETED.value, 0),
    }


def send_digest(db: Session, today: date, tz: ZoneInfo) -> int:
    """The summary of the day before `today` to every organization's admins, once
    (idempotent: an organization already sent that day's summary is skipped), and
    only when something happened. Returns how many organizations got one."""
    summarized = today - timedelta(days=1)
    lo, hi = day_bounds(summarized, tz)
    sent = 0
    for org_id in db.scalars(select(Organization.id)).all():
        counts = digest_counts(db, org_id, lo, hi)
        if not any(counts.values()):
            continue
        already = db.scalar(
            select(Notification.id)
            .join(User, User.id == Notification.user_id)
            .where(
                Notification.kind == DIGEST_KIND,
                User.organization_id == org_id,
                cast(Notification.payload["day"].astext, String) == summarized.isoformat(),
            )
            .limit(1)
        )
        if already is not None:
            continue
        if notify_admins(
            db, DIGEST_KIND, {"day": summarized.isoformat(), **counts}, organization_id=org_id
        ):
            sent += 1
    return sent


# --- the admin page --------------------------------------------------------------


@dataclass
class PersonStatus:
    user_id: uuid.UUID
    username: str
    display_name: str | None
    # enrolled / processing / needs_re_recording / deleted_by_person / not_enrolled
    status: str
    enrolled: bool
    enrolled_at: datetime | None
    devices: int
    # The last recording's quality check (accepted, too_short, ...), or None.
    quality: str | None
    last_updated: datetime | None
    last_reminded_at: datetime | None


def _status(
    profile: VoiceProfile | None,
    last: VoiceEnrollment | None,
    last_event: VoiceEnrollmentEvent | None,
) -> str:
    if last is not None and last.status == EnrollmentStatus.PENDING:
        return "processing"
    if profile is not None:
        return "enrolled"
    if last_event is not None and last_event.kind == VoiceEventKind.DELETED.value:
        return "deleted_by_person"
    if last is not None and last.status == EnrollmentStatus.FAILED:
        return "needs_re_recording"
    return "not_enrolled"


def overview(db: Session, admin: User) -> list[PersonStatus]:
    """Every active user of the admin's organization, with their enrollment status."""
    users = db.scalars(
        select(User)
        .where(User.organization_id == admin.organization_id, User.is_active.is_(True))
        .order_by(func.lower(func.coalesce(User.display_name, User.username)))
    ).all()
    ids = [u.id for u in users]
    profiles = {
        p.user_id: p for p in db.scalars(select(VoiceProfile).where(VoiceProfile.user_id.in_(ids)))
    }
    last_enrollment: dict[uuid.UUID, VoiceEnrollment] = {}
    for e in db.scalars(
        select(VoiceEnrollment)
        .where(VoiceEnrollment.user_id.in_(ids))
        .order_by(VoiceEnrollment.created_at.desc())
    ):
        last_enrollment.setdefault(e.user_id, e)
    last_event: dict[uuid.UUID, VoiceEnrollmentEvent] = {}
    reminded: dict[uuid.UUID, datetime] = {}
    for ev in db.scalars(
        select(VoiceEnrollmentEvent)
        .where(VoiceEnrollmentEvent.user_id.in_(ids))
        .order_by(VoiceEnrollmentEvent.created_at.desc())
    ):
        if ev.kind == VoiceEventKind.REMINDED.value:
            reminded.setdefault(ev.user_id, ev.created_at)
        else:
            last_event.setdefault(ev.user_id, ev)
    out = []
    for u in users:
        profile, last, event = profiles.get(u.id), last_enrollment.get(u.id), last_event.get(u.id)
        stamps = [
            t
            for t in (
                profile.updated_at if profile else None,
                (last.finished_at or last.created_at) if last else None,
                event.created_at if event else None,
            )
            if t is not None
        ]
        out.append(
            PersonStatus(
                user_id=u.id,
                username=u.username,
                display_name=u.display_name,
                status=_status(profile, last, event),
                enrolled=profile is not None,
                enrolled_at=profile.created_at if profile else None,
                devices=profile.recordings if profile else 0,
                quality=(last.quality if last else None) or (event.quality if event else None),
                last_updated=max(stamps) if stamps else None,
                last_reminded_at=reminded.get(u.id),
            )
        )
    return out


def counts(rows: list[PersonStatus]) -> dict[str, Any]:
    by: dict[str, int] = {}
    for r in rows:
        by[r.status] = by.get(r.status, 0) + 1
    return {"users": len(rows), "enrolled": sum(r.enrolled for r in rows), "by_status": by}


def enrolled_users(db: Session, organization_id: uuid.UUID) -> int:
    """Active users of the organization with a voiceprint now (dashboard)."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(VoiceProfile)
            .join(User, User.id == VoiceProfile.user_id)
            .where(VoiceProfile.organization_id == organization_id, User.is_active.is_(True))
        )
        or 0
    )

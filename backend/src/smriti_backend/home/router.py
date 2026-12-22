"""My Smriti API (plan 14.8): the personal home page, the sidebar counts and my
preferences. Every read and change is audited (rule 5)."""

from datetime import time
from zoneinfo import available_timezones

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, field_validator

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.home.models import (
    ActionBoardView,
    HomePage,
    NotificationChannel,
    SummaryLanguage,
)
from smriti_backend.home.preferences import get_preferences, preferences_of
from smriti_backend.home.service import Counts, HomeOut, build_counts, build_home, shown_meeting_ids
from smriti_backend.notifications.kinds import MUTABLE

router = APIRouter(prefix="/me", tags=["my smriti"])
# Fields a null clears (back to the organization's default / no digest).
NULLABLE = {"summary_language", "digest_time", "time_zone"}


@router.get("/home", response_model=HomeOut)
def my_home(user: CurrentUser, db: DbSession, request: Request) -> HomeOut:
    """Everything My Smriti shows, limited to what I may see (SQL)."""
    home = build_home(db, user)
    meetings = shown_meeting_ids(home)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="my_smriti",
        resource_id=user.id,
        details={
            "commitments": len(home.commitments),
            "meetings": len(home.meetings),
            "overdue": home.counts.overdue,
            "to_confirm": home.counts.to_confirm,
        },
        request=request,
    )
    audit_reads(db, user, meetings, via="my smriti", request=request)
    db.commit()
    return home


@router.get("/counts", response_model=Counts)
def my_counts(user: CurrentUser, db: DbSession, request: Request) -> Counts:
    """The sidebar's numbers: overdue, to confirm, deadlines to accept, inbox (14.12)."""
    result = build_counts(db, user)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="my_smriti_counts",
        resource_id=user.id,
        details=result.model_dump(),
        request=request,
    )
    db.commit()
    return result


class NotificationKindOut(BaseModel):
    kind: str
    label: str
    audience: str


class PreferencesOut(BaseModel):
    # None: the organization's default (SUMMARY_LANGUAGE).
    summary_language: SummaryLanguage | None
    notification_channel: NotificationChannel
    digest_time: time | None
    home_page: HomePage
    action_board_view: ActionBoardView
    # What actually happens today, so the app never promises more (zero UI later).
    delivery_available: list[NotificationChannel] = [NotificationChannel.IN_APP]
    digest_available: bool = False
    default_summary_language: str
    # Plan 14.13: None = the organization's LOCAL_TIMEZONE (default_time_zone).
    time_zone: str | None = None
    default_time_zone: str
    muted_notifications: list[str] = []
    # Plan 18.10: Talk to Smriti and the mic; False = no voice anywhere for this person.
    voice_enabled: bool = True
    # Kinds that can be turned off, with their labels and audience (everyone / admins).
    notification_kinds: list[NotificationKindOut] = []


class PreferencesIn(BaseModel):
    """Only the fields sent change; send null to clear summary_language or digest_time."""

    summary_language: SummaryLanguage | None = None
    notification_channel: NotificationChannel | None = None
    digest_time: time | None = None
    home_page: HomePage | None = None
    action_board_view: ActionBoardView | None = None
    time_zone: str | None = None
    muted_notifications: list[str] | None = None
    voice_enabled: bool | None = None

    @field_validator("time_zone")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        if value is not None and value not in available_timezones():
            raise ValueError("unknown time zone")
        return value

    @field_validator("muted_notifications")
    @classmethod
    def _mutable_only(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            unknown = sorted(set(value) - set(MUTABLE))
            if unknown:
                raise ValueError(f"these notifications cannot be turned off: {', '.join(unknown)}")
            return sorted(set(value))
        return value


@router.get("/preferences", response_model=PreferencesOut)
def read_preferences(user: CurrentUser, db: DbSession, request: Request) -> PreferencesOut:
    out = preferences_of(get_preferences(db, user.id))
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="user_preferences",
        resource_id=user.id,
        request=request,
    )
    db.commit()
    return _prefs_out(out)


@router.put("/preferences", response_model=PreferencesOut)
def save_preferences(
    body: PreferencesIn, user: CurrentUser, db: DbSession, request: Request
) -> PreferencesOut:
    row = get_preferences(db, user.id, create=True)
    before = preferences_of(row)
    for name in body.model_fields_set:
        value = getattr(body, name)
        if value is None and name not in NULLABLE:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"{name} needs a value"
            )
        setattr(row, name, value.value if hasattr(value, "value") else value)
    db.flush()
    after = preferences_of(row)
    changes = {
        k: {"from": _plain(before[k]), "to": _plain(after[k])}
        for k in body.model_fields_set
        if before[k] != after[k]
    }
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="user_preferences",
        resource_id=user.id,
        details=changes or None,
        request=request,
    )
    db.commit()
    return _prefs_out(after)


def _prefs_out(values: dict[str, object]) -> PreferencesOut:
    return PreferencesOut(
        **values,
        notification_kinds=[
            NotificationKindOut(kind=k, label=label, audience=audience)
            for k, (label, audience) in MUTABLE.items()
        ],
    )


def _plain(value: object) -> object:
    return value.isoformat() if isinstance(value, time) else value

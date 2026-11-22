"""Deadlines Smriti sets, and people accept or change (plan 10.5, rule 3).

- No deadline said in the meeting: Smriti sets one, DEFAULT_DEADLINE_DAYS after
  the meeting day (IST), labelled `smriti_set`, with a reason, acceptance
  `pending`. It is not binding: it can never make the action point overdue.
- An assignee **accepts** it (acceptance `accepted`, binding from then on) or
  **changes** it: the old row becomes `changed` and inactive, and a new `manual`
  row, set and accepted by that assignee, becomes the active one.
- A deadline said in the meeting but too vague for a date ("soon") is kept as
  stated, without a date, and no default is added: the meeting did speak to it.

Every change is audited by the API; the history is never deleted.
"""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.extraction import Log, meeting_day
from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointDeadline,
    DeadlineSource,
)
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.settings import get_settings


class DeadlineError(Exception):
    """The change is not allowed in the deadline's current state."""


def default_reason(days: int, day: date) -> str:
    return (
        f"No deadline was said in the meeting. Set by Smriti: {days} days after the meeting "
        f"({day.isoformat()}), the default until a rule is agreed. Accept it or change it."
    )


def set_default_deadlines(
    db: Session, conversation: Conversation, points: list[ActionPoint], log: Log
) -> None:
    """After extraction: a labelled, pending deadline for every action point that has
    none (the caller commits)."""
    settings = get_settings()
    days = settings.default_deadline_days
    day = meeting_day(conversation, settings.local_timezone)
    has = set(
        db.scalars(
            select(ActionPointDeadline.action_point_id).where(
                ActionPointDeadline.action_point_id.in_([p.id for p in points]),
                ActionPointDeadline.active.is_(True),
            )
        )
    )
    for point in points:
        if point.id in has:
            continue
        db.add(
            ActionPointDeadline(
                action_point_id=point.id,
                due_date=day + timedelta(days=days),
                source=DeadlineSource.SMRITI_SET,
                reason=default_reason(days, day),
                evidence_segment_ids=[],
                acceptance=Acceptance.PENDING,
                active=True,
            )
        )
        log.calls.append({"step": "default_deadline", "action_point_id": str(point.id)})


def active_deadline(db: Session, point: ActionPoint) -> ActionPointDeadline | None:
    return db.scalars(
        select(ActionPointDeadline).where(
            ActionPointDeadline.action_point_id == point.id, ActionPointDeadline.active.is_(True)
        )
    ).first()


def accept(db: Session, point: ActionPoint, user: User) -> ActionPointDeadline:
    """The assignee accepts the deadline Smriti set (it becomes binding)."""
    current = active_deadline(db, point)
    if current is None or current.acceptance != Acceptance.PENDING:
        raise DeadlineError("there is no pending deadline to accept")
    current.acceptance = Acceptance.ACCEPTED
    current.accepted_by, current.accepted_at = user.id, datetime.now(UTC)
    return current


def change(
    db: Session, point: ActionPoint, user: User, due: date, reason: str | None
) -> ActionPointDeadline:
    """The assignee sets another date: the old deadline is kept as `changed`, the new
    one is theirs (manual, accepted)."""
    current = active_deadline(db, point)
    if current is not None:
        current.acceptance, current.active = Acceptance.CHANGED, False
        db.flush()  # one active deadline at a time
    row = ActionPointDeadline(
        action_point_id=point.id,
        due_date=due,
        source=DeadlineSource.MANUAL,
        reason=reason,
        evidence_segment_ids=[],
        acceptance=Acceptance.ACCEPTED,
        active=True,
        set_by=user.id,
        accepted_by=user.id,
        accepted_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row

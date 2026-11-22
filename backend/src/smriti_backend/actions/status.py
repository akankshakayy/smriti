"""An action point's status, derived from its assignees and its deadline.

- explicitly closed (done or dropped by a person): stays as closed;
- every assignee done (and at least one assignee): done;
- the active deadline is binding (stated or accepted) and has passed: overdue.
  A deadline set by Smriti and not accepted never makes anything overdue (rule 3);
- an assignee blocked: blocked; an assignee in progress: in progress;
- otherwise: open.

Dates are compared in the organization's time zone (LOCAL_TIMEZONE, IST).
"""

from collections.abc import Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from smriti_backend.actions.models import (
    BINDING,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionStatus,
    AssigneeStatus,
)
from smriti_backend.settings import get_settings


def local_today(now: datetime | None = None) -> date:
    zone = ZoneInfo(get_settings().local_timezone)
    return (now.astimezone(zone) if now else datetime.now(zone)).date()


def is_overdue(deadline: ActionPointDeadline | None, today: date) -> bool:
    return (
        deadline is not None
        and deadline.active
        and deadline.acceptance in BINDING
        and deadline.due_date is not None
        and deadline.due_date < today
    )


def derive_status(
    point: ActionPoint,
    assignees: Sequence[ActionPointAssignee],
    deadline: ActionPointDeadline | None,
    today: date,
) -> ActionStatus:
    if point.closed_at is not None and point.status in (ActionStatus.DONE, ActionStatus.DROPPED):
        return point.status
    statuses = [a.status for a in assignees]
    if statuses and all(s == AssigneeStatus.DONE for s in statuses):
        return ActionStatus.DONE
    if is_overdue(deadline, today):
        return ActionStatus.OVERDUE
    if AssigneeStatus.BLOCKED in statuses:
        return ActionStatus.BLOCKED
    if AssigneeStatus.IN_PROGRESS in statuses or AssigneeStatus.DONE in statuses:
        return ActionStatus.IN_PROGRESS
    return ActionStatus.OPEN

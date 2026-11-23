"""The daily overdue check (plan 10.7).

Once a day (IST) the worker queues a `mark_overdue` job (`ensure_daily_job`). It
stores every open action point's derived status. Overdue comes only from an
active binding (stated) or accepted deadline whose date has passed in
LOCAL_TIMEZONE (`actions.status`); a deadline set by Smriti and not accepted never
counts. Transitions are returned, so that alerts can follow them (plan 10.8).
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from smriti_backend.actions.alerts import on_status_change
from smriti_backend.actions.models import ActionPoint, ActionStatus
from smriti_backend.actions.service import load
from smriti_backend.actions.status import derive_status, local_today
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.jobs import Job, JobQueue

STAGE = "mark_overdue"


@dataclass(frozen=True)
class Transition:
    point_id: uuid.UUID
    old: ActionStatus
    new: ActionStatus


def mark_overdue(db: Session, today: date | None = None) -> list[Transition]:
    """Store the derived status of every action point not explicitly closed (the
    caller commits). Returns what changed."""
    today = today or local_today()
    changed: list[Transition] = []
    for point in db.scalars(select(ActionPoint).where(ActionPoint.closed_at.is_(None))):
        loaded = load(db, point)
        new = derive_status(point, loaded.assignees, loaded.deadline, today)
        if new != point.status:
            changed.append(Transition(point.id, point.status, new))
            old, point.status = point.status, new
            on_status_change(db, point, old, new)  # dependency alerts (10.8)
    record(
        db,
        actor_id=None,  # the pipeline, not a user
        action=AuditAction.EDIT,
        resource_type="action_point_status",
        details={
            "day": today.isoformat(),
            "changed": len(changed),
            "now_overdue": sum(1 for t in changed if t.new == ActionStatus.OVERDUE),
        },
    )
    return changed


def ensure_daily_job(db: Session, queue: JobQueue, today: date | None = None) -> bool:
    """Queue today's `mark_overdue` job unless one exists for today (the caller
    commits). True if one was queued."""
    day = (today or local_today()).isoformat()
    exists = db.scalars(
        select(Job.id).where(Job.stage == STAGE, cast(Job.payload["day"].astext, String) == day)
    ).first()
    if exists:
        return False
    queue.enqueue(STAGE, {"day": day}, session=db)
    return True

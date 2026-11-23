"""Dependency alerts (plan 10.8): when an action point that others are blocked by
becomes done or overdue, the assignees of each dependent action point (those who
are Smriti users) get an in-app notification, through the channel guard (6.4).
One alert per blocker, dependent, person and event.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    ActionPoint,
    ActionPointAssignee,
    ActionPointDependency,
    ActionStatus,
)
from smriti_backend.guardrails.output import for_channel
from smriti_backend.notifications.models import Notification

KIND = "dependency_update"
EVENTS = {ActionStatus.DONE: "done", ActionStatus.OVERDUE: "overdue"}
MESSAGES = {
    "done": "An action point yours depends on is done.",
    "overdue": "An action point yours depends on has passed its binding deadline.",
}


def on_status_change(db: Session, point: ActionPoint, old: ActionStatus, new: ActionStatus) -> int:
    """Alert the dependents' assignees if `point` just became done or overdue (the
    caller commits). Returns how many notifications were added."""
    event = EVENTS.get(new)
    if event is None or old == new:
        return 0
    added = 0
    for dependent_id in db.scalars(
        select(ActionPointDependency.action_point_id).where(
            ActionPointDependency.blocked_by_id == point.id
        )
    ):
        dependent = db.get(ActionPoint, dependent_id)
        if dependent is None:
            continue
        users = set(
            db.scalars(
                select(ActionPointAssignee.user_id).where(
                    ActionPointAssignee.action_point_id == dependent_id,
                    ActionPointAssignee.user_id.is_not(None),
                    ActionPointAssignee.confirmed.is_(True),
                )
            )
        )
        for user_id in users:
            already = db.scalars(
                select(Notification.id).where(
                    Notification.user_id == user_id,
                    Notification.kind == KIND,
                    Notification.payload["blocker_id"].astext == str(point.id),
                    Notification.payload["dependent_id"].astext == str(dependent_id),
                    Notification.payload["event"].astext == event,
                )
            ).first()
            if already:
                continue
            db.add(
                Notification(
                    user_id=user_id,
                    kind=KIND,
                    conversation_id=dependent.origin_conversation_id,
                    payload=for_channel(
                        {
                            "kind": KIND,
                            "event": event,
                            "message": MESSAGES[event],
                            "blocker_id": str(point.id),
                            "blocker_title": point.title,
                            "dependent_id": str(dependent_id),
                            "dependent_title": dependent.title,
                        }
                    ),
                )
            )
            added += 1
    return added

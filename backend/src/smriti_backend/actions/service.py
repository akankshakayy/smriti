"""Loading and updating action points; every write recomputes the stored status."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionPointMention,
    StatusProposal,
)
from smriti_backend.actions.status import derive_status, local_today


@dataclass
class Loaded:
    point: ActionPoint
    assignees: list[ActionPointAssignee]
    deadlines: list[ActionPointDeadline]  # newest first
    blocked_by: list[uuid.UUID]
    blocks: list[uuid.UUID]
    mentions: list[ActionPointMention]
    proposals: list[StatusProposal]

    @property
    def deadline(self) -> ActionPointDeadline | None:
        return next((d for d in self.deadlines if d.active), None)

    @property
    def status(self):  # noqa: ANN201  (ActionStatus)
        return derive_status(self.point, self.assignees, self.deadline, local_today())


def load(db: Session, point: ActionPoint) -> Loaded:
    return Loaded(
        point,
        list(
            db.scalars(
                select(ActionPointAssignee)
                .where(ActionPointAssignee.action_point_id == point.id)
                .order_by(ActionPointAssignee.created_at, ActionPointAssignee.display_name)
            )
        ),
        list(
            db.scalars(
                select(ActionPointDeadline)
                .where(ActionPointDeadline.action_point_id == point.id)
                .order_by(ActionPointDeadline.created_at.desc())
            )
        ),
        list(
            db.scalars(
                select(ActionPointDependency.blocked_by_id).where(
                    ActionPointDependency.action_point_id == point.id
                )
            )
        ),
        list(
            db.scalars(
                select(ActionPointDependency.action_point_id).where(
                    ActionPointDependency.blocked_by_id == point.id
                )
            )
        ),
        list(
            db.scalars(
                select(ActionPointMention)
                .where(ActionPointMention.action_point_id == point.id)
                .order_by(ActionPointMention.created_at)
            )
        ),
        list(
            db.scalars(
                select(StatusProposal)
                .where(StatusProposal.action_point_id == point.id)
                .order_by(StatusProposal.created_at)
            )
        ),
    )


def refresh_status(db: Session, point: ActionPoint) -> None:
    """Store the derived status (the caller commits); a change to done or overdue
    alerts the assignees of action points blocked by this one (plan 10.8)."""
    from smriti_backend.actions.alerts import on_status_change

    db.flush()
    old = point.status
    point.status = load(db, point).status
    on_status_change(db, point, old, point.status)

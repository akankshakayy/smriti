"""Action points a person adds by hand (plan 11.8: from the action board's API or
through the Smriti Assistant, after the person confirms it).

A person, not the AI, is the source here, so nothing is cited and rule 3 holds:
`created_by` is set (the database accepts an action point without evidence only
then), the assignee is someone the person picked (confirmed, since a person named
them), and a deadline is `manual`, set by that person. It is binding only once the
assignee has it as theirs: accepted at once when they set it for themselves, else
pending until the assignee accepts or changes it (only binding or accepted deadlines
make anything overdue).
"""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionStatus,
    AssigneeStatus,
    DeadlineSource,
)
from smriti_backend.actions.service import refresh_status
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation


def create_manual(
    db: Session,
    user: User,
    conversation: Conversation,
    *,
    title: str,
    assignee_user_id: uuid.UUID | None = None,
    due: date | None = None,
) -> ActionPoint:
    """Add an action point to `conversation` (the caller checked editor access). The
    caller commits. ValueError: a title too short, or an assignee who is not an active
    member of the meeting's organization."""
    title = " ".join(title.split())
    if len(title) < 3:
        raise ValueError("an action point needs a title")
    assignee = None
    if assignee_user_id is not None:
        assignee = db.get(User, assignee_user_id)
        if (
            assignee is None
            or not assignee.is_active
            or assignee.organization_id != conversation.organization_id
        ):
            raise ValueError("that person is not in this organization")
    point = ActionPoint(
        title=title,
        origin_conversation_id=conversation.id,
        evidence_segment_ids=[],
        status=ActionStatus.OPEN,
        created_by=user.id,
    )
    db.add(point)
    db.flush()
    if assignee is not None:
        db.add(
            ActionPointAssignee(
                action_point_id=point.id,
                user_id=assignee.id,
                display_name=assignee.display_name or assignee.username,
                confirmed=True,  # a person picked them
                status=AssigneeStatus.PENDING,
                evidence_segment_ids=[],
            )
        )
    if due is not None:
        own = assignee is not None and assignee.id == user.id
        db.add(
            ActionPointDeadline(
                action_point_id=point.id,
                due_date=due,
                source=DeadlineSource.MANUAL,
                evidence_segment_ids=[],
                acceptance=Acceptance.ACCEPTED if own else Acceptance.PENDING,
                active=True,
                set_by=user.id,
                accepted_by=user.id if own else None,
                accepted_at=datetime.now(UTC) if own else None,
            )
        )
    db.flush()
    refresh_status(db, point)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="action_point",
        resource_id=point.id,
        details={
            "conversation_id": str(conversation.id),
            "manual": True,
            "assignee_user_id": str(assignee.id) if assignee else None,
            "due_date": due.isoformat() if due else None,
            "title_length": len(title),
        },
    )
    return point

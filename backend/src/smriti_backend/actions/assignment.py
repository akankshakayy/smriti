"""Who an action point is assigned to (plan 10.4): never a guess.

An assignee is confirmed only when:
1. the person is **named in the cited text** ("Priya will send it"); or
2. the cited speaker is **"Me"**, the person who recorded an online meeting (the
   mic track is theirs), so the assignee is the meeting's owner; or
3. the cited speaker's label has a name **confirmed by a person**
   (`speaker_names`, set with PUT /conversations/{id}/speakers/{label}).

Otherwise the assignment is created as "unconfirmed (Speaker 2)". It stays
pending (its status cannot change), and the meeting's owner is notified to
confirm speaker names. A name the LLM gives that is not in the cited text is
never used. Confirming the name later fills in the assignee (`fill_confirmed`).
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from smriti_backend.actions.extraction import Assignment, Line, Log, ProposedAssignee, name_in
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.context.models import Person
from smriti_backend.conversations.models import Conversation, SpeakerName
from smriti_backend.guardrails.output import for_channel
from smriti_backend.notifications.models import Notification

ME = "Me"


def unconfirmed_name(label: str) -> str:
    return f"unconfirmed ({label})"


def resolve_person(
    db: Session, name: str, organization_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """(user id, people-directory id) for a name, only when exactly one matches, in
    the meeting's organization only (plan 22.1)."""
    folded = name.casefold()
    users = db.scalars(
        select(User.id).where(
            User.organization_id == organization_id,
            User.is_active.is_(True),
            or_(func.lower(User.display_name) == folded, func.lower(User.username) == folded),
        )
    ).all()
    people = [
        p.id
        for p in db.scalars(select(Person).where(Person.organization_id == organization_id))
        if folded in {p.name.casefold(), *(a.casefold() for a in p.aliases)}
    ]
    return (users[0] if len(users) == 1 else None, people[0] if len(people) == 1 else None)


def confirmed_label(db: Session, conversation: Conversation, label: str) -> str | None:
    return db.scalars(
        select(SpeakerName.display_name).where(
            SpeakerName.conversation_id == conversation.id, SpeakerName.speaker_label == label
        )
    ).first()


def assign_confirmed(
    db: Session, conversation: Conversation, a: ProposedAssignee, cited: Sequence[Line]
) -> Assignment | None:
    if a.name and name_in(a.name, cited):
        user_id, person_id = resolve_person(db, a.name, conversation.organization_id)
        return Assignment(a.name, True, user_id, person_id)
    labels = {x.line.speaker_label for x in cited if x.line.speaker_label}
    if not a.speaker or a.speaker not in labels:
        return None  # nobody said it: never assigned (rule 3)
    if a.speaker == ME:
        owner = db.get(User, conversation.owner_id)
        if owner is not None:
            return Assignment(
                owner.display_name or owner.username, True, owner.id, None, speaker_label=ME
            )
    name = confirmed_label(db, conversation, a.speaker)
    if name:
        user_id, person_id = resolve_person(db, name, conversation.organization_id)
        return Assignment(name, True, user_id, person_id, speaker_label=a.speaker)
    return Assignment(unconfirmed_name(a.speaker), False, speaker_label=a.speaker)


def notify_unconfirmed(
    db: Session, conversation: Conversation, points: list[ActionPoint], log: Log
) -> None:
    """After extraction: ask the meeting's owner to confirm the speakers that action
    points wait on (one notification per extraction)."""
    waiting = db.execute(
        select(ActionPointAssignee.speaker_label, ActionPointAssignee.action_point_id).where(
            ActionPointAssignee.action_point_id.in_([p.id for p in points]),
            ActionPointAssignee.confirmed.is_(False),
        )
    ).all()
    if not waiting:
        return
    labels = sorted({label for label, _ in waiting if label})
    db.add(
        Notification(
            user_id=conversation.owner_id,
            kind="confirm_speakers",
            conversation_id=conversation.id,
            payload=for_channel(
                {
                    "kind": "confirm_speakers",
                    "speaker_labels": labels,
                    "action_point_ids": sorted({str(p) for _, p in waiting}),
                    "message": "Action points wait for these speakers' names to be "
                    "confirmed before they can be assigned.",
                }
            ),
        )
    )


def fill_confirmed(
    db: Session, conversation_id: uuid.UUID, label: str, name: str, actor: User
) -> int:
    """A person confirmed `label` = `name`: unconfirmed assignees of this meeting's
    action points that rest on that label get the name (the caller commits)."""
    rows = db.scalars(
        select(ActionPointAssignee)
        .join(ActionPoint, ActionPoint.id == ActionPointAssignee.action_point_id)
        .where(
            ActionPoint.origin_conversation_id == conversation_id,
            ActionPointAssignee.speaker_label == label,
            ActionPointAssignee.confirmed.is_(False),
        )
    ).all()
    user_id, person_id = resolve_person(db, name, actor.organization_id)
    for row in rows:
        row.display_name, row.confirmed = name, True
        row.user_id, row.person_id = user_id, person_id
        record(
            db,
            actor_id=actor.id,
            action=AuditAction.EDIT,
            resource_type="action_point",
            resource_id=row.action_point_id,
            details={"assignee_id": str(row.id), "confirmed_speaker": label, "name": name},
        )
    return len(rows)

"""Action points follow speaker changes (plan 10.14).

An assignee that rests on a speaker (it has a `speaker_label`: the LLM named "the
speaker of these lines", not a person named in the text) is re-checked whenever the
speaker editor confirms, renames, merges, marks unknown or moves a line: its label
becomes the label its cited lines now have; it is confirmed only if that label has a
name a person confirmed (or is "Me", the meeting's recording owner), else
it is "unconfirmed (Speaker N)" again (rule 3). The people whose assignment changed
(old and new) are notified. A suggestion alone never assigns anyone: only
`speaker_names` count. The caller commits.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.assignment import resolve_person
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.actions.service import refresh_status
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import for_channel, scrub_text
from smriti_backend.notifications.models import Notification
from smriti_backend.speaker_id.labels import effective_labels

KIND = "assignment_changed"
MIC_LABEL = "Me"


def _as_ids(values: list[str]) -> list[uuid.UUID]:
    out = []
    for v in values:
        try:
            out.append(uuid.UUID(str(v)))
        except ValueError:
            continue
    return out


def follow_speakers(db: Session, conversation: Conversation, actor: User) -> int:
    """Re-check every speaker-based assignee of this meeting's action points; returns
    how many changed."""
    rows = db.execute(
        select(ActionPointAssignee, ActionPoint)
        .join(ActionPoint, ActionPoint.id == ActionPointAssignee.action_point_id)
        .where(
            ActionPoint.origin_conversation_id == conversation.id,
            ActionPointAssignee.speaker_label.is_not(None),
        )
    ).all()
    if not rows:
        return 0
    cited = {
        sid for a, p in rows for sid in _as_ids(a.evidence_segment_ids or p.evidence_segment_ids)
    }
    segments = list(
        db.scalars(
            select(TranscriptSegment).where(
                TranscriptSegment.id.in_(cited),
                TranscriptSegment.transcript_id.in_(current_transcript_ids()),
            )
        )
    )
    labels = effective_labels(db, segments)
    names = {
        n.speaker_label: n
        for n in db.scalars(
            select(SpeakerName).where(SpeakerName.conversation_id == conversation.id)
        )
    }
    owner = db.get(User, conversation.owner_id)
    changed = 0
    touched: set[uuid.UUID] = set()
    for assignee, point in rows:
        own = {
            labels[s]
            for s in _as_ids(assignee.evidence_segment_ids or point.evidence_segment_ids)
            if s in labels
        }
        label = next(iter(own)) if len(own) == 1 and None not in own else assignee.speaker_label
        assert label is not None
        if label == MIC_LABEL and owner:  # the recorder (as in actions.assignment)
            name, user_id, confirmed = owner.display_name or owner.username, owner.id, True
        elif label in names:
            named = names[label]
            user_id = (
                named.user_id
                or resolve_person(db, named.display_name, conversation.organization_id)[0]
            )
            name, confirmed = named.display_name, True
        else:
            name, user_id, confirmed = f"unconfirmed ({label})", None, False
        before = (
            assignee.speaker_label,
            assignee.display_name,
            assignee.confirmed,
            assignee.user_id,
        )
        after = (label, name, confirmed, user_id)
        if before == after:
            continue
        old_user = assignee.user_id
        assignee.speaker_label, assignee.display_name = label, name
        assignee.confirmed, assignee.user_id = confirmed, user_id
        if not confirmed:
            assignee.person_id = None
        changed += 1
        touched.add(point.id)
        record(
            db,
            actor_id=actor.id,
            action=AuditAction.EDIT,
            resource_type="action_point",
            resource_id=point.id,
            details={
                "assignee_id": str(assignee.id),
                "follows_speaker": label,
                "confirmed": confirmed,
                "from_user": str(old_user) if old_user else None,
                "to_user": str(user_id) if user_id else None,
            },
        )
        for person in {old_user, user_id} - {None}:
            assert person is not None
            db.add(
                Notification(
                    user_id=person,
                    kind=KIND,
                    conversation_id=conversation.id,
                    payload=for_channel(
                        {
                            "kind": KIND,
                            "action_point_id": str(point.id),
                            "action_point_title": scrub_text(point.title)[0],
                            "assigned_to_you": person == user_id,
                            "message": (
                                "A speaker was corrected in the meeting this action point "
                                "comes from, so it is now assigned to you."
                                if person == user_id
                                else "A speaker was corrected in the meeting this action "
                                "point comes from, so it is no longer assigned to you."
                            ),
                        }
                    ),
                )
            )
    db.flush()
    for point in {p.id: p for _, p in rows if p.id in touched}.values():
        refresh_status(db, point)
    return changed

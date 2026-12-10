"""Unenrolled people named by hand (plan 10.47).

A person with no voiceprint can be named in a meeting ("Not enrolled" with a name, or a
typed name): that name belongs to that meeting only. No voiceprint is made and the voice
is never compared with, recognized in or linked to any other meeting. Only the TEXT of a
name is counted across meetings, so that when the same typed name keeps coming back the
editor can suggest inviting that person to enroll; the suggestion goes to the
organization's admins (who know who it is), once per name.

Counts include only meetings the person looking can open (rule 4).
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, SpeakerName
from smriti_backend.guardrails.output import for_channel
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.notifications.models import Notification
from smriti_backend.speaker_id.models import VoiceProfile

KIND = "enroll_invite_suggested"


def name_key(name: str) -> str:
    return " ".join(name.casefold().split())


def recurring(
    db: Session, user: User, organization_id: uuid.UUID, names: list[str]
) -> dict[str, int]:
    """{name key: meetings (that `user` can open) where a speaker was given that name
    without a voiceprint behind it}."""
    keys = {name_key(n) for n in names if n.strip()}
    if not keys:
        return {}
    stmt = (
        select(SpeakerName.conversation_id, SpeakerName.display_name)
        .outerjoin(VoiceProfile, VoiceProfile.user_id == SpeakerName.user_id)
        .where(
            SpeakerName.organization_id == organization_id,
            VoiceProfile.user_id.is_(None),
            func.regexp_replace(
                func.lower(func.trim(SpeakerName.display_name)), r"\s+", " ", "g"
            ).in_(keys),
        )
    )
    meetings: dict[str, set[uuid.UUID]] = {}
    for cid, name in db.execute(restrict_to_accessible(stmt, user, SpeakerName.conversation_id)):
        meetings.setdefault(name_key(name), set()).add(cid)
    return {k: len(v) for k, v in meetings.items() if k in keys}


def already_suggested(db: Session, organization_id: uuid.UUID, key: str) -> bool:
    return (
        db.scalar(
            select(func.count())
            .select_from(Notification)
            .join(User, User.id == Notification.user_id)
            .where(
                Notification.kind == KIND,
                User.organization_id == organization_id,
                Notification.payload["name_key"].astext == key,
            )
        )
        or 0
    ) > 0


class InviteError(ValueError):
    pass


def suggest_invite(
    db: Session, actor: User, conversation: Conversation, label: str, needed: int
) -> dict[str, int | bool]:
    """Tell the organization's admins that a typed name keeps coming back without a
    voiceprint (once per name). The caller commits."""
    named = db.get(SpeakerName, (conversation.id, label))
    if named is None or (named.user_id is not None and db.get(VoiceProfile, named.user_id)):
        raise InviteError("this speaker has no typed name without a voiceprint")
    key = name_key(named.display_name)
    count = recurring(db, actor, conversation.organization_id, [named.display_name]).get(key, 0)
    if count < needed:
        raise InviteError(f"named in {count} meeting(s); {needed} are needed")
    if already_suggested(db, conversation.organization_id, key):
        return {"meetings": count, "notified": 0, "already": True}
    notified = notify_admins(
        db,
        KIND,
        for_channel(
            {
                "kind": KIND,
                "name": named.display_name,
                "name_key": key,
                "meetings": count,
                "message": f"{named.display_name} was named as a speaker in {count} meetings "
                "and has no voiceprint. If they work with you, consider inviting them to "
                "Smriti and to record a voice sample (optional for them).",
            }
        ),
        organization_id=conversation.organization_id,
    )
    record(
        db,
        actor_id=actor.id,
        action=AuditAction.CREATE,
        resource_type="enroll_invite_suggestion",
        resource_id=conversation.id,
        details={"label": label, "meetings": count, "admins": notified},
    )
    return {"meetings": count, "notified": notified, "already": False}

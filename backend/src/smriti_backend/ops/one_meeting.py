"""One-off work on single meetings that their owner asked for (the deployment has no shell).

    OPS_SEND_MEETING_EMAIL=<meeting id>     send this one approved meeting now, not at 9 pm
    OPS_EXPECTED_SPEAKERS=<meeting id>=<n>  save how many people really spoke

The e-mail follows every normal rule: the owner's yes, the recipients ticked on that
meeting, their permissions, the audit log. It also goes out only when the mail account is
the owner's own address. Sent once: the meeting is `sent` afterwards. The log line
`MEETING EMAIL NOW {...}` shortens addresses and holds no title or text.
"""

import json
import logging
import uuid
from email.utils import parseaddr
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.meeting_email.mailer import Mailer
from smriti_backend.meeting_email.models import MeetingEmail, MeetingEmailState
from smriti_backend.meeting_email.service import load_content, send_for_user
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)


def short(address: str) -> str:
    """Enough of an address for its owner to recognise it."""
    local, _, domain = address.partition("@")
    return f"{local[:3]}…{local[-1:]}@{domain}"


def send_one(
    sessions: sessionmaker[Session], mailer: Mailer | None, settings: Settings, meeting: uuid.UUID
) -> dict[str, Any]:
    with sessions.begin() as db:
        row = db.scalars(
            select(MeetingEmail).where(MeetingEmail.conversation_id == meeting)
        ).first()
        if row is None or row.state != MeetingEmailState.APPROVED:
            return {"status": "not_sent", "reason": row.state.value if row else "never_asked"}
        owner = db.get(User, row.user_id)
        if owner is None or not owner.is_active:
            return {"status": "not_sent", "reason": "no_active_owner"}
        sender = parseaddr(settings.smtp_from or settings.smtp_username or "")[1]
        if not owner.email or sender.casefold() != owner.email.casefold():
            return {"status": "not_sent", "reason": "sender_is_not_the_owner"}
        content = load_content(db, owner, meeting)
        if content is None or not content.items:
            return {"status": "not_sent", "reason": "nothing_to_send"}
        result = send_for_user(db, owner, mailer, settings, only=meeting)
        audit = db.scalars(
            select(AuditLog)
            .where(
                AuditLog.resource_type == "meeting_email",
                AuditLog.action == AuditAction.EXPORT,
                AuditLog.details["conversation_ids"].contains([str(meeting)]),
            )
            .order_by(AuditLog.id.desc())
        ).first()
        return {
            "status": "sent" if result.emails else "not_sent",
            "waiting_for": result.waiting_for,
            "items": len(content.items),
            "left_out_unconfirmed_name": content.unconfirmed_left_out,
            "owners_to_be_confirmed": content.owners_to_be_confirmed,
            "deliveries": [
                {"to": short(d["address"]), "at": d["at"], "status": d["status"],
                 "error_type": d.get("error_type")}
                for d in (audit.details["deliveries"] if audit else [])
            ],
        }  # fmt: skip


def run_send(sessions: sessionmaker[Session], mailer: Mailer | None, settings: Settings) -> None:
    if value := (settings.ops_send_meeting_email or "").strip():
        out = send_one(sessions, mailer, settings, uuid.UUID(value))
        logger.info("MEETING EMAIL NOW %s", json.dumps(out, ensure_ascii=False))


def set_speaker_count(db: Session, org: uuid.UUID, spec: str) -> dict[str, Any]:
    """Once per meeting and number: a count a person saves later is never undone."""
    name, _, number = spec.partition("=")
    cid, count = uuid.UUID(name.strip()), int(number)
    if not 1 <= count <= 30:
        raise ValueError("speaker count out of range")
    conversation = db.scalar(
        select(Conversation).where(Conversation.id == cid, Conversation.organization_id == org)
    )
    if conversation is None:
        return {"matches": 0}
    details = {"to": count, "via": "ops"}
    if db.scalars(
        select(AuditLog.id).where(
            AuditLog.resource_type == "expected_speakers",
            AuditLog.resource_id == str(cid),
            AuditLog.details.contains(details),
        )
    ).first():
        return {"meeting": str(cid), "saved": conversation.expected_speakers, "already": True}
    before, conversation.expected_speakers = conversation.expected_speakers, count
    record(
        db,
        actor_id=None,
        action=AuditAction.EDIT,
        resource_type="expected_speakers",
        resource_id=cid,
        details={"from": before, **details},
    )
    return {"meeting": str(cid), "from": before, "saved": count}

"""One-off work on single meetings that their owner asked for (the deployment has no shell).

    OPS_SEND_MEETING_EMAIL=<meeting id>     send this one approved meeting as soon as its
                                            newest version has a checked summary, at the
                                            evening sending time (9 pm) at the latest:
                                            then with the last checked summary and a
                                            note, or not at all if none was checked
    OPS_EXPECTED_SPEAKERS=<meeting id>=<n>  save how many people really spoke

The e-mail follows every normal rule: the owner's yes, the recipients ticked on that
meeting, their permissions, the audit log. It also goes out only when the mail account is
the owner's own address. Sent once: the meeting is `sent` afterwards. The log line
`MEETING EMAIL NOW {...}` shortens addresses and holds no title or text.
"""

import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.meeting_email.mailer import Mailer
from smriti_backend.meeting_email.models import MeetingEmail, MeetingEmailState
from smriti_backend.meeting_email.service import (
    NO_CHECKED_SUMMARY,
    load_content,
    next_send_at,
    past_send_time,
    send_for_user,
)
from smriti_backend.settings import Settings
from smriti_backend.summaries.models import Summary

logger = logging.getLogger(__name__)

SUMMARY_NOT_READY = "summary_not_ready"
# Just before the evening run, which would hold this meeting while others wait for grouping.
BEFORE_EVENING = timedelta(minutes=2)


def short(address: str) -> str:
    """Enough of an address for its owner to recognise it."""
    local, _, domain = address.partition("@")
    return f"{local[:3]}…{local[-1:]}@{domain}"


# Until these are done for the version readers see, an e-mail would lack its summary.
WRITING = ("screen", "summarize", "evaluate_summary", "extract_actions")


def ready(db: Session, meeting: uuid.UUID) -> bool:
    """The current version has a checked summary, and nothing of it is being written
    (Re-identify speakers makes a new version that gets its own a little later)."""
    checked = db.scalars(
        select(Summary.id).where(
            Summary.conversation_id == meeting,
            Summary.transcript_id.in_(current_transcript_ids()),
            Summary.replaced_at.is_(None),
            Summary.evaluated_at.is_not(None),
        )
    ).first()
    writing = db.scalars(
        select(Job.id).where(
            Job.conversation_id == meeting,
            Job.stage.in_(WRITING),
            Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        )
    ).first()
    return checked is not None and writing is None


def send_one(
    sessions: sessionmaker[Session],
    mailer: Mailer | None,
    settings: Settings,
    meeting: uuid.UUID,
    *,
    wait: bool = True,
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
        is_ready = ready(db, meeting)
        if wait and not is_ready:
            return {"status": "not_sent", "reason": SUMMARY_NOT_READY}
        content = load_content(db, owner, meeting)
        if content is not None and not content.summary_checked:
            return {"status": "not_sent", "reason": NO_CHECKED_SUMMARY}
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
            "summary": "earlier_checked_version" if content.note else "newest_version",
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
        late = past_send_time(settings)
        latest = next_send_at(settings) - BEFORE_EVENING
        said = False
        while True:
            wait = not late and datetime.now(UTC) < latest
            out = send_one(sessions, mailer, settings, uuid.UUID(value), wait=wait)
            if out.get("reason") != SUMMARY_NOT_READY:
                break
            if not said:
                logger.info("MEETING EMAIL NOW waits for the summary of the newest version")
                said = True
            time.sleep(60)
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

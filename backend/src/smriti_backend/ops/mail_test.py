"""One test e-mail at start-up (plan 18.6): OPS_TEST_EMAIL=<address>.

The deployment has no shell, so this checks the mail account from the deployed app
itself. The message holds no meeting content. It goes to that one address only, once per
sending account (a failed try is repeated at the next start), and only inside the allowed
domains. Audited as an export; the log line `TEST EMAIL {...}` holds the result and, when
it failed, the mail server's own reply, not the address.
"""

import html
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.meeting_email.mailer import Mailer, MailError, OutgoingEmail
from smriti_backend.meeting_email.service import footer_text
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

RESOURCE = "ops_test_email"


def _message(to: str, settings: Settings) -> OutgoingEmail:
    now = datetime.now(UTC).astimezone(ZoneInfo(settings.local_timezone))
    body = (
        "This is a test of Smriti's daily meeting e-mail. It holds no meeting content. "
        f"Sent on {now:%d %b %Y at %H:%M}."
    )
    footer = footer_text(settings.meeting_email_contact or "your Smriti admin")
    return OutgoingEmail(
        to=to,
        subject="Smriti: test e-mail",
        text=f"{body}\n\n--\n{footer}\n",
        html=f"<p>{html.escape(body)}</p><hr><p>{html.escape(footer)}</p>",
    )


def send_test_email(
    sessions: sessionmaker[Session], mailer: Mailer | None, settings: Settings
) -> dict[str, str]:
    address = (settings.ops_test_email or "").strip()
    domains = settings.meeting_email_domains or {(settings.google_allowed_domain or "").lower()}
    local, _, domain = address.rpartition("@")
    if not local or any(c in address for c in ", ;\r\n") or domain.lower() not in domains:
        return {"status": "refused", "reason": "address_not_allowed"}
    if mailer is None:
        return {"status": "not_sent", "reason": "mail_server_not_set"}
    sender = settings.smtp_from or settings.smtp_username or ""
    with sessions.begin() as db:
        if db.scalars(
            select(AuditLog.id).where(
                AuditLog.resource_type == RESOURCE,
                AuditLog.outcome == AuditOutcome.SUCCESS,
                AuditLog.details["address"].astext == address,
                AuditLog.details["sender"].astext == sender,
            )
        ).first():
            return {"status": "already_sent"}
        result = {"status": "sent"}
        try:
            mailer.send(_message(address, settings))
        except MailError as exc:
            result = {"status": "failed", "reason": exc.error_type}
            if exc.server_reply:
                result["server_reply"] = exc.server_reply
        record(
            db,
            actor_id=None,
            action=AuditAction.EXPORT,
            resource_type=RESOURCE,
            outcome=AuditOutcome.SUCCESS if result["status"] == "sent" else AuditOutcome.FAILED,
            details={"address": address, "sender": sender, **result},
        )
    return result

"""Sending e-mail (plan 18.6). Only this module talks to a mail server.

`get_mailer(settings)` gives the SMTP mailer, or None while no server is set (the
e-mails then wait). Tests use `meeting_email.testing.FakeMailer`.
"""

import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Protocol

from smriti_backend.settings import Settings


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str


class MailError(Exception):
    """Sending failed. `error_type` names the kind (never the address or text);
    `server_reply` is what the mail server answered, with any address removed."""

    def __init__(self, error_type: str, server_reply: str | None = None) -> None:
        super().__init__(error_type)
        self.error_type = error_type
        self.server_reply = server_reply


def server_reply(code: int, text: bytes | str) -> str:
    """The mail server's own words on one line, e.g. "535 5.7.8 Username and ..."."""
    said = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    said = re.sub(r"[^\s<>]+@[^\s<>]+", "[address]", " ".join(said.split()))
    return f"{code} {said}"[:500]


class Mailer(Protocol):
    def send(self, message: OutgoingEmail) -> None: ...


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host:
            raise ValueError("SMTP_HOST is not set")
        self._s = settings
        self._from = settings.smtp_from or settings.smtp_username or ""

    def send(self, message: OutgoingEmail) -> None:
        s = self._s
        msg = EmailMessage()
        msg["From"] = formataddr(("Smriti", self._from))
        msg["To"] = message.to
        msg["Subject"] = message.subject
        msg["Message-ID"] = make_msgid(domain=self._from.rpartition("@")[2] or None)
        msg.set_content(message.text)
        msg.add_alternative(message.html, subtype="html")
        try:
            with smtplib.SMTP(
                s.smtp_host or "", s.smtp_port, timeout=s.smtp_timeout_seconds
            ) as smtp:
                if s.smtp_starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if s.smtp_username and s.smtp_password:
                    smtp.login(s.smtp_username, s.smtp_password.get_secret_value())
                smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            raise MailError(
                "smtp_auth_failed", server_reply(exc.smtp_code, exc.smtp_error)
            ) from exc
        except smtplib.SMTPRecipientsRefused as exc:
            code, said = next(iter(exc.recipients.values()), (0, b""))
            raise MailError("recipient_refused", server_reply(code, said)) from exc
        except smtplib.SMTPResponseException as exc:
            raise MailError(
                type(exc).__name__, server_reply(exc.smtp_code, exc.smtp_error)
            ) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(type(exc).__name__) from exc


def get_mailer(settings: Settings) -> Mailer | None:
    return SmtpMailer(settings) if settings.smtp_configured else None

"""The SMTP mailer keeps the mail server's own words when it refuses (plan 18.6)."""

import smtplib
from smtplib import SMTPException

import pytest

from smriti_backend.meeting_email import mailer
from smriti_backend.meeting_email.mailer import MailError, OutgoingEmail, SmtpMailer
from smriti_backend.settings import Settings

MESSAGE = OutgoingEmail(to="asha@example.org", subject="s", text="t", html="<p>t</p>")


def _refusing(
    monkeypatch: pytest.MonkeyPatch,
    *,
    login: SMTPException | None = None,
    send: SMTPException | None = None,
) -> SmtpMailer:
    class Server:
        def __init__(self, *_: object, **__: object) -> None: ...
        def __enter__(self) -> "Server":
            return self

        def __exit__(self, *_: object) -> None: ...
        def starttls(self, **_: object) -> None: ...
        def login(self, *_: object) -> None:
            if login:
                raise login

        def send_message(self, _: object) -> None:
            if send:
                raise send

    monkeypatch.setattr(mailer.smtplib, "SMTP", Server)
    return SmtpMailer(
        Settings(
            smtp_host="smtp.example.org",
            smtp_username="sender@example.org",
            smtp_password="not-a-real-password",
        )
    )


def test_a_refused_login_keeps_the_servers_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    said = b"5.7.8 Username and Password not accepted for sender@example.org.\n5.7.8 See help"
    smtp = _refusing(monkeypatch, login=smtplib.SMTPAuthenticationError(535, said))
    with pytest.raises(MailError) as failed:
        smtp.send(MESSAGE)
    assert failed.value.error_type == "smtp_auth_failed"
    assert failed.value.server_reply == (
        "535 5.7.8 Username and Password not accepted for [address] 5.7.8 See help"
    )
    assert "not-a-real-password" not in repr(failed.value)


def test_a_refused_recipient_or_message_keeps_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    refused = smtplib.SMTPRecipientsRefused({"asha@example.org": (550, b"5.1.1 No such user")})
    with pytest.raises(MailError) as failed:
        _refusing(monkeypatch, send=refused).send(MESSAGE)
    assert (failed.value.error_type, failed.value.server_reply) == (
        "recipient_refused",
        "550 5.1.1 No such user",
    )
    with pytest.raises(MailError) as failed:
        _refusing(monkeypatch, send=smtplib.SMTPDataError(550, b"5.7.1 Blocked")).send(MESSAGE)
    assert (failed.value.error_type, failed.value.server_reply) == (
        "SMTPDataError",
        "550 5.7.1 Blocked",
    )

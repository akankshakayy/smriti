"""A mailer that keeps messages in memory (tests only)."""

from smriti_backend.meeting_email.mailer import MailError, OutgoingEmail


class FakeMailer:
    def __init__(self, fail_with: str | None = None) -> None:
        self.sent: list[OutgoingEmail] = []
        self.fail_with = fail_with

    def send(self, message: OutgoingEmail) -> None:
        if self.fail_with:
            raise MailError(self.fail_with)
        self.sent.append(message)

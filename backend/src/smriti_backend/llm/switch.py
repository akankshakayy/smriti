"""The gateways' check of the global AI switch (`killswitch`): read from the
database before every call, so switching AI off stops the next call anywhere."""

from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.killswitch.models import AI_ENABLED, AppSetting
from smriti_backend.llm.client import AIDisabledError


class AISwitch(Protocol):
    def check(self) -> None:
        """Raise AIDisabledError if AI is switched off."""
        ...


class DatabaseAISwitch:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def check(self) -> None:
        with self._sessions() as db:
            row = db.get(AppSetting, AI_ENABLED)
        if row is not None and not row.value:
            raise AIDisabledError("AI features are switched off by an administrator")

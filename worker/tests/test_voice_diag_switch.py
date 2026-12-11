"""A leftover voice_diag job fails at once while the diagnosis is switched off (10.59)."""

from types import SimpleNamespace

import pytest

from smriti_worker import stages


def test_voice_diag_refuses_when_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stages, "get_settings", lambda: SimpleNamespace(ops_voice_diag_meetings=""))
    with pytest.raises(stages.PermanentError, match="switched off"):
        stages.voice_diag({"conversation_id": "00000000-0000-0000-0000-000000000000"})

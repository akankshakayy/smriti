"""12.10: the minutes a recording misses are kept with the meeting and shown on its page."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog

from .conftest import MakeActor

pytestmark = pytest.mark.integration


def test_a_gap_is_reported_closed_and_shown(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    made = client.post(
        "/conversations", json={"title": "Weekly", "meeting_type": "in_room"}, headers=alice.headers
    )
    url = f"/conversations/{made.json()['id']}"
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
    end = start + timedelta(minutes=24)

    def report(who=alice, **body: object) -> int:  # noqa: ANN001
        body = {"started_at": start.isoformat(), "reason": "slept", **body}
        return client.post(f"{url}/recording/gaps", json=body, headers=who.headers).status_code

    def shown() -> list[dict]:
        return client.get(url, headers=alice.headers).json()["recording_gaps"]

    assert shown() == []
    assert report(who=bob) == 404  # not their meeting
    assert report(reason="no_sound") == 200
    assert [(g["ended_at"], g["reason"]) for g in shown()] == [(None, "no_sound")]
    assert report(ended_at=end.isoformat()) == 200
    assert report() == 200  # a late first report takes nothing away
    (gap,) = shown()
    assert datetime.fromisoformat(gap["started_at"]) == start
    assert datetime.fromisoformat(gap["ended_at"]) == end

    assert report(ended_at=(start - timedelta(minutes=1)).isoformat()) == 422
    assert report(started_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat()) == 422
    assert report(reason="whatever") == 422
    with sessions() as db:
        audits = db.scalars(select(AuditLog).where(AuditLog.resource_type == "recording_gap")).all()
    assert len(audits) == 3 and all(a.actor_user_id == alice.id for a in audits)

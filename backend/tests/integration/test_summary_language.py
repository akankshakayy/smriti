"""The organization's language for summaries and action points (plan 10.18):
English by default, set by the organization's admins (audited), and a meeting
owner's preference still wins for summaries."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.home.preferences import organization_language, summary_language_for

from .conftest import MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


def test_english_by_default_the_organization_can_change_it_the_owner_still_wins(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, root = make_actor("alice"), make_actor("root", Role.ADMIN)
    cid = meeting(sessions, alice, "Weekly", 1, [("Speaker 1", "नमस्ते")])
    with sessions() as db:
        assert organization_language(db, cid) is None
        assert summary_language_for(db, cid, "English") == "English"
    org: dict[str, Any] = client.get("/admin/organization", headers=root.headers).json()
    assert org["summary_language"] == {"value": "English", "source": "install"}
    assert client.patch("/admin/organization", json={"summary_language": "Klingon"},
                        headers=root.headers).status_code == 422  # fmt: skip
    r = client.patch(
        "/admin/organization", json={"summary_language": "Hindi"}, headers=root.headers
    )
    assert r.status_code == 200 and r.json()["summary_language"]["source"] == "organization"
    with sessions() as db:
        assert organization_language(db, cid) == "Hindi"
        assert summary_language_for(db, cid, "English") == "Hindi"
    client.put("/me/preferences", json={"summary_language": "English"}, headers=alice.headers)
    with sessions() as db:
        assert summary_language_for(db, cid, "English") == "English"  # the owner's choice
        change = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "organization")
            .order_by(AuditLog.id.desc())
        ).first()  # fmt: skip
        assert change is not None
        assert change.details["summary_language"] == {"from": None, "to": "Hindi"}

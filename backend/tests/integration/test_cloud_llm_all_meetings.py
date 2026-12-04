"""Cloud LLM for all of an organization's meetings (plan 10.35; the product owner's
temporary decision until the on-prem LLM worker exists): with the switch on (operator
admins only, audited), Claude may run the LLM steps of every meeting of that
organization without listing each one. Development only; speech-to-text (Sarvam)
never follows it; other organizations are unaffected; the recording notice says so.
Synthetic meetings only; the Claude Code process is never run."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cloud
from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.llm.gateway import CloudNotAllowedLLMError
from smriti_backend.orgs import config
from smriti_backend.orgs.models import Organization
from smriti_backend.settings import Settings, get_settings

from .test_cloud_llm import call, gateway_for
from .test_organizations import world  # noqa: F401  (fixture)

pytestmark = pytest.mark.integration


def dev(**values: Any) -> Settings:  # noqa: ANN401
    return get_settings().model_copy(
        update={"environment": "development", "llm_provider": "claude_cli", **values}
    )


def org_audits(db: Session, org_id: object) -> list[dict[str, Any]]:
    return [
        a.details
        for a in db.scalars(
            select(AuditLog)
            .where(
                AuditLog.resource_type == "organization",
                AuditLog.resource_id == str(org_id),
                AuditLog.outcome == AuditOutcome.SUCCESS,
            )
            .order_by(AuditLog.id)
        )
        if "cloud_llm_all_meetings" in a.details
    ]


def test_the_switch_widens_the_llm_scope_only(
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    eko, acme = world["eko_meeting"], world["acme_meeting"]
    off, on = dev(), dev(cloud_llm_all_meetings=True)
    with sessions() as db:
        assert cloud.llm_allowed_meetings(db, off) == frozenset()
        # The install default turns it on for the operator only.
        assert cloud.llm_allowed_meetings(db, on) == {eko}
        # Speech-to-text (Sarvam) still needs the listed ids.
        assert cloud.allowed_meetings(db, on) == frozenset()
        assert cloud.llm_cloud_scope(on, db) == {eko}
        # Outside development nothing is allowed, whatever the switch says.
        prod = on.model_copy(update={"environment": "production", "llm_provider": "ollama"})
        assert cloud.llm_allowed_meetings(db, prod) == frozenset()
        assert cloud.cloud_summaries_for(db, on, world["eko"])
        assert not cloud.cloud_summaries_for(db, on, world["acme"])
        assert not cloud.cloud_summaries_for(db, off, world["eko"])

    # The organization's own value overrides the install's.
    with sessions.begin() as db:
        org = db.get(Organization, world["eko"])
        assert org is not None
        org.cloud_llm_all_meetings = False
    with sessions() as db:
        assert cloud.llm_allowed_meetings(db, on) == frozenset()

    # The gateway sends an unlisted meeting of an organization with the switch on,
    # and still refuses another organization's.
    with sessions.begin() as db:
        org = db.get(Organization, world["eko"])
        assert org is not None
        org.cloud_llm_all_meetings = True
    gateway, client = gateway_for(sessions, off)
    call(gateway, conversation_id=eko)
    assert len(client.calls) == 1
    with pytest.raises(CloudNotAllowedLLMError):
        call(gateway, conversation_id=acme)
    assert len(client.calls) == 1


def test_only_operator_admins_change_it_and_every_change_is_audited(
    client: TestClient,
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    settings = dev()
    client.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
    try:
        eko_admin, acme_admin = world["eko_admin"], world["acme_admin"]
        r = client.patch(
            "/admin/organization", json={"cloud_llm_all_meetings": True}, headers=acme_admin.headers
        )
        assert r.status_code == 403
        r = client.get("/admin/organization", headers=eko_admin.headers)
        assert r.json()["cloud_llm_all_meetings"] == {"value": False, "source": "install"}
        assert "cloud_llm_all_meetings" in r.json()["operator_only"]

        r = client.patch(
            "/admin/organization", json={"cloud_llm_all_meetings": True}, headers=eko_admin.headers
        )
        assert r.status_code == 200
        assert r.json()["cloud_llm_all_meetings"] == {"value": True, "source": "organization"}
        # Members see it as what the recording notice must say.
        ui = client.get("/settings/ui", headers=world["alice"].headers).json()
        assert ui["cloud_summaries"] is True
        assert (
            client.get("/settings/ui", headers=world["mallory"].headers).json()["cloud_summaries"]
            is False
        )
        with sessions() as db:
            assert org_audits(db, world["eko"]) == [
                {"cloud_llm_all_meetings": {"from": False, "to": True, "source": "organization"}}
            ]
            denied = db.scalars(
                select(AuditLog).where(
                    AuditLog.resource_type == "organization",
                    AuditLog.outcome == AuditOutcome.DENIED,
                )
            ).all()
            assert [d.details["fields"] for d in denied] == [["cloud_llm_all_meetings"]]
    finally:
        client.app.dependency_overrides.pop(get_settings, None)  # type: ignore[attr-defined]


def test_the_install_default_is_audited_once_per_change(
    world: dict[str, Any],  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    on = dev(cloud_llm_all_meetings=True)
    with sessions.begin() as db:
        assert config.audit_install_default(db, on) == [world["eko"]]
    with sessions.begin() as db:
        assert config.audit_install_default(db, on) == []  # unchanged: nothing new
        assert config.audit_install_default(db, dev()) == [world["eko"]]  # turned off
    with sessions() as db:
        assert [a["cloud_llm_all_meetings"]["to"] for a in org_audits(db, world["eko"])] == [
            True,
            False,
        ]
        assert config.llm_all_meetings_orgs(db, on) == [world["eko"]]

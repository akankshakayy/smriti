"""Multi-tenancy (plans 22.1, 22.2): no query crosses organizations.

Two organizations: Eko (the operator, where everything existing was backfilled) and
Acme. Each has a meeting saying the same words, a glossary term and people; every
reader is checked from both sides: meetings, sharing, break-glass, search, Q&A (the
agent and the context assembler), the admin console, approval requests, the
dashboard, users, the database guard, operator-only switches, per-organization
settings and Google sign-in routing.
"""

import json
import struct
import uuid
import zlib
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cloud
from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.agent import builtin_tools
from smriti_backend.auth.models import Role, User
from smriti_backend.auth.service import create_local_user
from smriti_backend.context.assembler import Assembler, Budgets, SessionInput
from smriti_backend.context.models import GlossaryTerm, Person
from smriti_backend.context.tokens import EstimatingCounter
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.governance.workflow import file_request
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.orgs import config
from smriti_backend.orgs.models import Organization
from smriti_backend.search.service import Mode
from smriti_backend.settings import get_settings

from .conftest import PASSWORD, Actor, MakeActor, fake_embeddings
from .test_google_signin import (  # noqa: F401  (fixtures)
    Configure,
    FakeGoogle,
    callback,
    configure,
    google,
    start,
)
from .test_qa import PromptAwareClient, make_agent, plan_dmt, support_all
from .test_retranscribe import meeting as transcribed_meeting
from .test_retranscribe import use
from .test_search import meeting, run

pytestmark = pytest.mark.integration

WORDS = [("Speaker 1", "The DMT launch moves to March"), ("Speaker 2", "Budget review Friday")]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, sessions: sessionmaker[Session]) -> None:
    monkeypatch.setattr(builtin_tools, "_embeddings", lambda: fake_embeddings(sessions))


def login(client: TestClient, username: str, user_id: uuid.UUID) -> Actor:
    response = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    tokens = response.json()
    return Actor(
        id=user_id,
        username=username,
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        refresh_token=tokens["refresh_token"],
    )


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> Iterator[dict[str, Any]]:
    eko_admin, alice = make_actor("root", Role.ADMIN), make_actor("alice")
    with sessions.begin() as db:
        acme = Organization(slug="acme", name="Acme", sign_in_domain="acme.test")
        db.add(acme)
        db.flush()
        acme_id = acme.id
        users = {}
        for name, role in (("acme.admin", Role.ADMIN), ("mallory", Role.MEMBER)):
            u = create_local_user(
                db, username=name, password=PASSWORD, role=role, organization_id=acme_id
            )
            users[name] = u.id
        for org in (None, acme_id):  # the same term in both: unique per organization
            term = GlossaryTerm(term="DMT", aliases=["डीएमटी"], expansion=f"DMT of {org}")
            person = Person(name="Priya Sharma", aliases=["Priya"])
            if org is not None:
                term.organization_id = person.organization_id = org
            db.add_all([term, person])
    acme_admin = login(client, "acme.admin", users["acme.admin"])
    mallory = login(client, "mallory", users["mallory"])
    eko_meeting = meeting(sessions, alice, "Eko launch", 20, WORDS)
    acme_meeting = meeting(sessions, mallory, "Acme launch", 21, WORDS)
    with sessions() as db:
        eko_id = config.operator(db).id
    yield {
        "eko": eko_id,
        "acme": acme_id,
        "eko_admin": eko_admin,
        "alice": alice,
        "acme_admin": acme_admin,
        "mallory": mallory,
        "eko_meeting": eko_meeting,
        "acme_meeting": acme_meeting,
    }


def a_line(sessions: sessionmaker[Session], cid: uuid.UUID) -> str:
    with sessions() as db:
        return str(
            db.scalars(
                select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == cid)
            ).first()
        )


def org_of(sessions: sessionmaker[Session], model: type, row_id: object) -> uuid.UUID:
    with sessions() as db:
        return db.get(model, row_id).organization_id  # type: ignore[union-attr]


# --- the data ---------------------------------------------------------------------


def test_rows_take_their_organization_from_their_parent(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    assert org_of(sessions, Conversation, world["eko_meeting"]) == world["eko"]
    assert org_of(sessions, Conversation, world["acme_meeting"]) == world["acme"]
    with sessions() as db:
        pairs = ((world["eko_meeting"], world["eko"]), (world["acme_meeting"], world["acme"]))
        for cid, org in pairs:
            orgs = set(
                db.scalars(
                    select(TranscriptSegment.organization_id).where(
                        TranscriptSegment.conversation_id == cid
                    )
                )
            )
            assert orgs == {org}
        # Users created without one belong to the operator (the backfill's "Eko").
        assert db.get(User, world["alice"].id).organization_id == world["eko"]  # type: ignore[union-attr]
        assert config.operator(db).slug == "eko"


def test_the_database_refuses_links_across_organizations(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    with pytest.raises(IntegrityError, match="another organization"), sessions.begin() as db:
        db.add(
            ConversationAccess(
                conversation_id=world["eko_meeting"],
                user_id=world["mallory"].id,
                level=AccessLevel.VIEWER,
            )
        )
    with pytest.raises(IntegrityError, match="cannot change"), sessions.begin() as db:
        db.execute(
            text("UPDATE users SET organization_id = :o WHERE id = :u"),
            {"o": world["acme"], "u": world["alice"].id},
        )
    with pytest.raises(IntegrityError, match="another organization"), sessions.begin() as db:
        point = ActionPoint(
            title="x",
            origin_conversation_id=world["eko_meeting"],
            evidence_segment_ids=[a_line(sessions, world["eko_meeting"])],
        )
        db.add(point)
        db.flush()
        db.add(ActionPointAssignee(action_point_id=point.id, user_id=world["mallory"].id))


# --- meetings, sharing, break-glass -------------------------------------------------


def test_meetings_never_cross(client: TestClient, world: dict[str, Any]) -> None:
    mallory, alice = world["mallory"], world["alice"]
    eko, acme = world["eko_meeting"], world["acme_meeting"]
    assert [c["id"] for c in client.get("/conversations", headers=mallory.headers).json()] == [
        str(acme)
    ]
    assert [c["id"] for c in client.get("/conversations", headers=alice.headers).json()] == [
        str(eko)
    ]
    for path in ("", "/segments", "/summary", "/status"):
        assert client.get(f"/conversations/{eko}{path}", headers=mallory.headers).status_code == 404
    # Sharing with someone of another organization: as if they did not exist.
    share = client.post(
        f"/conversations/{eko}/shares",
        json={"user_id": str(mallory.id), "level": "viewer"},
        headers=alice.headers,
    )
    assert share.status_code == 404
    # The directory lists only colleagues.
    found = client.get("/users", params={"q": "l"}, headers=alice.headers).json()
    assert {u["username"] for u in found} == {"alice"}  # not mallory


def test_break_glass_stays_inside_the_organization(
    client: TestClient, world: dict[str, Any]
) -> None:
    body = {"conversation_id": str(world["eko_meeting"]), "reason": "testing the boundary"}
    response = client.post("/admin/break-glass", json=body, headers=world["acme_admin"].headers)
    assert response.status_code == 404
    ok = client.post("/admin/break-glass", json=body, headers=world["eko_admin"].headers)
    assert ok.status_code in (200, 201), ok.text
    grants = client.get("/admin/break-glass", headers=world["acme_admin"].headers).json()
    assert grants == []


# --- search and Q&A --------------------------------------------------------------------


def test_search_never_crosses(world: dict[str, Any], sessions: sessionmaker[Session]) -> None:
    for actor, own in (("mallory", "acme_meeting"), ("alice", "eko_meeting")):
        for mode in (Mode.KEYWORD, Mode.HYBRID):
            hits = run(sessions, world[actor], "DMT launch March", mode=mode)
            assert hits and {h.conversation_id for h in hits} == {world[own]}


def test_the_search_api_never_crosses(client: TestClient, world: dict[str, Any]) -> None:
    body = client.get("/search", params={"q": "budget"}, headers=world["mallory"].headers).json()
    assert {h["conversation_id"] for h in body["results"]} == {str(world["acme_meeting"])}


def test_qa_never_crosses(world: dict[str, Any], sessions: sessionmaker[Session]) -> None:
    def answer(prompt: str) -> object:
        refs = [r for r in __import__("re").findall(r'ref="(C\d+)"', prompt)]
        return {"claims": [{"text": "The launch moved to March.", "refs": refs[:1]}]}

    llm = PromptAwareClient(plan_dmt, answer, support_all)
    result = make_agent(sessions, llm).answer(world["mallory"].id, "When is the DMT launch?")
    assert result.cited_conversation_ids <= {world["acme_meeting"]}
    with sessions() as db:
        prompts = [
            json.dumps(s.messages, ensure_ascii=False)
            for s in db.scalars(select(LLMSnapshot))
            if s.template_name.startswith("qa.")
        ]
    assert prompts
    eko_glossary = f"DMT of {None}"
    assert all(eko_glossary not in p for p in prompts)  # Eko's glossary never reached it
    assert any(f"DMT of {world['acme']}" in p for p in prompts)


def test_the_assembler_uses_only_the_organization_glossary_and_people(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    with sessions() as db:
        user = db.get(User, world["mallory"].id)
        assert user is not None
        built = Assembler(EstimatingCounter(), Budgets(600, 1000, 10000)).assemble(
            db, user, SessionInput(question="DMT plan with Priya")
        )
    assert f"DMT of {world['acme']}" in built.text
    assert "DMT of None" not in built.text
    assert any(m["kind"] == "glossary_term" for m in built.manifest())


def test_action_points_never_cross(world: dict[str, Any], sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        db.add(
            ActionPoint(
                title="Eko task",
                origin_conversation_id=world["eko_meeting"],
                evidence_segment_ids=[a_line(sessions, world["eko_meeting"])],
            )
        )
    with sessions() as db:
        mallory = db.get(User, world["mallory"].id)
        assert mallory is not None
        seen = db.scalars(restrict_action_points(select(ActionPoint.title), mallory)).all()
    assert "Eko task" not in seen


# --- admin console, approvals, dashboard, users ------------------------------------------


def test_the_admin_console_never_crosses(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        for cid in (world["eko_meeting"], world["acme_meeting"]):
            db.add(
                LLMSnapshot(
                    conversation_id=cid, purpose="summary.extract", template_name="summary.extract",
                    template_version=1, provider="ollama", model="m", endpoint="e", params={},
                    messages=[], context=[], latency_ms=1, status="ok",
                )
            )  # fmt: skip
    acme, eko = world["acme_admin"].headers, world["eko_admin"].headers
    acme_rows = client.get("/admin/snapshots", headers=acme).json()
    eko_rows = client.get("/admin/snapshots", headers=eko).json()
    assert {r["conversation_id"] for r in acme_rows} == {str(world["acme_meeting"])}
    assert str(world["acme_meeting"]) not in {r["conversation_id"] for r in eko_rows}
    eko_snapshot = next(r["id"] for r in eko_rows if r["conversation_id"])
    assert client.get(f"/admin/snapshots/{eko_snapshot}", headers=acme).status_code == 404
    for path in ("/admin/agent-runs", "/admin/events", "/admin/approvals"):
        response = client.get(path, headers=acme)
        assert response.status_code == 200, path
        assert all(
            r.get("conversation_id") in (None, str(world["acme_meeting"])) for r in response.json()
        )


def test_approval_requests_never_cross(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        maker = db.get(User, world["eko_admin"].id)
        assert maker is not None
        req = file_request(db, "admin_grant", {"user_id": str(world["alice"].id)}, maker)
        req_id = req.id
    acme = world["acme_admin"].headers
    assert client.get("/admin/approval-requests", headers=acme).json() == []
    decide = client.post(
        f"/admin/approval-requests/{req_id}/decision", json={"decision": "approve"}, headers=acme
    )
    assert decide.status_code == 404


def test_the_dashboard_counts_one_organization(client: TestClient, world: dict[str, Any]) -> None:
    acme = client.get("/admin/performance", headers=world["acme_admin"].headers).json()
    eko = client.get("/admin/performance", headers=world["eko_admin"].headers).json()
    assert [m["conversation_id"] for m in acme["meetings"]] == [str(world["acme_meeting"])]
    assert [m["conversation_id"] for m in eko["meetings"]] == [str(world["eko_meeting"])]
    assert acme["totals"]["meetings"] == eko["totals"]["meetings"] == 1
    assert acme["cost"]["sarvam_meter"] is None and eko["cost"]["sarvam_meter"] is not None
    other = f"/admin/performance/meetings/{world['eko_meeting']}"
    assert client.get(other, headers=world["acme_admin"].headers).status_code == 404


def test_admins_manage_only_their_people(client: TestClient, world: dict[str, Any]) -> None:
    acme = world["acme_admin"].headers
    names = {u["username"] for u in client.get("/admin/users", headers=acme).json()}
    assert names == {"acme.admin", "mallory"}
    alice = f"/admin/users/{world['alice'].id}"
    assert client.patch(alice, json={"is_active": False}, headers=acme).status_code == 404
    invite = client.post(
        "/admin/users/invite",
        json={"display_name": "Wile", "email": "wile@acme.test"},
        headers=acme,
    )
    assert invite.status_code == 201
    assert invite.json()["user"]["username"] == "wile"
    names = {u["username"] for u in client.get("/admin/users", headers=acme).json()}
    assert "wile" in names
    eko = {
        u["username"] for u in client.get("/admin/users", headers=world["eko_admin"].headers).json()
    }
    assert "wile" not in eko


def test_glossary_and_workspaces_are_per_organization(
    client: TestClient, world: dict[str, Any]
) -> None:
    acme, eko = world["acme_admin"].headers, world["eko_admin"].headers
    acme_terms = client.get("/admin/glossary", headers=acme).json()
    assert [t["expansion"] for t in acme_terms] == [f"DMT of {world['acme']}"]
    eko_term = client.get("/admin/glossary", headers=eko).json()[0]["id"]
    assert client.delete(f"/admin/glossary/{eko_term}", headers=acme).status_code == 404
    for headers in (acme, eko):  # the same workspace name in both organizations
        response = client.post("/admin/workspaces", json={"name": "North"}, headers=headers)
        assert response.status_code == 201
    assert len(client.get("/admin/workspaces", headers=acme).json()) == 1
    alice = world["alice"].id
    ws = client.get("/admin/workspaces", headers=acme).json()[0]["id"]
    member = client.put(f"/admin/workspaces/{ws}/members/{alice}", json={}, headers=acme)
    assert member.status_code == 404


# --- install-wide switches: the operator's admins only ----------------------------------


def test_install_wide_switches_belong_to_the_operator(
    client: TestClient, world: dict[str, Any]
) -> None:
    acme, eko = world["acme_admin"].headers, world["eko_admin"].headers
    off = {"enabled": False, "reason": "testing the boundary"}
    assert client.put("/admin/ai", json=off, headers=acme).status_code == 403
    assert client.get("/admin/status", headers=acme).status_code == 403
    tools = client.get("/admin/tools", headers=acme).json()
    name = tools[0]["name"]
    tool = client.patch(f"/admin/tools/{name}", json={"enabled": False}, headers=acme)
    assert tool.status_code == 403
    assert client.get("/admin/status", headers=eko).status_code == 200
    on = client.put(
        "/admin/ai", json={"enabled": True, "reason": "back on after the test"}, headers=eko
    )
    assert on.status_code == 200


def test_retranscribe_stays_inside_the_organization(
    client: TestClient, world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    eko, _ = transcribed_meeting(sessions, world["alice"], "credits_exhausted")
    acme, _ = transcribed_meeting(sessions, world["mallory"], "outage")
    use(client, environment="development", asr_providers=("sarvam", "faster_whisper"))
    acme_admin, eko_admin = world["acme_admin"].headers, world["eko_admin"].headers

    def one(cid: uuid.UUID, headers: dict[str, str]) -> int:
        url = f"/conversations/{cid}/retranscribe"
        return client.post(url, json={"provider": "sarvam"}, headers=headers).status_code

    assert one(eko, acme_admin) == 404  # not even its existence
    assert one(acme, eko_admin) == 404
    for headers, mine in ((acme_admin, acme), (eko_admin, eko)):
        listed = client.get("/admin/fallback-meetings", headers=headers).json()
        assert [m["conversation_id"] for m in listed] == [str(mine)]
    bulk = client.post(
        "/admin/retranscribe", json={"conversation_ids": [str(eko)]}, headers=acme_admin
    ).json()
    assert bulk == [
        {"conversation_id": str(eko), "queued": False, "job_id": None, "reason": "not found"}
    ]


# --- per-organization settings ------------------------------------------------------------


def test_organization_settings(client: TestClient, world: dict[str, Any]) -> None:
    acme, eko = world["acme_admin"].headers, world["eko_admin"].headers
    mine = client.get("/admin/organization", headers=acme).json()
    assert mine["name"] == "Acme" and mine["is_operator"] is False
    assert mine["sign_in_domain"] == {"value": "acme.test", "source": "organization"}
    assert mine["admin_emails"] == {"value": None, "source": "none"}  # no fallback
    assert mine["retention_enforced"] is False

    body = {"brand_name": "Acme Memory", "admin_emails": ["Boss@Acme.test"], "retention_days": 365}
    changed = client.patch("/admin/organization", json=body, headers=acme).json()
    assert changed["brand_name"]["value"] == "Acme Memory"
    assert changed["admin_emails"]["value"] == ["boss@acme.test"]
    assert changed["retention_days"]["value"] == 365
    branding = client.get("/organization", headers=world["mallory"].headers).json()
    assert branding["brand_name"] == "Acme Memory" and branding["has_logo"] is False
    assert (
        client.get("/organization", headers=world["alice"].headers).json()["brand_name"] == "Smriti"
    )

    # Operator-only fields.
    for field, value in (("sign_in_domain", "eko.co.in"), ("cloud_allowed_recordings", [])):
        refused = client.patch("/admin/organization", json={field: value}, headers=acme)
        assert refused.status_code == 403
    # The operator's own values fall back to the install's env.
    op = client.get("/admin/organization", headers=eko).json()
    assert op["is_operator"] is True
    assert op["sign_in_domain"]["value"] == get_settings().google_allowed_domain
    # A cloud allow-list holds only the organization's own meetings.
    wrong = {"cloud_allowed_recordings": [str(world["acme_meeting"])]}
    assert client.patch("/admin/organization", json=wrong, headers=eko).status_code == 422
    taken = client.patch("/admin/organization", json={"sign_in_domain": "acme.test"}, headers=eko)
    assert taken.status_code == 409


def tiny_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\x80\x00\x80")
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def test_logo(client: TestClient, world: dict[str, Any]) -> None:
    acme = world["acme_admin"].headers
    up = client.put("/admin/organization/logo", files={"file": ("x.png", tiny_png())}, headers=acme)
    assert up.status_code == 200 and up.json()["has_logo"] is True
    got = client.get("/organization/logo", headers=world["mallory"].headers)
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    assert client.get("/organization/logo", headers=world["alice"].headers).status_code == 404
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    bad = client.put("/admin/organization/logo", files={"file": ("x.svg", svg)}, headers=acme)
    assert bad.status_code == 415
    assert client.delete("/admin/organization/logo", headers=acme).status_code == 204


def test_cloud_allow_lists_count_only_their_own_meetings(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    settings = get_settings().model_copy(
        update={
            "environment": "development",
            "cloud_allowed_recordings": frozenset({world["eko_meeting"], world["acme_meeting"]}),
        }
    )
    with sessions.begin() as db:
        # The env list is the operator's: Acme's meeting in it does not count.
        assert cloud.allowed_meetings(db, settings) == {world["eko_meeting"]}
        acme = db.get(Organization, world["acme"])
        assert acme is not None
        acme.cloud_allowed_recordings = [world["acme_meeting"], world["eko_meeting"]]
    with sessions() as db:
        assert cloud.allowed_meetings(db, settings) == {world["eko_meeting"], world["acme_meeting"]}
        acme_only = settings.model_copy(update={"cloud_allowed_recordings": frozenset()})
        # Acme listing Eko's meeting does not allow it either.
        assert cloud.allowed_meetings(db, acme_only) == {world["acme_meeting"]}
        prod = settings.model_copy(update={"environment": "production"})
        assert cloud.allowed_meetings(db, prod) == frozenset()


# --- Google sign-in routes people to their organization -----------------------------------


def test_google_sign_in_goes_to_the_domain_organization(
    client: TestClient,
    world: dict[str, Any],
    google: FakeGoogle,  # noqa: F811
    configure: Configure,  # noqa: F811
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as db:
        acme = db.get(Organization, world["acme"])
        assert acme is not None
        acme.admin_emails = ["boss@acme.test"]
    google.claims = {"hd": "acme.test", "email": "boss@acme.test", "sub": "g-boss", "name": "Boss"}
    state = start(client, google, hd=None)  # two sign-in domains: no hint
    location = callback(client, state=state, code="code-1")
    assert "#handoff=" in location, location
    with sessions() as db:
        boss = db.scalars(select(User).where(User.email == "boss@acme.test")).one()
        assert boss.organization_id == world["acme"] and boss.role == Role.ADMIN
    # Eko's admin list (env) does not make an Acme account an admin, and vice versa.
    configure(initial_admin_emails=frozenset({"intern@acme.test"}))
    google.claims = {"hd": "acme.test", "email": "intern@acme.test", "sub": "g-intern"}
    callback(client, state=start(client, google, hd=None), code="code-1")
    with sessions() as db:
        intern = db.scalars(select(User).where(User.email == "intern@acme.test")).one()
        assert intern.role == Role.MEMBER
    # Two sign-in domains now: the login page names none.
    assert client.get("/auth/providers").json()["google_domain"] is None


def test_the_permission_helpers_hold_even_if_a_cross_organization_row_existed(
    world: dict[str, Any], sessions: sessionmaker[Session]
) -> None:
    """Defence in depth: with the database guard switched off for one table (in a
    transaction that is rolled back), a planted share across organizations still
    gives nothing, because the helpers scope by organization in SQL themselves."""
    from smriti_backend.access.query import restrict_to_accessible

    with sessions() as db:
        db.execute(
            text("ALTER TABLE conversation_access DISABLE TRIGGER smriti_org_conversation_access")
        )
        db.add(
            ConversationAccess(
                conversation_id=world["eko_meeting"],
                user_id=world["mallory"].id,
                level=AccessLevel.EDITOR,
                organization_id=world["eko"],
            )
        )
        db.flush()
        mallory = db.get(User, world["mallory"].id)
        assert mallory is not None
        for level in (AccessLevel.VIEWER, AccessLevel.EDITOR):
            stmt = restrict_to_accessible(select(Conversation.id), mallory, Conversation.id, level)
            assert set(db.scalars(stmt)) == {world["acme_meeting"]}
        segments = restrict_to_accessible(
            select(TranscriptSegment.id).where(
                TranscriptSegment.conversation_id == world["eko_meeting"]
            ),
            mallory,
            TranscriptSegment.conversation_id,
        )
        assert db.scalars(segments).all() == []
        db.rollback()

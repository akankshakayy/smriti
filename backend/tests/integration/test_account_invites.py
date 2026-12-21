"""17.8: admins create colleagues' accounts (one, or many from names and e-mails)
with a one-time set-password link; no password is ever typed by an admin or sent.
Also: voice enrollment works only for the signed-in person, for themselves."""

import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import PasswordSetupLink, Role, User
from smriti_backend.auth.tokens import hash_refresh_token
from smriti_backend.main import create_app
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id import voice_api
from smriti_backend.speaker_id.models import VoiceEnrollment
from smriti_backend.storage import LocalFileStorage

from .conftest import MakeActor

pytestmark = pytest.mark.integration
NEW_PASSWORD = "my own long password"


def _invite(client: TestClient, admin_headers: dict[str, str], **body: object) -> dict:
    response = client.post("/admin/users/invite", json=body, headers=admin_headers)
    assert response.status_code == 201, response.text
    return response.json()


def _set(client: TestClient, token: str, password: str = NEW_PASSWORD) -> int:
    body = {"token": token, "password": password}
    return client.post("/auth/setup-link/password", json=body).status_code


def _login(client: TestClient, username: str, password: str = NEW_PASSWORD) -> int:
    body = {"username": username, "password": password}
    return client.post("/auth/login", json=body).status_code


def test_an_invited_colleague_sets_their_own_password_once(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin = make_actor("root", Role.ADMIN)
    out = _invite(client, admin.headers, display_name="Priya Sharma", email="Priya.S@eko.co.in")
    token = out["setup_token"]
    assert out["user"]["username"] == "priya.s" and out["user"]["invite_pending"] is True
    assert out["user"]["email"] == "Priya.S@eko.co.in"
    # No password exists yet: nothing signs in.
    assert _login(client, "priya.s", "") == 401

    check = client.post("/auth/setup-link/check", json={"token": token})
    assert check.status_code == 200 and check.json()["display_name"] == "Priya Sharma"
    assert _set(client, token, "short") == 422  # too weak: the link stays usable
    assert _set(client, token) == 200
    assert _set(client, token, "another long password") == 404  # used once
    assert client.post("/auth/setup-link/check", json={"token": token}).status_code == 404
    # Username or e-mail, any case.
    assert _login(client, "priya.s") == 200
    assert _login(client, "priya.s@EKO.co.in") == 200

    listed = client.get("/admin/users", headers=admin.headers).json()
    assert next(u for u in listed if u["username"] == "priya.s")["invite_pending"] is False
    with sessions() as db:
        (link,) = db.scalars(select(PasswordSetupLink)).all()
        assert link.token_hash == hash_refresh_token(token) and link.used_at is not None
        details = [str(e.details) for e in db.scalars(select(AuditLog))]
    assert not any(token in d or NEW_PASSWORD in d or "Priya.S@" in d for d in details)


def test_bulk_invites_create_each_row_on_its_own(client: TestClient, make_actor: MakeActor) -> None:
    admin = make_actor("root", Role.ADMIN)
    _invite(client, admin.headers, display_name="Taken", email="taken@eko.co.in")
    people = [
        {"display_name": "Asha Rao", "email": "asha@eko.co.in"},
        {"display_name": "Asha Rao (Pune)", "email": "asha@pune.eko.co.in"},
        {"display_name": "Again", "email": "TAKEN@eko.co.in"},
        {"display_name": "Typo", "email": "not-an-email"},
        {"display_name": "Twice", "email": "asha@eko.co.in"},
    ]
    response = client.post(
        "/admin/users/invite/bulk", json={"people": people}, headers=admin.headers
    )
    assert response.status_code == 200
    rows = response.json()
    assert [r["created"] for r in rows] == [True, True, False, False, False]
    assert [r["result"]["user"]["username"] for r in rows[:2]] == ["asha", "asha-2"]
    assert "already has an account" in rows[2]["error"]
    assert rows[4]["error"] == "listed twice"
    tokens = {r["result"]["setup_token"] for r in rows[:2]}
    assert len(tokens) == 2
    assert _set(client, rows[1]["result"]["setup_token"]) == 200
    assert _login(client, "asha-2") == 200


def test_links_expire_a_new_one_replaces_the_old_and_members_cannot_make_them(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin, member = make_actor("root", Role.ADMIN), make_actor("bob")
    first = _invite(client, admin.headers, display_name="Ravi", email="ravi@eko.co.in")
    uid = first["user"]["id"]
    assert client.post(f"/admin/users/{uid}/setup-link", headers=member.headers).status_code == 403
    assert (
        client.post(
            "/admin/users/invite",
            json={"display_name": "X", "email": "x@eko.co.in"},
            headers=member.headers,
        ).status_code
        == 403
    )
    second = client.post(f"/admin/users/{uid}/setup-link", headers=admin.headers).json()
    assert _set(client, first["setup_token"]) == 404  # replaced
    with sessions.begin() as db:
        db.execute(
            update(PasswordSetupLink)
            .where(PasswordSetupLink.token_hash == hash_refresh_token(second["setup_token"]))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    assert _set(client, second["setup_token"]) == 404  # expired
    third = client.post(f"/admin/users/{uid}/setup-link", headers=admin.headers).json()
    assert _set(client, third["setup_token"]) == 200


def test_a_reset_link_ends_old_sessions_and_a_deactivated_account_cannot_use_one(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin, bob = make_actor("root", Role.ADMIN), make_actor("bob")
    link = client.post(f"/admin/users/{bob.id}/setup-link", headers=admin.headers).json()
    assert _set(client, link["setup_token"]) == 200
    refreshed = client.post("/auth/refresh", json={"refresh_token": bob.refresh_token})
    assert refreshed.status_code == 401  # the old session ended
    assert _login(client, "bob") == 200

    again = client.post(f"/admin/users/{bob.id}/setup-link", headers=admin.headers).json()
    client.patch(f"/admin/users/{bob.id}", json={"is_active": False}, headers=admin.headers)
    assert _set(client, again["setup_token"], "yet another long one") == 404
    assert client.post(f"/admin/users/{bob.id}/setup-link", headers=admin.headers).status_code == (
        409
    )


def test_invite_validation(client: TestClient, make_actor: MakeActor) -> None:
    admin = make_actor("root", Role.ADMIN)
    _invite(client, admin.headers, display_name="A", email="a.person@eko.co.in", username="ap")

    def post(**body: object) -> int:
        r = client.post("/admin/users/invite", json=body, headers=admin.headers)
        return r.status_code

    assert post(display_name="B", email="A.Person@eko.co.in") == 409  # same e-mail
    assert post(display_name="B", email="b@eko.co.in", username="ap") == 409
    assert post(display_name="B", email="nope") == 422
    assert post(display_name="B", email="b@eko.co.in", username="!") == 422
    assert client.post("/auth/setup-link/check", json={"token": "made-up"}).status_code == 404


# --- voice enrollment is for oneself only ---------------------------------------------


@pytest.fixture
def voice_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalFileStorage:
    monkeypatch.setenv("VOICEPRINT_KEY", base64.b64encode(bytes(range(32))).decode())
    get_settings.cache_clear()
    store = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(voice_api, "get_storage", lambda: store)
    yield store
    get_settings.cache_clear()


def test_enrollment_only_ever_enrolls_the_signed_in_person(
    client: TestClient,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
    voice_storage: LocalFileStorage,
) -> None:
    asha, admin = make_actor("asha"), make_actor("root", Role.ADMIN)
    version = client.get("/me/voice/consent", headers=asha.headers).json()["version"]
    form = {"consent_version": version, "agree": "true", "user_id": str(admin.id)}
    response = client.post(
        "/me/voice/enrollment",
        files={"file": ("v.webm", b"\x1a\x45\xdf\xa3audio", "audio/webm")},
        data=form,  # a user_id field is ignored
        headers=asha.headers,
    )
    assert response.status_code == 202
    with sessions() as db:
        (row,) = db.scalars(select(VoiceEnrollment)).all()
        assert row.user_id == asha.id
    assert client.get("/me/voice", headers=admin.headers).json()["last_enrollment"] is None
    # Signed out: nothing.
    assert client.post("/me/voice/enrollment", data=form).status_code == 401
    # No enrollment route takes another person's id. Admins have status and a reminder
    # only (10.16): nothing that records, reads or changes anyone's voice.
    routes = create_app().openapi()["paths"]
    voice_routes = [p for p in routes if "voice" in p]
    mine = [p for p in voice_routes if p.startswith("/me/voice")]
    assert mine and all("{" not in p for p in mine)
    # The R730 voice runner's machine routes (10.60, service token of scope `voice`)
    # never name a person: job and track ids only.
    runner = [p for p in voice_routes if p.startswith("/worker/voice/")]
    assert runner and all("user" not in p for p in runner)
    # Voice commands (18.8-18.13): the signed-in person's own commands and the
    # recognizer's machine routes; command ids only, never a person.
    commands = [p for p in voice_routes if p.startswith(("/voice/", "/worker/voice-commands/"))]
    assert set(commands) >= {"/voice/status", "/voice/commands", "/voice/actions"}
    assert all("user" not in p for p in commands)
    admin_routes = {p: set(routes[p]) for p in voice_routes if p not in mine + runner + commands}
    assert admin_routes == {
        "/admin/voice-enrollment": {"get"},
        "/admin/voice-enrollment/{user_id}/remind": {"post"},
    }
    with sessions() as db:
        assert db.scalars(select(User).where(User.username == "asha")).one().id == asha.id

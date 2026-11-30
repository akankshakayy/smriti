import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend import cli
from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.auth.models import Role, User

from .conftest import PASSWORD, MakeActor

pytestmark = pytest.mark.integration


def login(client: TestClient, username: str, password: str = PASSWORD) -> int:
    return client.post("/auth/login", json={"username": username, "password": password}).status_code


def audit_entries(sessions: sessionmaker[Session], action: AuditAction) -> list[AuditLog]:
    with sessions() as session:
        return list(session.scalars(select(AuditLog).where(AuditLog.action == action)).all())


# --- login / me / refresh ----------------------------------------------------


def test_login_and_me(client: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")

    response = client.get("/auth/me", headers=alice.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice"
    assert body["role"] == "member"
    assert "password_hash" not in body


def test_theme_preference_is_saved_per_user_and_audited(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    assert client.get("/auth/me", headers=alice.headers).json()["ui_theme"] == "system"

    r = client.put("/auth/me/preferences", json={"ui_theme": "dark"}, headers=alice.headers)
    assert r.status_code == 200 and r.json()["ui_theme"] == "dark"
    assert client.get("/auth/me", headers=alice.headers).json()["ui_theme"] == "dark"
    assert client.get("/auth/me", headers=bob.headers).json()["ui_theme"] == "system"

    bad = client.put("/auth/me/preferences", json={"ui_theme": "neon"}, headers=alice.headers)
    assert bad.status_code == 422
    (entry,) = [
        e
        for e in audit_entries(sessions, AuditAction.EDIT)
        if e.resource_type == "user_preferences"
    ]
    assert entry.details == {"ui_theme": {"from": "system", "to": "dark"}}


def test_username_is_case_insensitive(client: TestClient, make_actor: MakeActor) -> None:
    make_actor("alice")

    assert login(client, "  Alice ") == 200


def test_bad_credentials_rejected_and_audited(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    make_actor("alice")

    assert login(client, "alice", "wrong password!!") == 401
    assert login(client, "nobody") == 401

    failed = [e for e in audit_entries(sessions, AuditAction.LOGIN) if e.outcome == "failed"]
    assert sorted(e.details["username"] for e in failed) == ["alice", "nobody"]


def test_inactive_user_cannot_log_in(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    alice = make_actor("alice")
    with sessions.begin() as session:
        user = session.get(User, alice.id)
        assert user is not None
        user.is_active = False

    assert login(client, "alice") == 401


def test_refresh_rotates_tokens(client: TestClient, make_actor: MakeActor) -> None:
    alice = make_actor("alice")

    first = client.post("/auth/refresh", json={"refresh_token": alice.refresh_token})
    assert first.status_code == 200
    new = first.json()
    assert new["refresh_token"] != alice.refresh_token
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {new['access_token']}"})
    assert me.status_code == 200

    # The old refresh token is now spent...
    reuse = client.post("/auth/refresh", json={"refresh_token": alice.refresh_token})
    assert reuse.status_code == 401
    # ...and reusing it revoked the whole session family, including the new one.
    after = client.post("/auth/refresh", json={"refresh_token": new["refresh_token"]})
    assert after.status_code == 401


def test_unknown_refresh_token_rejected(client: TestClient) -> None:
    assert client.post("/auth/refresh", json={"refresh_token": "nope"}).status_code == 401


# --- admin user management ---------------------------------------------------


def test_members_cannot_manage_users(client: TestClient, make_actor: MakeActor) -> None:
    bob = make_actor("bob")

    assert client.get("/admin/users", headers=bob.headers).status_code == 403
    new_user = {"username": "eve", "password": PASSWORD}
    assert client.post("/admin/users", json=new_user, headers=bob.headers).status_code == 403


def test_admin_creates_and_lists_users(client: TestClient, make_actor: MakeActor) -> None:
    admin = make_actor("root", Role.ADMIN)

    created = client.post(
        "/admin/users",
        json={"username": "Dave", "password": PASSWORD, "display_name": "Dave D."},
        headers=admin.headers,
    )
    assert created.status_code == 201
    assert created.json()["username"] == "dave"
    assert login(client, "dave") == 200

    listed = client.get("/admin/users", headers=admin.headers).json()
    assert [u["username"] for u in listed] == ["dave", "root"]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"username": "root", "password": PASSWORD}, 409),
        ({"username": "x", "password": PASSWORD}, 422),
        ({"username": "bad name!", "password": PASSWORD}, 422),
        ({"username": "weak", "password": "short"}, 422),
    ],
)
def test_admin_create_user_validation(
    client: TestClient, make_actor: MakeActor, body: dict, status: int
) -> None:
    admin = make_actor("root", Role.ADMIN)

    assert client.post("/admin/users", json=body, headers=admin.headers).status_code == status


def test_password_reset_revokes_sessions(client: TestClient, make_actor: MakeActor) -> None:
    admin = make_actor("root", Role.ADMIN)
    bob = make_actor("bob")
    new_password = "a brand new long password"

    response = client.patch(
        f"/admin/users/{bob.id}", json={"password": new_password}, headers=admin.headers
    )

    assert response.status_code == 200
    assert login(client, "bob") == 401
    assert login(client, "bob", new_password) == 200
    assert (
        client.post("/auth/refresh", json={"refresh_token": bob.refresh_token}).status_code == 401
    )


def test_cannot_remove_last_admin(client: TestClient, make_actor: MakeActor) -> None:
    admin = make_actor("root", Role.ADMIN)
    url = f"/admin/users/{admin.id}"

    assert client.patch(url, json={"role": "member"}, headers=admin.headers).status_code == 409
    assert client.patch(url, json={"is_active": False}, headers=admin.headers).status_code == 409

    second = make_actor("root2", Role.ADMIN)
    assert client.patch(url, json={"role": "member"}, headers=second.headers).status_code == 200


def test_user_changes_are_audited_without_passwords(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin = make_actor("root", Role.ADMIN)
    bob = make_actor("bob")

    client.patch(
        f"/admin/users/{bob.id}",
        json={"role": "admin", "password": "another long password"},
        headers=admin.headers,
    )

    [entry] = audit_entries(sessions, AuditAction.EDIT)
    assert entry.actor_user_id == admin.id
    assert entry.resource_id == str(bob.id)
    assert entry.details == {"role": {"from": "member", "to": "admin"}, "password": "reset"}


# --- audit log integrity -----------------------------------------------------


def test_audit_log_is_append_only(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    make_actor("alice")  # login writes an audit entry

    for statement in ["UPDATE audit_log SET outcome = 'denied'", "DELETE FROM audit_log"]:
        with pytest.raises(DBAPIError, match="append-only"), sessions.begin() as session:
            session.execute(text(statement))

    assert len(audit_entries(sessions, AuditAction.LOGIN)) == 1


# --- CLI ---------------------------------------------------------------------


def test_cli_creates_first_admin(
    client: TestClient,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "get_sessionmaker", lambda: sessions)
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))

    code = cli.main(["create-admin", "--username", "Admin", "--password-stdin"])

    assert code == 0
    assert login(client, "admin") == 200
    [entry] = audit_entries(sessions, AuditAction.CREATE)
    assert entry.details["via"] == "cli"
    assert entry.outcome == AuditOutcome.SUCCESS


def test_cli_rejects_duplicates(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_sessionmaker", lambda: sessions)
    for expected in (0, 1):
        monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
        assert cli.main(["create-admin", "--username", "admin", "--password-stdin"]) == expected

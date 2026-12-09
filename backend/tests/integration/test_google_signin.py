"""Google sign-in (plan 3.10) against a mocked Google that signs real RS256 ID tokens:
the whole flow (start -> callback -> hand-off -> Smriti tokens), every refusal (wrong
domain, missing hd, unverified e-mail, replayed state, another browser, bad token,
disabled account), linking by e-mail, admins from config, the password switch with
the emergency admin, the session limit, and admin grants (self-grant refused,
maker-checker)."""

import base64
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditAction, AuditLog, AuditOutcome
from smriti_backend.auth.models import RefreshToken, Role, User, UserIdentity
from smriti_backend.auth.providers.google import GoogleSignInError
from smriti_backend.auth.router import get_google_http
from smriti_backend.auth.service import create_local_user
from smriti_backend.settings import Settings, get_settings

from .conftest import PASSWORD, MakeActor

pytestmark = pytest.mark.integration

CLIENT_ID = "test-client.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret"  # noqa: S105 (a test value)
AUTH_ENDPOINT = "https://google.test/auth"
TOKEN_ENDPOINT = "https://google.test/token"
JWKS_URI = "https://google.test/certs"

Configure = Callable[..., Settings]


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


SIGNING_KEY = _key()
OTHER_KEY = _key()


class FakeGoogle:
    """Google's three endpoints. `claims` is what the next ID token says (nonce and
    aud are filled in unless the test overrides them)."""

    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}
        self.sign_with = SIGNING_KEY
        self.challenges: dict[str, str] = {}  # code -> PKCE challenge from /start
        self.nonces: dict[str, str] = {}  # code -> nonce from /start
        self.exchanged: list[dict[str, str]] = []

    def discovery(self) -> dict[str, Any]:
        return {
            "issuer": "https://accounts.google.com",
            "authorization_endpoint": AUTH_ENDPOINT,
            "token_endpoint": TOKEN_ENDPOINT,
            "jwks_uri": JWKS_URI,
        }

    def jwks(self, uri: str, *, refresh: bool = False) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING_KEY.public_key()))
        return {"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}

    def exchange_code(self, token_endpoint: str, form: dict[str, str]) -> dict[str, Any]:
        self.exchanged.append(form)
        code = form["code"]
        verifier = form["code_verifier"].encode()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=")
        if form["client_secret"] != CLIENT_SECRET or challenge.decode() != self.challenges.get(
            code
        ):
            raise GoogleSignInError("google_error")
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": "google-sub-1",
            "iat": now,
            "exp": now + 3600,
            "nonce": self.nonces[code],
            "email": "asha@eko.co.in",
            "email_verified": True,
            "hd": "eko.co.in",
            "name": "Asha Rao",
        }
        claims.update(self.claims)
        claims = {k: v for k, v in claims.items() if v is not None}
        token = jwt.encode(claims, self.sign_with, algorithm="RS256", headers={"kid": "k1"})
        return {"id_token": token, "access_token": "unused"}


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def configure(client: TestClient, google: FakeGoogle) -> Iterator[Configure]:
    def apply(**overrides: object) -> Settings:
        values: dict[str, object] = {
            "google_client_id": CLIENT_ID,
            "google_client_secret": CLIENT_SECRET,
            "public_base_url": "http://testserver",
            "password_login_enabled": True,
        }
        values.update(overrides)
        settings = get_settings().model_copy(update=values)
        if isinstance(settings.google_client_secret, str):
            from pydantic import SecretStr

            settings = settings.model_copy(
                update={"google_client_secret": SecretStr(settings.google_client_secret)}
            )
        client.app.dependency_overrides[get_settings] = lambda: settings  # type: ignore[attr-defined]
        client.app.dependency_overrides[get_google_http] = lambda: google  # type: ignore[attr-defined]
        return settings

    apply()
    yield apply
    client.app.dependency_overrides.pop(get_settings, None)  # type: ignore[attr-defined]
    client.app.dependency_overrides.pop(get_google_http, None)  # type: ignore[attr-defined]


def start(
    client: TestClient, google: FakeGoogle, code: str = "code-1", hd: str | None = "eko.co.in"
) -> str:
    """Press the button; return the state Google would send back."""
    response = client.get("/auth/google/start", follow_redirects=False)
    assert response.status_code == 303, response.text
    url = urlparse(response.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == AUTH_ENDPOINT
    params = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert params["code_challenge_method"] == "S256"
    assert params["client_id"] == CLIENT_ID
    assert params["redirect_uri"] == "http://testserver/api/auth/google/callback"
    assert params.get("hd") == hd
    google.challenges[code] = params["code_challenge"]
    google.nonces[code] = params["nonce"]
    return params["state"]


def callback(client: TestClient, **params: str) -> str:
    response = client.get("/auth/google/callback", params=params, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response.headers["location"]


def sign_in(client: TestClient, google: FakeGoogle) -> dict[str, Any]:
    state = start(client, google)
    location = callback(client, state=state, code="code-1")
    assert location.startswith("http://testserver/signin/google#handoff="), location
    handoff = location.split("#handoff=", 1)[1]
    response = client.post("/auth/google/complete", json={"handoff": handoff})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    body["handoff"] = handoff
    return body


def refused(client: TestClient, google: FakeGoogle) -> str:
    state = start(client, google)
    location = callback(client, state=state, code="code-1")
    assert location.startswith("http://testserver/?signin_error="), location
    return location.split("signin_error=", 1)[1]


def me(client: TestClient, access_token: str) -> dict[str, Any]:
    response = client.get("/auth/me", headers={"Authorization": f"Bearer {access_token}"})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def logins(sessions: sessionmaker[Session], outcome: AuditOutcome) -> list[AuditLog]:
    with sessions() as db:
        return list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == AuditAction.LOGIN, AuditLog.outcome == outcome)
                .order_by(AuditLog.id)
            )
        )


# --- the flow ------------------------------------------------------------------


def test_first_sign_in_creates_a_member(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    tokens = sign_in(client, google)
    user = me(client, tokens["access_token"])
    assert user["username"] == "asha"
    assert user["display_name"] == "Asha Rao"
    assert user["role"] == "member"
    assert user["auth_provider"] == "google"
    with sessions() as db:
        row = db.scalars(select(User).where(User.username == "asha")).one()
        assert row.email == "asha@eko.co.in"
        assert row.password_hash is None
    [entry] = logins(sessions, AuditOutcome.SUCCESS)
    assert entry.details == {"provider": "google", "created": True, "linked": False}
    # The exchange used PKCE and the secret; nothing secret is in any audit entry.
    assert google.exchanged[0]["code_verifier"]
    with sessions() as db:
        text = json.dumps([e.details for e in db.scalars(select(AuditLog))])
    assert "asha@eko.co.in" not in text and CLIENT_SECRET not in text
    assert tokens["handoff"] not in text


def test_second_sign_in_finds_the_same_account(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    first = me(client, sign_in(client, google)["access_token"])
    google.claims = {"email": "Asha@eko.co.in", "name": "Asha R."}  # sub unchanged
    second = me(client, sign_in(client, google)["access_token"])
    assert first["id"] == second["id"]
    with sessions() as db:
        assert db.scalar(select(UserIdentity.email)) == "asha@eko.co.in"


def test_existing_account_is_linked_by_verified_email(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        user = create_local_user(db, username="asha.r", password=PASSWORD)
        user.email = "ASHA@eko.co.in"
        user_id = user.id
    tokens = sign_in(client, google)
    assert me(client, tokens["access_token"])["id"] == str(user_id)
    assert logins(sessions, AuditOutcome.SUCCESS)[-1].details["linked"] is True
    # Their password keeps working while password sign-in is on.
    body = {"username": "asha.r", "password": PASSWORD}
    assert client.post("/auth/login", json=body).status_code == 200


def test_admin_from_config(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    configure(initial_admin_emails=frozenset({"asha@eko.co.in"}))
    assert me(client, sign_in(client, google)["access_token"])["role"] == "admin"
    with sessions() as db:
        grant = db.scalars(
            select(AuditLog).where(AuditLog.details["source"].astext == "INITIAL_ADMIN_EMAILS")
        ).one()
    assert grant.details["role"] == {"from": "member", "to": "admin"}

    google.claims = {"sub": "google-sub-2", "email": "ravi@eko.co.in", "name": "Ravi"}
    assert me(client, sign_in(client, google)["access_token"])["role"] == "member"


def test_admin_demoted_later_is_not_promoted_again(
    client: TestClient,
    google: FakeGoogle,
    configure: Configure,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
) -> None:
    configure(initial_admin_emails=frozenset({"asha@eko.co.in"}))
    asha = me(client, sign_in(client, google)["access_token"])
    other = make_actor("root", Role.ADMIN)
    url = f"/admin/users/{asha['id']}"
    assert client.patch(url, json={"role": "member"}, headers=other.headers).status_code == 200
    assert me(client, sign_in(client, google)["access_token"])["role"] == "member"


# --- refusals --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claims", "reason", "domain"),
    [
        ({"hd": "example.com", "email": "asha@example.com"}, "wrong_domain", "example.com"),
        ({"hd": None, "email": "asha@gmail.com"}, "missing_domain", None),
        ({"email_verified": False}, "unverified_email", "eko.co.in"),
        ({"email_verified": "true"}, "unverified_email", "eko.co.in"),
    ],
)
def test_only_verified_accounts_of_the_workspace_get_in(
    client: TestClient,
    google: FakeGoogle,
    configure: Configure,
    sessions: sessionmaker[Session],
    claims: dict[str, Any],
    reason: str,
    domain: str | None,
) -> None:
    google.claims = claims
    assert refused(client, google) == reason
    with sessions() as db:
        assert db.scalar(select(User.id)) is None
        assert db.scalar(select(UserIdentity.id)) is None
    [entry] = logins(sessions, AuditOutcome.DENIED)
    assert entry.details == {"provider": "google", "reason": reason, "domain": domain}


@pytest.mark.parametrize(
    "claims",
    [{"aud": "someone-else"}, {"nonce": "not-the-nonce"}, {"iss": "https://evil.test"}],
)
def test_tokens_that_fail_validation_are_refused(
    client: TestClient, google: FakeGoogle, configure: Configure, claims: dict[str, Any]
) -> None:
    google.claims = claims
    assert refused(client, google) == "invalid_token"


def test_token_signed_by_another_key_is_refused(
    client: TestClient, google: FakeGoogle, configure: Configure
) -> None:
    google.sign_with = OTHER_KEY
    assert refused(client, google) == "invalid_token"


def test_replayed_state_is_refused(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    state = start(client, google)
    first = callback(client, state=state, code="code-1")
    assert "#handoff=" in first
    # The same redirect again (e.g. replayed from history or a log).
    client.cookies.clear()
    assert "signin_error=expired" in callback(client, state=state, code="code-1")
    assert logins(sessions, AuditOutcome.DENIED)[-1].details["reason"] == "expired"


def test_state_from_another_browser_is_refused(
    client: TestClient, google: FakeGoogle, configure: Configure
) -> None:
    state = start(client, google)
    client.cookies.clear()  # the callback arrives in a browser that never started it
    assert "signin_error=expired" in callback(client, state=state, code="code-1")


def test_unknown_or_expired_state_is_refused(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    assert "signin_error=expired" in callback(client, state="made-up", code="x")
    state = start(client, google)
    from smriti_backend.auth.models import OidcLoginAttempt

    with sessions.begin() as db:
        db.execute(
            update(OidcLoginAttempt).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert "signin_error=expired" in callback(client, state=state, code="code-1")


def test_cancelled_at_google(client: TestClient, google: FakeGoogle, configure: Configure) -> None:
    state = start(client, google)
    location = callback(client, state=state, error="access_denied")
    assert location.endswith("signin_error=cancelled")


def test_handoff_works_once(client: TestClient, google: FakeGoogle, configure: Configure) -> None:
    tokens = sign_in(client, google)
    again = client.post("/auth/google/complete", json={"handoff": tokens["handoff"]})
    assert again.status_code == 401


def test_not_configured(client: TestClient, google: FakeGoogle, configure: Configure) -> None:
    configure(google_client_id=None)
    response = client.get("/auth/google/start", follow_redirects=False)
    assert response.headers["location"].endswith("signin_error=not_configured")
    assert client.get("/auth/providers").json()["google"] is False


# --- disabled accounts and sessions --------------------------------------------


def test_disabled_user_is_logged_out_at_once_and_cannot_sign_in_again(
    client: TestClient,
    google: FakeGoogle,
    configure: Configure,
    make_actor: MakeActor,
    sessions: sessionmaker[Session],
) -> None:
    tokens = sign_in(client, google)
    asha = me(client, tokens["access_token"])
    admin = make_actor("root", Role.ADMIN)
    url = f"/admin/users/{asha['id']}"
    assert client.patch(url, json={"is_active": False}, headers=admin.headers).status_code == 200

    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 401
    refresh = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refresh.status_code == 401
    assert refused(client, google) == "disabled"


def test_session_ends_after_session_max_hours(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    tokens = sign_in(client, google)
    with sessions() as db:
        row = db.scalars(select(RefreshToken)).one()
        assert row.session_expires_at - row.created_at <= timedelta(hours=8, seconds=5)
    # Refreshing keeps the session's end; once it passes, sign in again.
    body = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).json()
    with sessions.begin() as db:
        ends = {r.session_expires_at for r in db.scalars(select(RefreshToken))}
        assert len(ends) == 1
        db.execute(update(RefreshToken).values(session_expires_at=datetime.now(UTC) - timedelta(1)))
    late = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert late.status_code == 401


def test_access_token_never_outlives_the_session(
    client: TestClient, google: FakeGoogle, configure: Configure
) -> None:
    configure(session_max_hours=0.001)  # 3.6 seconds
    tokens = sign_in(client, google)
    assert tokens["expires_in"] <= 4


# --- password sign-in switch and the emergency admin -----------------------------


def test_providers(
    client: TestClient, configure: Configure, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EKO_RELEASE", "r0041")
    configure(support_email="help@example.com")
    body = client.get("/auth/providers").json()
    # The sign-in footer (14.18): what is running and who to ask, before anyone signs in.
    assert body["version"] and body["release"] == "r0041"
    assert body["support_email"] == "help@example.com"
    assert {k: body[k] for k in ("google", "google_domain", "password")} == {
        "google": True,
        "google_domain": "eko.co.in",
        "password": True,
    }
    configure(password_login_enabled=None)  # empty = off once Google is configured
    assert client.get("/auth/providers").json()["password"] is False


def test_password_off_except_for_the_emergency_admin(
    client: TestClient, configure: Configure, sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    make_actor("root", Role.ADMIN)  # signs in while passwords are still on
    with sessions.begin() as db:
        create_local_user(db, username="bob", password=PASSWORD)
        boss = create_local_user(db, username="it.admin", password=PASSWORD, role=Role.ADMIN)
        boss.email = "it.admin@eko.co.in"
        other_admin = create_local_user(db, username="root2", password=PASSWORD, role=Role.ADMIN)
        other_admin.email = "root2@eko.co.in"
    configure(password_login_enabled=False, break_glass_admin_email="IT.Admin@eko.co.in")

    response = client.post("/auth/login", json={"username": "bob", "password": PASSWORD})
    assert response.status_code == 403
    assert "Sign in with Google" in response.json()["detail"]
    root2 = {"username": "root2", "password": PASSWORD}
    assert client.post("/auth/login", json=root2).status_code == 403
    denied = logins(sessions, AuditOutcome.DENIED)
    assert [d.details["reason"] for d in denied] == ["password sign-in is off"] * 2

    ok = client.post("/auth/login", json={"username": "it.admin@eko.co.in", "password": PASSWORD})
    assert ok.status_code == 200
    assert logins(sessions, AuditOutcome.SUCCESS)[-1].details == {
        "provider": "local",
        "emergency_admin": True,
    }
    headers = {"Authorization": f"Bearer {ok.json()['access_token']}"}
    status = client.get("/admin/status", headers=headers).json()["sign_in"]
    assert status["password"] is False and status["google"] is True
    assert [e["username"] for e in status["emergency_logins"]] == ["it.admin"]


def test_emergency_account_must_be_an_admin(
    client: TestClient, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    with sessions.begin() as db:
        user = create_local_user(db, username="it.admin", password=PASSWORD)
        user.email = "it.admin@eko.co.in"
    configure(password_login_enabled=False, break_glass_admin_email="it.admin@eko.co.in")
    body = {"username": "it.admin", "password": PASSWORD}
    assert client.post("/auth/login", json=body).status_code == 403


# --- roles: self-grant refused, maker-checker ------------------------------------


def test_nobody_changes_their_own_role(
    client: TestClient, configure: Configure, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    make_actor("root", Role.ADMIN)
    admin = make_actor("root2", Role.ADMIN)
    bob = make_actor("bob")
    own = client.patch(f"/admin/users/{admin.id}", json={"role": "member"}, headers=admin.headers)
    assert own.status_code == 403
    # A member cannot make themselves an admin either.
    selfish = client.patch(f"/admin/users/{bob.id}", json={"role": "admin"}, headers=bob.headers)
    assert selfish.status_code == 403
    with sessions() as db:
        denied = db.scalars(
            select(AuditLog).where(
                AuditLog.outcome == AuditOutcome.DENIED, AuditLog.resource_type == "user"
            )
        ).one()
        assert denied.details["reason"] == "own role"
        assert db.get(User, bob.id).role == Role.MEMBER  # type: ignore[union-attr]


def test_role_changes_are_audited_from_and_to(
    client: TestClient, configure: Configure, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    admin = make_actor("root", Role.ADMIN)
    bob = make_actor("bob")
    response = client.patch(f"/admin/users/{bob.id}", json={"role": "admin"}, headers=admin.headers)
    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    with sessions() as db:
        entry = db.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.EDIT, AuditLog.resource_id == str(bob.id)
            )
        ).one()
    assert entry.details == {"role": {"from": "member", "to": "admin"}}


def test_admin_grant_waits_for_a_different_admin(
    client: TestClient, configure: Configure, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    configure(admin_grant_requires_approval=True)
    maker = make_actor("root", Role.ADMIN)
    checker = make_actor("root2", Role.ADMIN)
    bob = make_actor("bob")

    response = client.patch(f"/admin/users/{bob.id}", json={"role": "admin"}, headers=maker.headers)
    assert response.status_code == 202
    assert response.json()["role"] == "member"
    request_id = response.json()["admin_grant_request_id"]
    again = client.patch(f"/admin/users/{bob.id}", json={"role": "admin"}, headers=maker.headers)
    assert again.status_code == 409

    decide = f"/admin/approval-requests/{request_id}/decision"
    approve = {"decision": "approve"}
    assert client.post(decide, json=approve, headers=maker.headers).status_code == 403
    assert client.post(decide, json=approve, headers=bob.headers).status_code == 403
    with sessions() as db:
        assert db.get(User, bob.id).role == Role.MEMBER  # type: ignore[union-attr]

    approved = client.post(decide, json={"decision": "approve"}, headers=checker.headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["result"]["role"] == {"from": "member", "to": "admin"}
    with sessions() as db:
        assert db.get(User, bob.id).role == Role.ADMIN  # type: ignore[union-attr]


def test_a_grant_for_the_checker_themselves_is_refused(
    client: TestClient, configure: Configure, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    """If the person a pending grant is about became an admin some other way, they
    still cannot approve their own grant."""
    configure(admin_grant_requires_approval=True)
    maker = make_actor("root", Role.ADMIN)
    bob = make_actor("bob")
    response = client.patch(f"/admin/users/{bob.id}", json={"role": "admin"}, headers=maker.headers)
    request_id = response.json()["admin_grant_request_id"]
    with sessions.begin() as db:
        db.get(User, bob.id).role = Role.ADMIN  # type: ignore[union-attr]
    decide = f"/admin/approval-requests/{request_id}/decision"
    assert client.post(decide, json={"decision": "approve"}, headers=bob.headers).status_code == 403


def test_google_unreachable_gives_the_friendly_error(
    client: TestClient, google: FakeGoogle, configure: Configure, sessions: sessionmaker[Session]
) -> None:
    import httpx

    state = start(client, google)

    def down(*_args: object, **_kwargs: object) -> dict[str, Any]:
        raise httpx.ConnectError("no route")

    google.exchange_code = down  # type: ignore[method-assign]
    assert "signin_error=google_error" in callback(client, state=state, code="code-1")
    google.discovery = down  # type: ignore[method-assign]
    response = client.get("/auth/google/start", follow_redirects=False)
    assert response.headers["location"].endswith("signin_error=google_error")
    reasons = [e.details.get("error_type") for e in logins(sessions, AuditOutcome.DENIED)]
    assert reasons == ["ConnectError", "ConnectError"]

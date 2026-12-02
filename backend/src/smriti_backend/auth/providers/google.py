"""Google sign-in (plan 3.10): OpenID Connect, authorization code flow with PKCE,
state and nonce. Only accounts of the Workspace domain GOOGLE_ALLOWED_DOMAIN get in.

    begin()   -> Google's authorization URL + a cookie value binding the attempt to
                 this browser. The state (hashed), nonce and PKCE verifier stay on the
                 server (`oidc_login_attempts`), for OIDC_ATTEMPT_MINUTES, used once.
    finish()  -> checks state, cookie and expiry, trades the code (with the client
                 secret and verifier) for an ID token, validates it (signature from
                 Google's keys, issuer, audience, expiry, nonce) and then, from the
                 validated token only: hd == the allowed domain and email_verified.
    resolve_user() -> the identity's user; else the user with the same verified
                 e-mail (linked); else a new member. INITIAL_ADMIN_EMAILS become admins
                 when first linked or created.
    handoff  -> after a good sign-in the browser gets a one-time code (in the URL
                 fragment) that the web app trades for Smriti's own tokens.

Google is reached only through `GoogleHttp` (tests pass a fake). Nothing here logs
tokens, codes or e-mail addresses.
"""

import base64
import hashlib
import hmac
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import OidcLoginAttempt, Role, User, UserIdentity
from smriti_backend.auth.setup_links import username_from_email
from smriti_backend.orgs.models import Organization
from smriti_backend.settings import Settings

PROVIDER = "google"
OIDC_ATTEMPT_MINUTES = 10
HANDOFF_SECONDS = 120
BROWSER_COOKIE = "smriti_google_signin"
GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}

# What the person is told for each refusal (the web app shows it on the login page).
MESSAGES: dict[str, str] = {
    "not_configured": "Google sign-in is not set up yet. Ask an admin.",
    "cancelled": "Google sign-in was cancelled.",
    "expired": "That sign-in attempt expired or was already used. Please try again.",
    "google_error": "Google could not confirm the sign-in. Please try again.",
    "invalid_token": "Google's answer could not be verified. Please try again.",
    "missing_domain": (
        "Personal Google accounts can't sign in. Use your Eko Google account (…@{domain})."
    ),
    "wrong_domain": "Only Eko Google accounts (…@{domain}) can sign in to Smriti.",
    "unverified_email": "This Google account's e-mail address is not verified.",
    "disabled": "Your Smriti account is disabled. Ask an admin to turn it back on.",
    "account_conflict": (
        "This e-mail already belongs to another Smriti account (another Google account "
        "or another organization). Ask an admin."
    ),
}


class GoogleSignInError(Exception):
    def __init__(self, reason: str, domain: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.domain = domain  # the token's hd, for the audit entry (never the e-mail)


def message_for(reason: str, domain: str | None) -> str:
    return MESSAGES.get(reason, MESSAGES["google_error"]).format(domain=domain or "your company")


def sign_in_domains(db: Session, settings: Settings) -> list[str]:
    """Every organization's Google Workspace domain (plan 22.2)."""
    from smriti_backend.orgs import config

    found = {config.sign_in_domain(o, settings) for o in db.scalars(select(Organization))}
    return sorted(d for d in found if d)


class GoogleHttp(Protocol):
    def discovery(self) -> dict[str, Any]: ...

    def exchange_code(self, token_endpoint: str, form: dict[str, str]) -> dict[str, Any]: ...

    def jwks(self, uri: str, *, refresh: bool = False) -> dict[str, Any]: ...


class HttpxGoogle:
    """The real Google: discovery document and signing keys cached for an hour (keys
    fetched again once when a token names an unknown key)."""

    CACHE_SECONDS = 3600

    def __init__(self, discovery_url: str, timeout: float) -> None:
        self._url = discovery_url
        self._timeout = timeout
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _get(self, url: str, refresh: bool) -> dict[str, Any]:
        with self._lock:
            hit = self._cache.get(url)
            if hit and not refresh and time.monotonic() - hit[0] < self.CACHE_SECONDS:
                return hit[1]
        response = httpx.get(url, timeout=self._timeout)
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        with self._lock:
            self._cache[url] = (time.monotonic(), body)
        return body

    def discovery(self) -> dict[str, Any]:
        return self._get(self._url, refresh=False)

    def exchange_code(self, token_endpoint: str, form: dict[str, str]) -> dict[str, Any]:
        response = httpx.post(token_endpoint, data=form, timeout=self._timeout)
        if response.status_code != 200:
            # Google's error body names the problem (e.g. invalid_grant), no secrets.
            raise GoogleSignInError("google_error")
        body: dict[str, Any] = response.json()
        return body

    def jwks(self, uri: str, *, refresh: bool = False) -> dict[str, Any]:
        return self._get(uri, refresh=refresh)


@lru_cache(maxsize=4)
def _http_for(discovery_url: str, timeout: float) -> HttpxGoogle:
    return HttpxGoogle(discovery_url, timeout)


def google_http(settings: Settings) -> GoogleHttp:
    return _http_for(settings.google_discovery_url, settings.google_http_timeout_seconds)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class Begun:
    authorization_url: str
    browser_value: str  # goes into an HttpOnly cookie; only its hash is stored


def begin(db: Session, settings: Settings, http: GoogleHttp) -> Begun:
    if not settings.google_configured:
        raise GoogleSignInError("not_configured")
    now = datetime.now(UTC)
    db.execute(
        delete(OidcLoginAttempt).where(OidcLoginAttempt.created_at < now - timedelta(days=1))
    )
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 characters, within PKCE's 43-128
    browser = secrets.token_urlsafe(32)
    db.add(
        OidcLoginAttempt(
            provider=PROVIDER,
            state_hash=_sha256(state),
            browser_hash=_sha256(browser),
            nonce=nonce,
            code_verifier=verifier,
            expires_at=now + timedelta(minutes=OIDC_ATTEMPT_MINUTES),
        )
    )
    db.flush()
    params = {
        "client_id": settings.google_client_id or "",
        "redirect_uri": settings.google_redirect_uri or "",
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    domains = sign_in_domains(db, settings)
    if len(domains) == 1:  # a hint for Google's account picker only
        params["hd"] = domains[0]
    endpoint = http.discovery()["authorization_endpoint"]
    return Begun(f"{endpoint}?{urlencode(params)}", browser)


def _consume_attempt(db: Session, state: str | None, browser: str | None) -> OidcLoginAttempt:
    """The attempt this state belongs to, used up now. Unknown, already used (a
    replay), expired, or started in another browser = refused."""
    if not state:
        raise GoogleSignInError("expired")
    attempt = db.scalars(
        select(OidcLoginAttempt)
        .where(OidcLoginAttempt.state_hash == _sha256(state))
        .with_for_update()
    ).first()
    if attempt is None or attempt.used_at is not None:
        raise GoogleSignInError("expired")
    attempt.used_at = datetime.now(UTC)
    db.flush()
    if attempt.expires_at <= attempt.used_at:
        raise GoogleSignInError("expired")
    if not browser or not hmac.compare_digest(attempt.browser_hash, _sha256(browser)):
        raise GoogleSignInError("expired")
    return attempt


def validate_id_token(
    id_token: str, settings: Settings, http: GoogleHttp, nonce: str
) -> dict[str, Any]:
    """Signature (Google's published keys), issuer, audience, expiry and nonce. Only
    a token that passes all of them is looked at further."""
    meta = http.discovery()
    try:
        header = jwt.get_unverified_header(id_token)
        kid = header.get("kid")
        keys = http.jwks(meta["jwks_uri"])
        match = [k for k in keys.get("keys", []) if k.get("kid") == kid]
        if not match:
            keys = http.jwks(meta["jwks_uri"], refresh=True)
            match = [k for k in keys.get("keys", []) if k.get("kid") == kid]
        if not match:
            raise GoogleSignInError("invalid_token")
        key = jwt.PyJWK(match[0])
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key.key,
            algorithms=["RS256"],
            audience=settings.google_client_id,
            options={
                "require": ["iss", "sub", "aud", "exp", "iat"],
                "verify_iss": False,  # Google uses two spellings; checked below
            },
            leeway=60,
        )
    except jwt.PyJWTError as exc:
        raise GoogleSignInError("invalid_token") from exc
    if claims.get("iss") not in GOOGLE_ISSUERS | {meta.get("issuer")}:
        raise GoogleSignInError("invalid_token")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, nonce):
        raise GoogleSignInError("invalid_token")
    return claims


def check_workspace_account(
    db: Session, claims: dict[str, Any], settings: Settings
) -> tuple[str, Organization]:
    """The verified e-mail and its organization, if the validated token says it is an
    account of a Workspace domain an organization signs in with (plan 22.2). `hd` is
    set by Google only for Workspace accounts."""
    from smriti_backend.orgs.config import organization_for_domain

    hd = claims.get("hd")
    if not hd:
        raise GoogleSignInError("missing_domain")
    org = organization_for_domain(db, str(hd), settings)
    if org is None:
        raise GoogleSignInError("wrong_domain", domain=str(hd)[:100])
    if claims.get("email_verified") is not True:
        raise GoogleSignInError("unverified_email", domain=str(hd))
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise GoogleSignInError("unverified_email", domain=str(hd))
    return email.strip().lower(), org


def finish(
    db: Session,
    settings: Settings,
    http: GoogleHttp,
    *,
    state: str | None,
    code: str | None,
    error: str | None,
    browser: str | None,
) -> tuple[OidcLoginAttempt, dict[str, Any], str]:
    """Google's redirect back: (the attempt, the validated claims, the verified e-mail)."""
    if not settings.google_configured:
        raise GoogleSignInError("not_configured")
    attempt = _consume_attempt(db, state, browser)
    if error:
        raise GoogleSignInError("cancelled" if error == "access_denied" else "google_error")
    if not code:
        raise GoogleSignInError("google_error")
    meta = http.discovery()
    try:
        tokens = http.exchange_code(
            meta["token_endpoint"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings.google_redirect_uri or "",
                "client_id": settings.google_client_id or "",
                "client_secret": settings.google_client_secret.get_secret_value()
                if settings.google_client_secret
                else "",
                "code_verifier": attempt.code_verifier,
            },
        )
    except httpx.HTTPError as exc:
        raise GoogleSignInError("google_error") from exc
    id_token = tokens.get("id_token")
    if not isinstance(id_token, str):
        raise GoogleSignInError("google_error")
    claims = validate_id_token(id_token, settings, http, attempt.nonce)
    email, org = check_workspace_account(db, claims, settings)
    return attempt, claims, email, org


@dataclass(frozen=True)
class Resolved:
    user: User
    created: bool
    linked: bool
    made_admin: bool


def resolve_user(
    db: Session, settings: Settings, claims: dict[str, Any], email: str, org: Organization
) -> Resolved:
    """The account in `org` (the organization of the token's domain); an identity or
    e-mail that belongs to another organization is refused."""
    from smriti_backend.orgs import config

    domain = config.sign_in_domain(org, settings)
    subject = str(claims["sub"])
    now = datetime.now(UTC)
    identity = db.scalars(
        select(UserIdentity).where(
            UserIdentity.provider == PROVIDER, UserIdentity.subject == subject
        )
    ).first()
    if identity is not None:
        user = db.get(User, identity.user_id)
        assert user is not None  # cascade: an identity never outlives its user
        if user.organization_id != org.id:
            raise GoogleSignInError("account_conflict", domain=domain)
        if not user.is_active:
            raise GoogleSignInError("disabled", domain=domain)
        identity.email = email
        identity.last_login_at = now
        return Resolved(user, created=False, linked=False, made_admin=False)

    created = False
    user = db.scalars(select(User).where(func.lower(User.email) == email)).first()
    if user is not None:
        if user.organization_id != org.id:
            raise GoogleSignInError("account_conflict", domain=domain)
        if not user.is_active:
            raise GoogleSignInError("disabled", domain=domain)
        other = db.scalars(
            select(UserIdentity.id).where(
                UserIdentity.user_id == user.id, UserIdentity.provider == PROVIDER
            )
        ).first()
        if other is not None:
            raise GoogleSignInError("account_conflict", domain=domain)
    else:
        name = str(claims.get("name") or "").strip()[:200] or email.split("@", 1)[0]
        user = User(
            username=username_from_email(db, email),
            display_name=name,
            email=email,
            role=Role.MEMBER,
            is_active=True,
            auth_provider=PROVIDER,
            external_subject=subject,
            password_hash=None,
            organization_id=org.id,
        )
        db.add(user)
        db.flush()
        created = True
    db.add(
        UserIdentity(
            id=uuid.uuid4(),
            user_id=user.id,
            provider=PROVIDER,
            subject=subject,
            email=email,
            last_login_at=now,
        )
    )
    made_admin = False
    if email in config.admin_emails(org, settings) and user.role != Role.ADMIN:
        user.role = Role.ADMIN
        made_admin = True
    db.flush()
    return Resolved(user, created=created, linked=not created, made_admin=made_admin)


def issue_handoff(attempt: OidcLoginAttempt, user: User) -> str:
    raw = secrets.token_urlsafe(32)
    attempt.user_id = user.id
    attempt.handoff_hash = _sha256(raw)
    attempt.handoff_expires_at = datetime.now(UTC) + timedelta(seconds=HANDOFF_SECONDS)
    return raw


def redeem_handoff(db: Session, raw: str) -> User | None:
    """The user a hand-off code was issued for, once, within HANDOFF_SECONDS, if the
    account is still active; else None."""
    attempt = db.scalars(
        select(OidcLoginAttempt)
        .where(OidcLoginAttempt.handoff_hash == _sha256(raw))
        .with_for_update()
    ).first()
    now = datetime.now(UTC)
    if (
        attempt is None
        or attempt.handoff_used_at is not None
        or attempt.handoff_expires_at is None
        or attempt.handoff_expires_at <= now
        or attempt.user_id is None
    ):
        return None
    attempt.handoff_used_at = now
    user = db.get(User, attempt.user_id)
    if user is None or not user.is_active:
        return None
    return user


def linked_user_ids(db: Session) -> set[uuid.UUID]:
    return set(db.scalars(select(UserIdentity.user_id).where(UserIdentity.provider == PROVIDER)))

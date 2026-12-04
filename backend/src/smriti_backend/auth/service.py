"""Provider-independent auth operations: users and token issuing/rotation."""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from smriti_backend.auth.models import RefreshToken, Role, User
from smriti_backend.auth.passwords import hash_password
from smriti_backend.auth.tokens import create_access_token, hash_refresh_token, new_refresh_token
from smriti_backend.settings import Settings

USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")


class InvalidUsernameError(ValueError):
    pass


class UsernameTakenError(ValueError):
    pass


class InvalidRefreshTokenError(Exception):
    pass


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int  # access token lifetime in seconds


def normalize_username(username: str) -> str:
    return username.strip().lower()


def create_local_user(
    session: Session,
    *,
    username: str,
    password: str,
    display_name: str | None = None,
    role: Role = Role.MEMBER,
    organization_id: uuid.UUID | None = None,
) -> User:
    """`organization_id` None: the operator organization (the database default)."""
    username = normalize_username(username)
    if not USERNAME_PATTERN.match(username):
        raise InvalidUsernameError(
            "username must be 2-64 characters: letters, digits, '.', '_' or '-'"
        )
    if session.scalars(select(User.id).where(User.username == username)).first():
        raise UsernameTakenError(f"username {username!r} is already taken")
    user = User(
        username=username,
        display_name=display_name or username,
        role=role,
        auth_provider="local",
        password_hash=hash_password(password),
        is_active=True,
    )
    if organization_id is not None:
        user.organization_id = organization_id
    session.add(user)
    session.flush()
    return user


def issue_tokens(
    session: Session,
    user: User,
    settings: Settings,
    *,
    session_expires_at: datetime | None = None,
    session_id: uuid.UUID | None = None,
    session_started_at: datetime | None = None,
    user_agent: str | None = None,
) -> TokenPair:
    """Start a session for an authenticated user (any identity provider). A new
    sign-in ends SESSION_MAX_HOURS from now; a refresh passes on its session's end,
    so neither token ever outlives the sign-in. A refresh also passes on the session's
    id, start and device (plan 14.13)."""
    now = datetime.now(UTC)
    ends = session_expires_at or now + timedelta(hours=settings.session_max_hours)
    session_id = session_id or uuid.uuid4()
    ttl = min(timedelta(minutes=settings.access_token_ttl_minutes), ends - now)
    refresh = new_refresh_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh),
            expires_at=min(now + timedelta(days=settings.refresh_token_ttl_days), ends),
            session_expires_at=ends,
            session_id=session_id,
            session_started_at=session_started_at or now,
            user_agent=(user_agent or "")[:300] or None,
        )
    )
    access = create_access_token(
        user.id, settings.jwt_secret.get_secret_value(), ttl, session_id=session_id
    )
    return TokenPair(access, refresh, max(int(ttl.total_seconds()), 0))


def rotate_refresh_token(
    session: Session, raw_token: str, settings: Settings
) -> tuple[User, TokenPair]:
    """Exchange a refresh token for a new pair; the old refresh token stops working.

    Presenting an already-used token means it was likely stolen, so every
    session of that user is revoked.
    """
    stored = session.scalars(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(raw_token))
        .with_for_update()
    ).first()
    if stored is None:
        raise InvalidRefreshTokenError("unknown refresh token")
    now = datetime.now(UTC)
    if stored.revoked_at is not None:
        # A token of a session that was signed out (14.13: one device, or everywhere)
        # just stops working. A rotated token presented again while its session still
        # lives on means it was likely stolen: every session of the user ends.
        if stored.session_id is not None and not session_is_live(session, stored.session_id):
            raise InvalidRefreshTokenError("session signed out; sign in again")
        revoke_all_refresh_tokens(session, stored.user_id)
        raise InvalidRefreshTokenError("refresh token reuse detected; all sessions revoked")
    if stored.expires_at <= now or stored.session_expires_at <= now:
        raise InvalidRefreshTokenError("refresh token expired; sign in again")
    user = session.get(User, stored.user_id)
    if user is None or not user.is_active:
        raise InvalidRefreshTokenError("user is inactive")

    stored.revoked_at = now
    return user, issue_tokens(
        session,
        user,
        settings,
        session_expires_at=stored.session_expires_at,
        session_id=stored.session_id,
        session_started_at=stored.session_started_at,
        user_agent=stored.user_agent,
    )


def session_is_live(session: Session, session_id: uuid.UUID) -> bool:
    """A sign-in session lasts while one of its refresh tokens is unrevoked (rotation
    revokes the old one only as it issues the next) and the sign-in has not ended."""
    return (
        session.scalar(
            select(RefreshToken.id)
            .where(
                RefreshToken.session_id == session_id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.session_expires_at > datetime.now(UTC),
            )
            .limit(1)
        )
        is not None
    )


def revoke_all_refresh_tokens(session: Session, user_id: uuid.UUID) -> None:
    session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )

"""Accounts for colleagues without passwords travelling (17.8).

An admin creates an account (one, or many from names and e-mails) with no password.
Smriti makes a one-time set-password link and shows it ONCE to that admin, who
passes it on through Teams or e-mail. The person opens it and chooses their own
password. Nobody else ever sees or types it, and no password goes into chat or
e-mail.

- The link carries a random token in the URL fragment (#token=…), which browsers do
  not send to servers or put in Referer headers; only its SHA-256 is stored.
- Used once; expires after PASSWORD_SETUP_LINK_HOURS; a newer link for the same
  person revokes older ones. Setting the password signs out the person's other
  sessions.
- The same link resets a forgotten password (an admin makes a new one).
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from smriti_backend.auth.models import PasswordSetupLink, Role, User
from smriti_backend.auth.passwords import hash_password
from smriti_backend.auth.service import (
    USERNAME_PATTERN,
    InvalidUsernameError,
    UsernameTakenError,
    normalize_username,
    revoke_all_refresh_tokens,
)
from smriti_backend.auth.tokens import hash_refresh_token, new_refresh_token
from smriti_backend.settings import Settings

# Plain shape check (no mail is sent; the address is for sign-in and the people list).
EMAIL_PATTERN = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class InvalidEmailError(ValueError):
    pass


class EmailTakenError(ValueError):
    pass


class InvalidSetupLinkError(Exception):
    """Unknown, used, revoked or expired link, or the account cannot use one."""


@dataclass(frozen=True)
class IssuedLink:
    token: str  # shown once to the admin; never stored or logged
    expires_at: datetime


def normalize_email(email: str) -> str:
    email = email.strip()
    if not EMAIL_PATTERN.match(email) or len(email) > 254:
        raise InvalidEmailError(f"{email!r} is not an e-mail address")
    return email


def username_from_email(session: Session, email: str) -> str:
    """The part before @, made valid (letters, digits, . _ -), with -2, -3, … when
    taken."""
    base = re.sub(r"[^a-z0-9._-]+", ".", email.split("@", 1)[0].lower()).strip("._-")
    base = (base or "user")[:58]
    if len(base) < 2:
        base = f"{base}.user"
    candidate, n = base, 2
    while session.scalars(select(User.id).where(User.username == candidate)).first():
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def create_invited_user(
    session: Session,
    *,
    display_name: str,
    email: str,
    username: str | None = None,
    role: Role = Role.MEMBER,
    organization_id: uuid.UUID | None = None,
) -> User:
    """A local account with no password yet (it cannot sign in until the person sets
    one through a link), in `organization_id` (None: the operator organization)."""
    email = normalize_email(email)
    if session.scalars(select(User.id).where(func.lower(User.email) == email.lower())).first():
        raise EmailTakenError(f"{email!r} already has an account")
    if username:
        username = normalize_username(username)
        if not USERNAME_PATTERN.match(username):
            raise InvalidUsernameError(
                "username must be 2-64 characters: letters, digits, '.', '_' or '-'"
            )
        if session.scalars(select(User.id).where(User.username == username)).first():
            raise UsernameTakenError(f"username {username!r} is already taken")
    else:
        username = username_from_email(session, email)
    user = User(
        username=username,
        display_name=display_name.strip() or username,
        email=email,
        role=role,
        auth_provider="local",
        password_hash=None,
        is_active=True,
    )
    if organization_id is not None:
        user.organization_id = organization_id
    session.add(user)
    session.flush()
    return user


def issue_link(
    session: Session, user: User, created_by: uuid.UUID | None, settings: Settings
) -> IssuedLink:
    """A new one-time link for a local account; older open links stop working."""
    if user.auth_provider != "local":
        raise InvalidSetupLinkError("this person signs in through an external provider")
    now = datetime.now(UTC)
    session.execute(
        update(PasswordSetupLink)
        .where(
            PasswordSetupLink.user_id == user.id,
            PasswordSetupLink.used_at.is_(None),
            PasswordSetupLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    token = new_refresh_token()  # 32 random bytes, URL-safe
    expires_at = now + timedelta(hours=settings.password_setup_link_hours)
    session.add(
        PasswordSetupLink(
            user_id=user.id,
            token_hash=hash_refresh_token(token),
            created_by=created_by,
            expires_at=expires_at,
        )
    )
    session.flush()
    return IssuedLink(token, expires_at)


def _open_link(session: Session, token: str, lock: bool) -> tuple[PasswordSetupLink, User]:
    stmt = select(PasswordSetupLink).where(
        PasswordSetupLink.token_hash == hash_refresh_token(token.strip())
    )
    link = session.scalars(stmt.with_for_update() if lock else stmt).first()
    if link is None or link.used_at is not None or link.revoked_at is not None:
        raise InvalidSetupLinkError("this link is not valid (used, replaced or unknown)")
    if link.expires_at <= datetime.now(UTC):
        raise InvalidSetupLinkError("this link has expired; ask an admin for a new one")
    user = session.get(User, link.user_id)
    if user is None or not user.is_active or user.auth_provider != "local":
        raise InvalidSetupLinkError("this account cannot set a password")
    return link, user


def check_link(session: Session, token: str) -> tuple[User, datetime]:
    link, user = _open_link(session, token, lock=False)
    return user, link.expires_at


def redeem_link(session: Session, token: str, password: str) -> User:
    """Set the person's password (WeakPasswordError if too weak; the link stays
    usable then), use up the link and sign out their other sessions."""
    link, user = _open_link(session, token, lock=True)
    user.password_hash = hash_password(password)
    now = datetime.now(UTC)
    link.used_at = now
    session.execute(
        update(PasswordSetupLink)
        .where(
            PasswordSetupLink.user_id == user.id,
            PasswordSetupLink.id != link.id,
            PasswordSetupLink.used_at.is_(None),
            PasswordSetupLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    revoke_all_refresh_tokens(session, user.id)
    session.flush()
    return user


def invite_pending(user: User) -> bool:
    """A local account whose person has not chosen a password yet."""
    return user.auth_provider == "local" and user.password_hash is None

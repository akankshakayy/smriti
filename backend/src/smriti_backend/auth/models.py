import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base, str_enum
from smriti_backend.orgs.models import OrgScoped


class Role(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class UiTheme(StrEnum):
    LIGHT = "light"
    DARK = "dark"
    SYSTEM = "system"  # follow the operating system


class User(OrgScoped, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("auth_provider", "external_subject"),
        CheckConstraint("ui_theme IN ('light', 'dark', 'system')", name="ui_theme_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Stored lower-cased; see auth.service.normalize_username.
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    # Optional; unique ignoring case (index uq_users_email_lower). Sign-in accepts it
    # in place of the username. Smriti sends no e-mail.
    email: Mapped[str | None] = mapped_column(String(254))
    role: Mapped[Role] = mapped_column(str_enum(Role, "user_role"), default=Role.MEMBER)
    is_active: Mapped[bool] = mapped_column(default=True)
    # Which identity provider vouches for this user ("local" = password below).
    # An SSO provider sets auth_provider="oidc" and external_subject=<its "sub">.
    auth_provider: Mapped[str] = mapped_column(String(32), default="local")
    external_subject: Mapped[str | None] = mapped_column(String(255))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    # Profile photo in Storage (plan 14.13); PNG, JPEG or WebP.
    avatar_key: Mapped[str | None] = mapped_column(String(300))
    avatar_content_type: Mapped[str | None] = mapped_column(String(32))
    # Light / dark / follow the OS, saved per user (the web app's header toggle).
    ui_theme: Mapped[str] = mapped_column(
        String(8), default=UiTheme.SYSTEM.value, server_default="system"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RefreshToken(OrgScoped, Base):
    """Opaque refresh tokens; only a SHA-256 hash is stored. Rotated on every use."""

    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # When the sign-in this token belongs to ends (SESSION_MAX_HOURS after signing in);
    # rotation carries it over, so refreshing never extends a session.
    session_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # One id per sign-in, carried over on rotation and named in its access tokens
    # (`sid`), so signing a session out ends it at once (plan 14.13). NULL: older rows.
    session_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    session_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The browser's User-Agent at sign-in, shown as the device.
    user_agent: Mapped[str | None] = mapped_column(String(300))


class UserIdentity(OrgScoped, Base):
    """An outside account (today Google) that signs a Smriti user in. Linked the first
    time it signs in: to the user with the same verified e-mail, or a new member."""

    __tablename__ = "user_identities"
    __table_args__ = (UniqueConstraint("provider", "subject"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    # The provider's stable account id (`sub`), never the e-mail.
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OidcLoginAttempt(Base):
    """One "Sign in with Google" attempt: the state (hashed), nonce and PKCE verifier
    kept on the server, bound to the browser by a cookie (hashed), used once and only
    for a few minutes. On success it holds a one-time hand-off code (hashed) the web
    app trades for Smriti's tokens, so no token ever travels in a URL."""

    __tablename__ = "oidc_login_attempts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    browser_hash: Mapped[str] = mapped_column(String(64))
    nonce: Mapped[str] = mapped_column(String(128))
    code_verifier: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    handoff_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    handoff_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handoff_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordSetupLink(OrgScoped, Base):
    """A one-time link that lets a person choose their own password (new accounts,
    or a forgotten password). Only the SHA-256 of its token is stored; the link is
    shown once, to the admin who made it, who passes it on. Used, revoked (a newer
    link) or expired = refused."""

    __tablename__ = "password_setup_links"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

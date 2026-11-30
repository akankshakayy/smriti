import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role, UiTheme
from smriti_backend.auth.passwords import WeakPasswordError
from smriti_backend.auth.providers.local import LocalPasswordProvider
from smriti_backend.auth.service import (
    InvalidRefreshTokenError,
    TokenPair,
    issue_tokens,
    rotate_refresh_token,
)
from smriti_backend.auth.setup_links import InvalidSetupLinkError, check_link, redeem_link

router = APIRouter(prefix="/auth", tags=["auth"])

password_provider = LocalPasswordProvider()


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int

    @classmethod
    def from_pair(cls, pair: TokenPair) -> "TokenResponse":
        return cls(
            access_token=pair.access_token,
            refresh_token=pair.refresh_token,
            expires_in=pair.expires_in,
        )


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    display_name: str
    role: Role
    is_active: bool
    auth_provider: str
    ui_theme: UiTheme = UiTheme.SYSTEM


@router.post("/login", response_model=TokenResponse)
def login(
    body: LoginRequest,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    request: Request,
) -> TokenResponse:
    user = password_provider.authenticate(db, body.username, body.password)
    if user is None:
        record_now(
            factory,
            actor_id=None,
            action=AuditAction.LOGIN,
            resource_type="session",
            outcome=AuditOutcome.FAILED,
            details={"username": body.username.strip().lower()[:64]},
            request=request,
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="invalid username or password")

    pair = issue_tokens(db, user, settings)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.LOGIN,
        resource_type="session",
        details={"provider": password_provider.name},
        request=request,
    )
    db.commit()
    return TokenResponse.from_pair(pair)


class SetupLinkRequest(BaseModel):
    token: str


class SetPasswordRequest(BaseModel):
    token: str
    password: str


class SetupLinkInfo(BaseModel):
    username: str
    display_name: str
    expires_at: datetime


def _link_refused(factory: SessionFactory, request: Request, step: str, why: str) -> None:
    record_now(
        factory,
        actor_id=None,
        action=AuditAction.EDIT,
        resource_type="password_setup_link",
        outcome=AuditOutcome.DENIED,
        details={"step": step, "reason": why},
        request=request,
    )


@router.post("/setup-link/check", response_model=SetupLinkInfo)
def check_setup_link(
    body: SetupLinkRequest, db: DbSession, factory: SessionFactory, request: Request
) -> SetupLinkInfo:
    """Whose link this is (to greet them) and until when it works. No sign-in needed:
    the token is the proof; 404 if it is not valid."""
    try:
        user, expires_at = check_link(db, body.token)
    except InvalidSetupLinkError as exc:
        _link_refused(factory, request, "check", str(exc))
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SetupLinkInfo(
        username=user.username, display_name=user.display_name, expires_at=expires_at
    )


@router.post("/setup-link/password", response_model=SetupLinkInfo)
def set_password_with_link(
    body: SetPasswordRequest, db: DbSession, factory: SessionFactory, request: Request
) -> SetupLinkInfo:
    """The person chooses their own password; the link is then used up and their
    other sessions end. They sign in normally afterwards."""
    try:
        user, expires_at = check_link(db, body.token)
        redeem_link(db, body.token, body.password)
    except InvalidSetupLinkError as exc:
        db.rollback()
        _link_refused(factory, request, "set_password", str(exc))
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WeakPasswordError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="user",
        resource_id=user.id,
        details={"password": "set through a one-time link"},  # never the password
        request=request,
    )
    db.commit()
    return SetupLinkInfo(
        username=user.username, display_name=user.display_name, expires_at=expires_at
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh(body: RefreshRequest, db: DbSession, settings: AppSettings) -> TokenResponse:
    try:
        _user, pair = rotate_refresh_token(db, body.refresh_token, settings)
    except InvalidRefreshTokenError as exc:
        db.commit()  # keep revocations triggered by token reuse
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token") from exc
    db.commit()
    return TokenResponse.from_pair(pair)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


class PreferencesIn(BaseModel):
    ui_theme: UiTheme


@router.put("/me/preferences", response_model=UserOut)
def set_preferences(
    body: PreferencesIn, user: CurrentUser, db: DbSession, request: Request
) -> UserOut:
    """Save my display preferences (light / dark / system)."""
    before = user.ui_theme
    user.ui_theme = body.ui_theme.value
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="user_preferences",
        resource_id=user.id,
        details={"ui_theme": {"from": before, "to": body.ui_theme.value}},
        request=request,
    )
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(user)

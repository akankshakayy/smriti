import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role, UiTheme
from smriti_backend.auth.providers.local import LocalPasswordProvider
from smriti_backend.auth.service import (
    InvalidRefreshTokenError,
    TokenPair,
    issue_tokens,
    rotate_refresh_token,
)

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

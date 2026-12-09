import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from httpx import HTTPError
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import Role, UiTheme, User
from smriti_backend.auth.passwords import WeakPasswordError
from smriti_backend.auth.providers import google
from smriti_backend.auth.providers.local import LocalPasswordProvider
from smriti_backend.auth.service import (
    InvalidRefreshTokenError,
    TokenPair,
    issue_tokens,
    rotate_refresh_token,
)
from smriti_backend.auth.setup_links import InvalidSetupLinkError, check_link, redeem_link
from smriti_backend.settings import Settings
from smriti_backend.version import app_version, release

router = APIRouter(prefix="/auth", tags=["auth"])

password_provider = LocalPasswordProvider()


def is_emergency_admin(user: User, settings: Settings) -> bool:
    """The one account allowed a password while password sign-in is off: the active
    admin whose e-mail is BREAK_GLASS_ADMIN_EMAIL."""
    wanted = (settings.break_glass_admin_email or "").strip().lower()
    return bool(
        wanted
        and user.email
        and user.email.strip().lower() == wanted
        and user.role == Role.ADMIN
        and user.is_active
    )


def get_google_http(settings: AppSettings) -> google.GoogleHttp:
    return google.google_http(settings)


GoogleHttpDep = Annotated[google.GoogleHttp, Depends(get_google_http)]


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
    # A profile photo is set (GET /me/photo), plan 14.13; read from users.avatar_key.
    has_photo: bool = Field(default=False, validation_alias=AliasChoices("has_photo", "avatar_key"))

    # Changes with every new photo (14.16): screens fetch /me/photo?v=<this>.
    photo_version: str | None = Field(
        default=None, validation_alias=AliasChoices("photo_version", "avatar_key")
    )

    @field_validator("has_photo", mode="before")
    @classmethod
    def _photo(cls, value: object) -> bool:
        return bool(value)

    @field_validator("photo_version", mode="before")
    @classmethod
    def _version(cls, value: object) -> str | None:
        if not value:
            return None
        return str(value).rsplit("photo-", 1)[-1]


class ProvidersOut(BaseModel):
    google: bool
    # The Workspace domain to name on the login page; None when several
    # organizations sign in here (the page then says "your work Google account").
    google_domain: str | None
    password: bool
    # For the sign-in page's footer (14.18): what is running and who to ask for help.
    version: str = ""
    release: str | None = None
    support_email: str | None = None


@router.get("/providers", response_model=ProvidersOut)
def providers(db: DbSession, settings: AppSettings) -> ProvidersOut:
    """How people can sign in (the login page asks before anyone is signed in).
    password=false: only the emergency admin account may still use a password."""
    domains = google.sign_in_domains(db, settings)
    return ProvidersOut(
        google=settings.google_configured,
        google_domain=domains[0] if len(domains) == 1 else None,
        password=settings.password_login_on,
        version=app_version(),
        release=release(),
        support_email=settings.support_email,
    )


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

    emergency = is_emergency_admin(user, settings)
    if not settings.password_login_on and not emergency:
        db.rollback()
        record_now(
            factory,
            actor_id=user.id,
            action=AuditAction.LOGIN,
            resource_type="session",
            outcome=AuditOutcome.DENIED,
            details={"provider": password_provider.name, "reason": "password sign-in is off"},
            request=request,
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Password sign-in is turned off. Use Sign in with Google.",
        )

    pair = issue_tokens(db, user, settings, user_agent=request.headers.get("user-agent"))
    record(
        db,
        actor_id=user.id,
        action=AuditAction.LOGIN,
        resource_type="session",
        # emergency_admin: listed on the Status page (plan 3.10).
        details={"provider": password_provider.name, "emergency_admin": emergency},
        request=request,
    )
    db.commit()
    return TokenResponse.from_pair(pair)


# --- Google sign-in (plan 3.10) -------------------------------------------------


def _web_url(settings: Settings, path: str) -> str:
    return f"{settings.public_base_url or ''}{path}"


def _google_refused(
    factory: SessionFactory,
    settings: Settings,
    request: Request,
    exc: google.GoogleSignInError,
    actor_id: uuid.UUID | None = None,
    cause: Exception | None = None,
) -> RedirectResponse:
    details: dict[str, object] = {
        "provider": google.PROVIDER,
        "reason": exc.reason,
        "domain": exc.domain,
    }
    cause = cause or exc.__cause__
    if cause is not None:
        details["error_type"] = type(cause).__name__  # the type only, never the text
    record_now(
        factory,
        actor_id=actor_id,
        action=AuditAction.LOGIN,
        resource_type="session",
        outcome=AuditOutcome.DENIED,
        details=details,
        request=request,
    )
    response = RedirectResponse(
        _web_url(settings, f"/?signin_error={exc.reason}"), status.HTTP_303_SEE_OTHER
    )
    response.delete_cookie(google.BROWSER_COOKIE)
    return response


@router.get("/google/start")
def google_start(
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    http: GoogleHttpDep,
    request: Request,
) -> RedirectResponse:
    """The "Sign in with Google" button: off to Google's account picker."""
    try:
        begun = google.begin(db, settings, http)
    except google.GoogleSignInError as exc:
        db.rollback()
        return _google_refused(factory, settings, request, exc)
    except (HTTPError, ValueError, KeyError) as exc:  # Google unreachable or odd reply
        db.rollback()
        return _google_refused(
            factory, settings, request, google.GoogleSignInError("google_error"), cause=exc
        )
    db.commit()
    response = RedirectResponse(begun.authorization_url, status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        google.BROWSER_COOKIE,
        begun.browser_value,
        max_age=google.OIDC_ATTEMPT_MINUTES * 60,
        httponly=True,
        secure=(settings.public_base_url or "").startswith("https://"),
        samesite="lax",  # sent on Google's top-level redirect back
    )
    return response


@router.get("/google/callback")
def google_callback(
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    http: GoogleHttpDep,
    request: Request,
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Google sends the browser back here. A good sign-in goes on to the web app with
    a one-time hand-off code in the URL fragment; a refused one to the login page with
    the reason. Every outcome is audited (never the e-mail or any token)."""
    browser = request.cookies.get(google.BROWSER_COOKIE)
    try:
        attempt, claims, email, org = google.finish(
            db, settings, http, state=state, code=code, error=error, browser=browser
        )
        db.commit()  # the attempt is used up whatever happens next (no replay)
        resolved = google.resolve_user(db, settings, claims, email, org)
    except google.GoogleSignInError as exc:
        db.commit()  # keep the attempt marked as used
        return _google_refused(factory, settings, request, exc)
    except (HTTPError, ValueError, KeyError) as exc:  # Google unreachable or odd reply
        db.commit()
        return _google_refused(
            factory, settings, request, google.GoogleSignInError("google_error"), cause=exc
        )
    user = resolved.user
    handoff = google.issue_handoff(attempt, user)
    if resolved.created:
        record(
            db,
            actor_id=user.id,
            action=AuditAction.CREATE,
            resource_type="user",
            resource_id=user.id,
            details={"provider": google.PROVIDER, "username": user.username, "role": "member"},
            request=request,
        )
    if resolved.made_admin:
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type="user",
            resource_id=user.id,
            details={
                "role": {"from": "member", "to": "admin"},
                "source": "INITIAL_ADMIN_EMAILS",
            },
            request=request,
        )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.LOGIN,
        resource_type="session",
        details={
            "provider": google.PROVIDER,
            "created": resolved.created,
            "linked": resolved.linked,
        },
        request=request,
    )
    db.commit()
    response = RedirectResponse(
        _web_url(settings, f"/signin/google#handoff={handoff}"), status.HTTP_303_SEE_OTHER
    )
    response.delete_cookie(google.BROWSER_COOKIE)
    return response


class HandoffRequest(BaseModel):
    handoff: str


@router.post("/google/complete", response_model=TokenResponse)
def google_complete(
    body: HandoffRequest, db: DbSession, settings: AppSettings, request: Request
) -> TokenResponse:
    """The web app trades the one-time hand-off code for Smriti's tokens."""
    user = google.redeem_handoff(db, body.handoff)
    if user is None:
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="sign-in expired; try again")
    pair = issue_tokens(db, user, settings, user_agent=request.headers.get("user-agent"))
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

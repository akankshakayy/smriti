from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from smriti_backend.api.deps import AppSettings, DbSession
from smriti_backend.auth.models import Role, User
from smriti_backend.auth.service import session_is_live
from smriti_backend.auth.tokens import InvalidTokenError, decode_access_token

_bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    db: DbSession,
    settings: AppSettings,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise _unauthorized("not authenticated")
    try:
        claims = decode_access_token(
            credentials.credentials, settings.jwt_secret.get_secret_value()
        )
    except InvalidTokenError as exc:
        raise _unauthorized("invalid or expired token") from exc
    # Looked up on every request so deactivation and role changes apply immediately.
    user = db.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise _unauthorized("invalid or expired token")
    # A session signed out (one device, or everywhere) ends at once (plan 14.13).
    if claims.session_id is not None and not session_is_live(db, claims.session_id):
        raise _unauthorized("signed out")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> User:
    if user.role != Role.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin role required")
    return user


AdminUser = Annotated[User, Depends(require_admin)]

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.auth.models import Role, User
from smriti_backend.auth.passwords import WeakPasswordError, hash_password
from smriti_backend.auth.router import UserOut
from smriti_backend.auth.service import (
    InvalidUsernameError,
    UsernameTakenError,
    create_local_user,
    revoke_all_refresh_tokens,
)

router = APIRouter(prefix="/admin/users", tags=["admin"])


class CreateUserRequest(BaseModel):
    username: str
    password: str
    display_name: str | None = Field(default=None, max_length=200)
    role: Role = Role.MEMBER


class UpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = None


def _get_user(db: DbSession, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="user not found")
    return user


def _active_admin_count(db: DbSession) -> int:
    stmt = select(func.count()).where(User.role == Role.ADMIN, User.is_active.is_(True))
    return db.scalar(stmt) or 0


@router.get("", response_model=list[UserOut])
def list_users(admin: AdminUser, db: DbSession, request: Request) -> list[UserOut]:
    users = db.scalars(select(User).order_by(User.username)).all()
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="user",
        details={"count": len(users)},
        request=request,
    )
    db.commit()
    return [UserOut.model_validate(u) for u in users]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    body: CreateUserRequest, admin: AdminUser, db: DbSession, request: Request
) -> UserOut:
    try:
        user = create_local_user(
            db,
            username=body.username,
            password=body.password,
            display_name=body.display_name,
            role=body.role,
        )
    except UsernameTakenError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (InvalidUsernameError, WeakPasswordError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.CREATE,
        resource_type="user",
        resource_id=user.id,
        details={"username": user.username, "role": user.role.value},
        request=request,
    )
    db.commit()
    return UserOut.model_validate(user)


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID,
    body: UpdateUserRequest,
    admin: AdminUser,
    db: DbSession,
    request: Request,
) -> UserOut:
    user = _get_user(db, user_id)
    changes: dict[str, object] = {}

    removes_admin = (
        user.role == Role.ADMIN
        and user.is_active
        and ((body.role is not None and body.role != Role.ADMIN) or body.is_active is False)
    )
    if removes_admin and _active_admin_count(db) <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="cannot remove the last active admin")

    if body.display_name is not None:
        user.display_name = body.display_name
        changes["display_name"] = body.display_name
    if body.role is not None and body.role != user.role:
        user.role = body.role
        changes["role"] = body.role.value
    if body.is_active is not None and body.is_active != user.is_active:
        user.is_active = body.is_active
        changes["is_active"] = body.is_active
        if not body.is_active:
            revoke_all_refresh_tokens(db, user.id)
    if body.password is not None:
        if user.auth_provider != "local":
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="user signs in through an external provider"
            )
        try:
            user.password_hash = hash_password(body.password)
        except WeakPasswordError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        revoke_all_refresh_tokens(db, user.id)
        changes["password"] = "reset"  # never log the password itself

    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="user",
        resource_id=user.id,
        details=changes,
        request=request,
    )
    db.commit()
    return UserOut.model_validate(user)

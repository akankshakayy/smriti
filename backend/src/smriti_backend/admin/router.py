import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from smriti_backend.api.deps import AppSettings, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth import admin_grant
from smriti_backend.auth.dependencies import AdminUser
from smriti_backend.auth.models import Role, User
from smriti_backend.auth.passwords import WeakPasswordError, hash_password
from smriti_backend.auth.providers.google import linked_user_ids
from smriti_backend.auth.router import UserOut
from smriti_backend.auth.service import (
    InvalidUsernameError,
    UsernameTakenError,
    create_local_user,
    revoke_all_refresh_tokens,
)
from smriti_backend.auth.setup_links import (
    EmailTakenError,
    InvalidEmailError,
    InvalidSetupLinkError,
    create_invited_user,
    invite_pending,
    issue_link,
)
from smriti_backend.governance.workflow import file_request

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


class AdminUserOut(UserOut):
    email: str | None = None
    # Invited, has not chosen a password yet (cannot sign in until they do).
    invite_pending: bool = False
    # Signs in with Google (an identity is linked).
    google: bool = False

    @classmethod
    def of(cls, user: User, google: bool = False) -> "AdminUserOut":
        out = cls.model_validate(user)
        out.invite_pending = invite_pending(user) and not google
        out.google = google
        return out


class UserChangeOut(UserOut):
    # Set when making this person an admin waits for another admin's approval (202).
    admin_grant_request_id: uuid.UUID | None = None


class InviteRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    username: str | None = None  # default: the part of the e-mail before @
    role: Role = Role.MEMBER


class BulkPerson(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)


class BulkInviteRequest(BaseModel):
    people: list[BulkPerson] = Field(min_length=1, max_length=200)
    role: Role = Role.MEMBER


class SetupLinkOut(BaseModel):
    """The token is shown here once; the web app turns it into the link
    (<app>/set-password#token=…). Smriti keeps only its hash."""

    user: AdminUserOut
    setup_token: str
    expires_at: datetime


class BulkInviteRow(BaseModel):
    display_name: str
    email: str
    created: bool
    error: str | None = None
    result: SetupLinkOut | None = None


def _invite(
    db: DbSession,
    admin: User,
    settings: AppSettings,
    request: Request,
    *,
    display_name: str,
    email: str,
    username: str | None,
    role: Role,
    bulk: bool,
) -> SetupLinkOut:
    user = create_invited_user(
        db,
        display_name=display_name,
        email=email,
        username=username,
        role=role,
        organization_id=admin.organization_id,
    )
    link = issue_link(db, user, admin.id, settings)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.CREATE,
        resource_type="user",
        resource_id=user.id,
        # Never the token; the e-mail only as "set".
        details={
            "username": user.username,
            "role": user.role.value,
            "invited": True,
            "email": "set",
            "bulk": bulk,
            "setup_link_expires_at": link.expires_at.isoformat(),
        },
        request=request,
    )
    return SetupLinkOut(
        user=AdminUserOut.of(user), setup_token=link.token, expires_at=link.expires_at
    )


def _get_user(db: DbSession, admin: User, user_id: uuid.UUID) -> User:
    """A user of the admin's organization (another organization's: 404)."""
    user = db.get(User, user_id)
    if user is None or user.organization_id != admin.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="user not found")
    return user


def _active_admin_count(db: DbSession, organization_id: uuid.UUID) -> int:
    stmt = select(func.count()).where(
        User.role == Role.ADMIN,
        User.is_active.is_(True),
        User.organization_id == organization_id,
    )
    return db.scalar(stmt) or 0


@router.get("", response_model=list[AdminUserOut])
def list_users(admin: AdminUser, db: DbSession, request: Request) -> list[AdminUserOut]:
    users = db.scalars(
        select(User).where(User.organization_id == admin.organization_id).order_by(User.username)
    ).all()
    google = linked_user_ids(db)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="user",
        details={"count": len(users)},
        request=request,
    )
    db.commit()
    return [AdminUserOut.of(u, google=u.id in google) for u in users]


@router.post("/invite", response_model=SetupLinkOut, status_code=status.HTTP_201_CREATED)
def invite_user(
    body: InviteRequest,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> SetupLinkOut:
    """A colleague's account with no password, and a one-time link for them to set
    their own (shown once, here)."""
    try:
        out = _invite(
            db,
            admin,
            settings,
            request,
            display_name=body.display_name,
            email=body.email,
            username=body.username,
            role=body.role,
            bulk=False,
        )
    except (UsernameTakenError, EmailTakenError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (InvalidUsernameError, InvalidEmailError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    db.commit()
    return out


@router.post("/invite/bulk", response_model=list[BulkInviteRow])
def invite_users(
    body: BulkInviteRequest,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> list[BulkInviteRow]:
    """Many accounts from names and e-mails. Each row stands alone: one that fails
    (e-mail already used, not an e-mail) is reported and the rest are created."""
    rows: list[BulkInviteRow] = []
    seen: set[str] = set()
    for person in body.people:
        row = BulkInviteRow(display_name=person.display_name, email=person.email, created=False)
        key = person.email.strip().lower()
        if key in seen:
            row.error = "listed twice"
            rows.append(row)
            continue
        seen.add(key)
        try:
            with db.begin_nested():
                row.result = _invite(
                    db,
                    admin,
                    settings,
                    request,
                    display_name=person.display_name,
                    email=person.email,
                    username=None,
                    role=body.role,
                    bulk=True,
                )
            row.created = True
        except (UsernameTakenError, EmailTakenError, InvalidUsernameError, InvalidEmailError) as e:
            row.error = str(e)
        rows.append(row)
    db.commit()
    return rows


@router.post("/{user_id}/setup-link", response_model=SetupLinkOut)
def new_setup_link(
    user_id: uuid.UUID,
    admin: AdminUser,
    db: DbSession,
    settings: AppSettings,
    request: Request,
) -> SetupLinkOut:
    """A fresh one-time link (the first one expired, or a forgotten password). Older
    links stop working. The current password keeps working until the link is used."""
    user = _get_user(db, admin, user_id)
    if not user.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="reactivate the account first")
    try:
        link = issue_link(db, user, admin.id, settings)
    except InvalidSetupLinkError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="user",
        resource_id=user.id,
        details={"setup_link": "issued", "expires_at": link.expires_at.isoformat()},
        request=request,
    )
    db.commit()
    return SetupLinkOut(
        user=AdminUserOut.of(user), setup_token=link.token, expires_at=link.expires_at
    )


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
            organization_id=admin.organization_id,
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


@router.patch("/{user_id}", response_model=UserChangeOut)
def update_user(
    user_id: uuid.UUID,
    body: UpdateUserRequest,
    admin: AdminUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    request: Request,
    response: Response,
) -> UserChangeOut:
    """Change a person's name, role or whether they can sign in. Every role change is
    audited (from, to). Nobody changes their own role. With
    ADMIN_GRANT_REQUIRES_APPROVAL, making someone an admin files a maker-checker
    request (202) that a different admin approves at /admin/approval-requests."""
    user = _get_user(db, admin, user_id)
    changes: dict[str, object] = {}

    removes_admin = (
        user.role == Role.ADMIN
        and user.is_active
        and ((body.role is not None and body.role != Role.ADMIN) or body.is_active is False)
    )
    if removes_admin and _active_admin_count(db, admin.organization_id) <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="cannot remove the last active admin")

    role_change = body.role is not None and body.role != user.role
    if role_change and user.id == admin.id:
        record_now(
            factory,
            actor_id=admin.id,
            action=AuditAction.EDIT,
            resource_type="user",
            resource_id=user.id,
            outcome=AuditOutcome.DENIED,
            details={"reason": "own role", "role": {"from": user.role.value, "to": body.role}},
            request=request,
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="you cannot change your own role")

    grant_request = None
    if role_change and body.role == Role.ADMIN and settings.admin_grant_requires_approval:
        if not user.is_active:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="reactivate the account first")
        if admin_grant.pending_grant(db, user.id) is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="a request to make them an admin is waiting"
            )
        grant_request = file_request(db, admin_grant.KIND, {"user_id": str(user.id)}, admin)
        record(
            db,
            actor_id=admin.id,
            action=AuditAction.CREATE,
            resource_type="approval_request",
            resource_id=grant_request.id,
            details={"kind": admin_grant.KIND, "user_id": str(user.id)},
            request=request,
        )
        role_change = False

    if body.display_name is not None:
        user.display_name = body.display_name
        changes["display_name"] = body.display_name
    if role_change and body.role is not None:
        changes["role"] = {"from": user.role.value, "to": body.role.value}
        user.role = body.role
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

    if changes:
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
    out = UserChangeOut.model_validate(user)
    if grant_request is not None:
        out.admin_grant_request_id = grant_request.id
        response.status_code = status.HTTP_202_ACCEPTED
    return out

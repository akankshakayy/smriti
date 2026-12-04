"""Organization settings (plan 22.2).

    GET    /organization              anyone signed in: name and branding
    GET    /organization/logo         anyone signed in: the logo image
    GET    /admin/organization        admins: every setting, its effective value and
                                      where it comes from (the organization, or the
                                      install's default for the operator)
    PATCH  /admin/organization        admins: name, brand, admin e-mails, retention;
                                      operator admins also the sign-in domain and the
                                      cloud allow-list (a tenant admin setting a domain
                                      could take over another company's sign-ins; cloud
                                      use is a rule-1 approval)
    PUT    /admin/organization/logo   admins: PNG / JPEG / WebP, at most 256 KB
    DELETE /admin/organization/logo

Every change is audited with what changed (e-mail addresses as counts only).
"""

import re
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from smriti_backend.api.deps import AppSettings, AppStorage, DbSession, SessionFactory
from smriti_backend.audit.logger import record, record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.dependencies import AdminUser, CurrentUser
from smriti_backend.conversations.models import Conversation
from smriti_backend.orgs import config
from smriti_backend.orgs.models import Organization
from smriti_backend.orgs.scope import organization_of

router = APIRouter(tags=["organization"])

LOGO_MAX_BYTES = 256 * 1024
# Raster only (an SVG can carry script); checked by content, not by the name.
LOGO_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
}
DOMAIN = re.compile(r"^(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class BrandingOut(BaseModel):
    id: uuid.UUID
    name: str
    brand_name: str
    has_logo: bool
    # The organization that runs this install: its admins see install-wide pages.
    is_operator: bool


def _branding(org: Organization) -> BrandingOut:
    return BrandingOut(
        id=org.id,
        name=org.name,
        brand_name=config.brand_name(org),
        has_logo=bool(org.logo_key),
        is_operator=org.is_operator,
    )


@router.get("/organization", response_model=BrandingOut)
def my_organization(user: CurrentUser, db: DbSession) -> BrandingOut:
    return _branding(organization_of(db, user))


@router.get("/organization/logo")
def logo(user: CurrentUser, db: DbSession, storage: AppStorage) -> Response:
    org = organization_of(db, user)
    if not org.logo_key or not org.logo_content_type:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no logo")
    with storage.open(org.logo_key) as f:
        data = f.read()
    return Response(
        data,
        media_type=org.logo_content_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


class Setting(BaseModel):
    value: Any
    # "organization": set here; "install": the install's env default (operator
    # only); "none": not set.
    source: str


OPERATOR_FIELDS = ("sign_in_domain", "cloud_allowed_recordings", "cloud_llm_all_meetings")


class OrganizationOut(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    is_operator: bool
    brand_name: Setting
    has_logo: bool
    sign_in_domain: Setting
    admin_emails: Setting
    retention_days: Setting
    summary_language: Setting
    retention_enforced: bool = False  # nothing deletes by age yet
    cloud_allowed_recordings: Setting
    # 10.35: Claude may run the LLM steps of every meeting (development only; the
    # product owner's temporary decision); speech-to-text stays on premises.
    cloud_llm_all_meetings: Setting
    # Fields only operator admins may change.
    operator_only: list[str] = list(OPERATOR_FIELDS)


def _setting(own: object, effective: object, operator: bool) -> Setting:
    if own is not None:
        return Setting(value=effective, source="organization")
    if operator and effective:
        return Setting(value=effective, source="install")
    return Setting(value=None, source="none")


def _out(org: Organization, settings: AppSettings) -> OrganizationOut:
    op = org.is_operator
    return OrganizationOut(
        id=org.id,
        slug=org.slug,
        name=org.name,
        is_operator=op,
        brand_name=_setting(org.brand_name, config.brand_name(org), True),
        has_logo=bool(org.logo_key),
        sign_in_domain=_setting(org.sign_in_domain, config.sign_in_domain(org, settings), op),
        admin_emails=_setting(org.admin_emails, sorted(config.admin_emails(org, settings)), op),
        retention_days=_setting(org.retention_days, org.retention_days, False),
        summary_language=_setting(
            org.summary_language, config.summary_language(org, settings), True
        ),
        cloud_allowed_recordings=_setting(
            org.cloud_allowed_recordings,
            sorted(str(c) for c in config.cloud_allowed(org, settings)),
            op,
        ),
        cloud_llm_all_meetings=Setting(
            value=config.cloud_llm_all_meetings(org, settings),
            source="organization"
            if org.cloud_llm_all_meetings is not None
            else ("install" if op else "none"),
        ),
    )


@router.get("/admin/organization", response_model=OrganizationOut)
def get_organization(
    admin: AdminUser, db: DbSession, settings: AppSettings, request: Request
) -> OrganizationOut:
    org = organization_of(db, admin)
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.READ,
        resource_type="organization",
        resource_id=org.id,
        request=request,
    )
    db.commit()
    return _out(org, settings)


class OrganizationUpdate(BaseModel):
    """Leave a field out to keep it; null clears it (back to the default)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    brand_name: str | None = Field(default=None, max_length=100)
    admin_emails: list[str] | None = Field(default=None, max_length=200)
    retention_days: int | None = Field(default=None, ge=1, le=36500)
    # Summaries and action points (10.18); null = English (SUMMARY_LANGUAGE).
    summary_language: Literal["English", "Hindi"] | None = None
    sign_in_domain: str | None = Field(default=None, max_length=253)
    cloud_allowed_recordings: list[uuid.UUID] | None = Field(default=None, max_length=10000)
    # 10.35; null = the install's default (CLOUD_LLM_ALL_MEETINGS, operator only).
    cloud_llm_all_meetings: bool | None = None

    @field_validator("admin_emails")
    @classmethod
    def _emails(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = sorted({v.strip().lower() for v in value if v.strip()})
        bad = [v for v in cleaned if not EMAIL.match(v)]
        if bad:
            raise ValueError(f"{len(bad)} entr(ies) are not e-mail addresses")
        return cleaned

    @field_validator("sign_in_domain")
    @classmethod
    def _domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if not DOMAIN.match(value):
            raise ValueError("not a domain name (e.g. example.com)")
        return value

    @field_validator("brand_name")
    @classmethod
    def _brand(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


@router.patch("/admin/organization", response_model=OrganizationOut)
def update_organization(
    body: OrganizationUpdate,
    admin: AdminUser,
    db: DbSession,
    factory: SessionFactory,
    settings: AppSettings,
    request: Request,
) -> OrganizationOut:
    org = db.get(Organization, admin.organization_id)
    assert org is not None
    fields = body.model_fields_set
    operator_fields = fields & set(OPERATOR_FIELDS)
    if operator_fields and config.operator(db).id != org.id:
        record_now(
            factory,
            actor_id=admin.id,
            action=AuditAction.EDIT,
            resource_type="organization",
            resource_id=org.id,
            outcome=AuditOutcome.DENIED,
            details={"fields": sorted(operator_fields), "reason": "operator only"},
            request=request,
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="the sign-in domain and the cloud settings are set by the operator",
        )
    if "name" in fields and body.name is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="a name is needed")

    changes: dict[str, Any] = {}
    if "sign_in_domain" in fields and body.sign_in_domain is not None:
        taken = db.scalar(
            select(Organization.id).where(
                func.lower(Organization.sign_in_domain) == body.sign_in_domain,
                Organization.id != org.id,
            )
        )
        if taken is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="another organization signs in with it"
            )
    if "cloud_allowed_recordings" in fields and body.cloud_allowed_recordings:
        wanted = set(body.cloud_allowed_recordings)
        own = set(
            db.scalars(
                select(Conversation.id).where(
                    Conversation.id.in_(wanted), Conversation.organization_id == org.id
                )
            )
        )
        if wanted - own:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{len(wanted - own)} id(s) are not meetings of this organization",
            )
    for field in ("name", "brand_name", "retention_days", "summary_language", "sign_in_domain"):
        if field in fields:
            before, after = getattr(org, field), getattr(body, field)
            if before != after:
                setattr(org, field, after)
                changes[field] = {"from": before, "to": after}
    if "admin_emails" in fields:
        before_n = None if org.admin_emails is None else len(org.admin_emails)
        org.admin_emails = body.admin_emails
        after_emails = None if body.admin_emails is None else len(body.admin_emails)
        changes["admin_emails"] = {"from": before_n, "to": after_emails}
    if "cloud_allowed_recordings" in fields:
        before_n = (
            None if org.cloud_allowed_recordings is None else len(org.cloud_allowed_recordings)
        )
        org.cloud_allowed_recordings = (
            None
            if body.cloud_allowed_recordings is None
            else sorted(set(body.cloud_allowed_recordings), key=str)
        )
        after_n = (
            None if org.cloud_allowed_recordings is None else len(org.cloud_allowed_recordings)
        )
        changes["cloud_allowed_recordings"] = {"from": before_n, "to": after_n}
    if "cloud_llm_all_meetings" in fields:
        before_on = config.cloud_llm_all_meetings(org, settings)
        org.cloud_llm_all_meetings = body.cloud_llm_all_meetings
        after_on = config.cloud_llm_all_meetings(org, settings)
        changes["cloud_llm_all_meetings"] = {
            "from": before_on,
            "to": after_on,
            "source": "organization" if body.cloud_llm_all_meetings is not None else "install",
        }
    if changes:
        record(
            db,
            actor_id=admin.id,
            action=AuditAction.EDIT,
            resource_type="organization",
            resource_id=org.id,
            details=changes,
            request=request,
        )
    db.commit()
    db.refresh(org)
    return _out(org, settings)


def _sniff(data: bytes) -> str | None:
    for content_type, signatures in LOGO_SIGNATURES.items():
        if any(data.startswith(sig) for sig in signatures):
            if content_type == "image/webp" and data[8:12] != b"WEBP":
                continue
            return content_type
    return None


@router.put("/admin/organization/logo", response_model=BrandingOut)
def put_logo(
    file: Annotated[UploadFile, File()],
    admin: AdminUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
) -> BrandingOut:
    data = file.file.read(LOGO_MAX_BYTES + 1)
    if len(data) > LOGO_MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="at most 256 KB")
    content_type = _sniff(data)
    if content_type is None:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="PNG, JPEG or WebP only")
    org = db.get(Organization, admin.organization_id)
    assert org is not None
    key = f"organizations/{org.id}/logo-{uuid.uuid4().hex}"
    storage.save(key, data)
    old = org.logo_key
    org.logo_key, org.logo_content_type = key, content_type
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.EDIT,
        resource_type="organization",
        resource_id=org.id,
        details={"logo": {"bytes": len(data), "type": content_type}},
        request=request,
    )
    db.commit()
    if old:
        storage.delete(old)
    return _branding(org)


@router.delete("/admin/organization/logo", status_code=status.HTTP_204_NO_CONTENT)
def delete_logo(admin: AdminUser, db: DbSession, storage: AppStorage, request: Request) -> None:
    org = db.get(Organization, admin.organization_id)
    assert org is not None
    old = org.logo_key
    org.logo_key = org.logo_content_type = None
    record(
        db,
        actor_id=admin.id,
        action=AuditAction.DELETE,
        resource_type="organization",
        resource_id=org.id,
        details={"logo": "removed"},
        request=request,
    )
    db.commit()
    if old:
        storage.delete(old)

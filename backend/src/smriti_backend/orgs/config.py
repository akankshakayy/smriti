"""Per-organization settings (plan 22.2) with the install's env values as the
operator organization's defaults. Another organization gets only what it set
itself: nothing falls through from the operator (fail closed).

| Organization setting       | Operator default (env)        |
|----------------------------|-------------------------------|
| sign_in_domain             | GOOGLE_ALLOWED_DOMAIN         |
| admin_emails               | INITIAL_ADMIN_EMAILS          |
| cloud_allowed_recordings   | CLOUD_ALLOWED_RECORDINGS (+ CLOUD_ALLOWED_FROM) |
| cloud_llm_all_meetings     | CLOUD_LLM_ALL_MEETINGS (LLM steps only, 10.35) |
| brand_name                 | "Smriti"                      |
| retention_days             | none (keep everything)        |

The glossary and people directory are per organization through `organization_id`.
"""

import uuid

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from smriti_backend.orgs.models import Organization
from smriti_backend.settings import Settings

DEFAULT_BRAND = "Smriti"


def operator(db: Session) -> Organization:
    org = db.scalars(select(Organization).where(Organization.is_operator)).first()
    assert org is not None  # migration 0041 creates it
    return org


def sign_in_domain(org: Organization, settings: Settings) -> str | None:
    if org.sign_in_domain:
        return org.sign_in_domain.lower()
    return settings.google_allowed_domain.lower() if org.is_operator else None


def admin_emails(org: Organization, settings: Settings) -> frozenset[str]:
    if org.admin_emails is not None:
        return frozenset(e.strip().lower() for e in org.admin_emails if e.strip())
    return settings.initial_admin_emails if org.is_operator else frozenset()


def cloud_allowed(org: Organization, settings: Settings) -> frozenset[uuid.UUID]:
    if org.cloud_allowed_recordings is not None:
        return frozenset(org.cloud_allowed_recordings)
    return settings.cloud_allowed_recordings if org.is_operator else frozenset()


def cloud_llm_all_meetings(org: Organization, settings: Settings) -> bool:
    """10.35: whether Claude may run the LLM steps of every meeting of this organization
    (development only; checked again in `cloud`). Speech-to-text never follows it."""
    if org.cloud_llm_all_meetings is not None:
        return org.cloud_llm_all_meetings
    return settings.cloud_llm_all_meetings if org.is_operator else False


def llm_all_meetings_orgs(db: Session, settings: Settings) -> list[uuid.UUID]:
    """The organizations whose every meeting the cloud LLM may process (10.35)."""
    return [o.id for o in db.scalars(select(Organization)) if cloud_llm_all_meetings(o, settings)]


def summary_language(org: Organization | None, settings: Settings) -> str:
    """The organization's language for summaries and action points (10.18): its own
    choice, else SUMMARY_LANGUAGE (English)."""
    return (org.summary_language if org is not None else None) or settings.summary_language


def brand_name(org: Organization) -> str:
    return org.brand_name or DEFAULT_BRAND


def organization_for_domain(db: Session, domain: str, settings: Settings) -> Organization | None:
    """The organization whose people sign in with Google accounts of `domain`."""
    domain = domain.strip().lower()
    org = db.scalars(
        select(Organization).where(func.lower(Organization.sign_in_domain) == domain)
    ).first()
    if org is not None:
        return org
    op = operator(db)
    return op if sign_in_domain(op, settings) == domain else None


def all_cloud_allowed(db: Session, settings: Settings) -> frozenset[uuid.UUID]:
    """Every meeting allowed for cloud processing (development only, rule 1): each
    organization's list, counting only its own meetings."""
    allowed: set[uuid.UUID] = set()
    if settings.cloud_allowed_from is not None:
        # The operator's meetings created from that time on (approved by the project lead).
        allowed.update(
            db.execute(
                text(
                    "SELECT c.id FROM conversations c JOIN organizations o"
                    " ON o.id = c.organization_id"
                    " WHERE o.is_operator AND c.created_at >= :since"
                ),
                {"since": settings.cloud_allowed_from},
            ).scalars()
        )
    for org in db.scalars(select(Organization)):
        ids = cloud_allowed(org, settings)
        if not ids:
            continue
        own = db.execute(
            text("SELECT id FROM conversations WHERE organization_id = :org AND id = ANY(:ids)"),
            {"org": org.id, "ids": list(ids)},
        ).scalars()
        allowed.update(own)
    return frozenset(allowed)


def audit_install_default(db: Session, settings: Settings) -> list[uuid.UUID]:
    """10.35: when the install's CLOUD_LLM_ALL_MEETINGS turns the switch on (or off)
    for the operator, write it to the audit log once per change (no actor: the install's
    configuration), so the audit shows when Claude was allowed for every meeting. The
    caller commits. Returns the organizations recorded."""
    from smriti_backend.audit.logger import record
    from smriti_backend.audit.models import AuditAction, AuditLog

    recorded: list[uuid.UUID] = []
    for org in db.scalars(select(Organization).where(Organization.is_operator)):
        if org.cloud_llm_all_meetings is not None:
            continue  # set on the Organization page: audited there
        effective = settings.cloud_llm_all_meetings and settings.environment == "development"
        last = db.scalar(
            select(AuditLog.details)
            .where(
                AuditLog.resource_type == "organization",
                AuditLog.resource_id == str(org.id),
                AuditLog.details.has_key("cloud_llm_all_meetings"),
            )
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
        before = bool(last and last["cloud_llm_all_meetings"].get("to"))
        if last is None and not effective:
            continue
        if before == effective:
            continue
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type="organization",
            resource_id=org.id,
            details={
                "cloud_llm_all_meetings": {"from": before, "to": effective, "source": "install"}
            },
        )
        recorded.append(org.id)
    return recorded

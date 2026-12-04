"""Organizations and the `organization_id` every tenant-owned table carries.

The column is filled by the database (trigger `smriti_fill_org`, migration 0041) from
the row's parent (its meeting, user, workspace, action point ...), and the trigger
refuses a row whose parents belong to different organizations and any change of a
row's organization. Code therefore never sets it, except on the roots (users,
glossary terms, people, workspaces), which default to the operator organization
and are given the acting admin's organization explicitly by the API.

Install-wide tables without it: organizations, app_settings (AI kill switch, Sarvam
meter alerts), tool_settings, eval_runs, provider_usage_days, oidc_login_attempts.
They are changed only by admins of the operator organization.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base


class Organization(Base):
    """Never lock a row of this table FOR UPDATE: every insert into a tenant table
    takes a key-share lock on it (the foreign key), so it would wait for the lock."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint("retention_days IS NULL OR retention_days > 0", name="retention_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    # The organization that runs this install (Eko). Its admins alone change
    # install-wide switches; install env values are its defaults (orgs.config).
    is_operator: Mapped[bool] = mapped_column(default=False)
    # Per-organization settings (plan 22.2). NULL = not set: the operator falls back
    # to the install's env value, any other organization gets nothing.
    sign_in_domain: Mapped[str | None] = mapped_column(String(253))
    admin_emails: Mapped[list[str] | None] = mapped_column(ARRAY(String(254)))
    brand_name: Mapped[str | None] = mapped_column(String(100))
    logo_key: Mapped[str | None] = mapped_column(String(300))
    logo_content_type: Mapped[str | None] = mapped_column(String(50))
    # Recorded, not enforced yet: nothing deletes meetings by age today.
    retention_days: Mapped[int | None] = mapped_column()
    # Language of summaries and action points (plan 10.18); None = SUMMARY_LANGUAGE
    # (English). A meeting owner's preference may still choose another for summaries.
    summary_language: Mapped[str | None] = mapped_column(String(20))
    cloud_allowed_recordings: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(Uuid()))
    # 10.35: NULL = the install's CLOUD_LLM_ALL_MEETINGS for the operator, off for others.
    cloud_llm_all_meetings: Mapped[bool | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OrgScoped:
    """`organization_id`, filled by the database from the row's parent."""

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        server_default=FetchedValue(),
    )


class OrgScopedOptional:
    """As OrgScoped, but NULL for install-level rows that belong to no organization
    (a failed sign-in's audit entry, the daily overdue job, an LLM call about no
    meeting). Those are shown to operator admins only."""

    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        server_default=FetchedValue(),
    )

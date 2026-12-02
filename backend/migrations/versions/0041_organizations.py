"""Multi-tenancy foundation (plan 22.1) and per-organization settings (22.2).

- `organizations`, with one row "Eko" (the operator: it runs this install).
- `organization_id` on every tenant-owned table (58), backfilled to Eko. Added with
  Eko's id as a constant default, which Postgres applies to existing rows without
  rewriting them or firing the append-only UPDATE triggers; the default is dropped
  afterwards. Roots (users, glossary_terms, people, workspaces) keep a default of the
  operator organization (`smriti_default_org()`); the API sets it explicitly.
- `smriti_fill_org()` (BEFORE INSERT / UPDATE trigger): fills `organization_id` from
  the row's parent and refuses a row whose parents (meeting, users, people,
  workspaces, action points ...) belong to different organizations, and any change of
  a row's organization. References inside one meeting (segments, words, citations)
  are not looked up: the pipeline creates them, and skipping them keeps bulk inserts
  fast.
- Glossary terms and workspace names become unique per organization.

Install-wide tables without it: app_settings, tool_settings, eval_runs,
provider_usage_days, oidc_login_attempts.

Revision ID: 0041
Revises: 0040
Create Date: 2026-11-30 21:00:00
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROOTS = ("users", "glossary_terms", "people", "workspaces")
# Rows that may belong to no organization (install-level): NULL allowed.
OPTIONAL = ("audit_log", "jobs", "llm_snapshots", "telemetry_events", "agent_runs")

# table -> (column, parent table, parent key): the first fills organization_id, all
# are checked to belong to the same organization.
TABLE_REFS: dict[str, list[tuple[str, str, str]]] = {
    "glossary_terms": [],
    "people": [],
    "users": [],
    "workspaces": [],
    "approval_requests": [("requested_by", "users", "id"), ("decided_by", "users", "id")],
    "audit_log": [("actor_user_id", "users", "id")],
    "conversations": [("owner_id", "users", "id"), ("recording_consent_by", "users", "id")],
    "enroll_invites": [("user_id", "users", "id")],
    "password_setup_links": [("user_id", "users", "id"), ("created_by", "users", "id")],
    "pinned_items": [("workspace_id", "workspaces", "id"), ("pinned_by", "users", "id")],
    "pinned_notes": [("workspace_id", "workspaces", "id"), ("author_id", "users", "id")],
    "refresh_tokens": [("user_id", "users", "id")],
    "user_identities": [("user_id", "users", "id")],
    "user_preferences": [("user_id", "users", "id")],
    "voice_enrollments": [("user_id", "users", "id")],
    "voice_profiles": [("user_id", "users", "id")],
    "workspace_members": [("workspace_id", "workspaces", "id"), ("user_id", "users", "id")],
    "agent_runs": [("user_id", "users", "id"), ("conversation_id", "conversations", "id")],
    "audio_tracks": [("conversation_id", "conversations", "id"), ("uploaded_by", "users", "id")],
    "break_glass_grants": [
        ("conversation_id", "conversations", "id"),
        ("admin_id", "users", "id"),
        ("revoked_by", "users", "id"),
    ],
    "conversation_access": [
        ("conversation_id", "conversations", "id"),
        ("user_id", "users", "id"),
        ("granted_by", "users", "id"),
    ],
    "jobs": [("conversation_id", "conversations", "id")],
    "llm_snapshots": [("conversation_id", "conversations", "id")],
    "meeting_attendees": [
        ("conversation_id", "conversations", "id"),
        ("user_id", "users", "id"),
        ("added_by", "users", "id"),
    ],
    "notifications": [("user_id", "users", "id"), ("conversation_id", "conversations", "id")],
    "speaker_names": [
        ("conversation_id", "conversations", "id"),
        ("user_id", "users", "id"),
        ("set_by", "users", "id"),
    ],
    "telemetry_events": [("user_id", "users", "id"), ("conversation_id", "conversations", "id")],
    "track_chunks": [("conversation_id", "conversations", "id"), ("uploaded_by", "users", "id")],
    "transcripts": [("conversation_id", "conversations", "id")],
    "voice_profile_updates": [
        ("conversation_id", "conversations", "id"),
        ("user_id", "voice_profiles", "user_id"),
    ],
    "action_extractions": [("conversation_id", "conversations", "id")],
    "action_follow_ups": [("conversation_id", "conversations", "id")],
    "action_points": [
        ("origin_conversation_id", "conversations", "id"),
        ("workspace_id", "workspaces", "id"),
        ("created_by", "users", "id"),
        ("closed_by", "users", "id"),
    ],
    "context_summaries": [("conversation_id", "conversations", "id")],
    "pii_screenings": [("conversation_id", "conversations", "id")],
    "qa_questions": [
        ("user_id", "users", "id"),
        ("conversation_id", "conversations", "id"),
        ("run_id", "agent_runs", "id"),
    ],
    "search_chunks": [("conversation_id", "conversations", "id")],
    "speaker_edits": [("conversation_id", "conversations", "id"), ("edited_by", "users", "id")],
    "speaker_suggestions": [
        ("conversation_id", "conversations", "id"),
        ("user_id", "users", "id"),
        ("decided_by", "users", "id"),
    ],
    "summaries": [("conversation_id", "conversations", "id")],
    "tool_approvals": [
        ("run_id", "agent_runs", "id"),
        ("requested_for", "users", "id"),
        ("decided_by", "users", "id"),
    ],
    "transcript_segments": [("conversation_id", "conversations", "id")],
    "transcription_runs": [("conversation_id", "conversations", "id")],
    "action_point_assignees": [
        ("action_point_id", "action_points", "id"),
        ("user_id", "users", "id"),
        ("person_id", "people", "id"),
    ],
    "action_point_deadlines": [
        ("action_point_id", "action_points", "id"),
        ("set_by", "users", "id"),
        ("accepted_by", "users", "id"),
    ],
    "action_point_dependencies": [
        ("action_point_id", "action_points", "id"),
        ("blocked_by_id", "action_points", "id"),
    ],
    "action_point_mentions": [
        ("conversation_id", "conversations", "id"),
        ("action_point_id", "action_points", "id"),
    ],
    "agent_steps": [("run_id", "agent_runs", "id")],
    "instruction_flags": [("conversation_id", "conversations", "id")],
    "pii_spans": [("conversation_id", "conversations", "id")],
    "qa_question_sources": [
        ("conversation_id", "conversations", "id"),
        ("question_id", "qa_questions", "id"),
    ],
    "segment_corrections": [
        ("conversation_id", "conversations", "id"),
        ("edited_by", "users", "id"),
    ],
    "segment_speaker_overrides": [("conversation_id", "conversations", "id")],
    "segment_words": [("segment_id", "transcript_segments", "id")],
    "summary_items": [("conversation_id", "conversations", "id")],
    "action_point_status_proposals": [
        ("conversation_id", "conversations", "id"),
        ("action_point_id", "action_points", "id"),
        ("assignee_id", "action_point_assignees", "id"),
        ("decided_by", "users", "id"),
    ],
    "summary_citations": [("item_id", "summary_items", "id")],
    "summary_item_edits": [
        ("conversation_id", "conversations", "id"),
        ("edited_by", "users", "id"),
    ],
}

FILL_FUNCTION = """
CREATE FUNCTION smriti_fill_org() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
    i integer := 0;
    ref_value text;
    parent_org uuid;
    found uuid := NEW.organization_id;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.organization_id IS DISTINCT FROM OLD.organization_id THEN
        RAISE EXCEPTION 'organization_id of % cannot change', TG_TABLE_NAME
            USING ERRCODE = '23514';
    END IF;
    WHILE i < TG_NARGS LOOP
        ref_value := to_jsonb(NEW) ->> TG_ARGV[i];
        IF ref_value IS NOT NULL THEN
            EXECUTE format(
                'SELECT organization_id FROM %I WHERE %I = %L',
                TG_ARGV[i + 1], TG_ARGV[i + 2], ref_value
            ) INTO parent_org;
            IF parent_org IS NOT NULL THEN
                IF found IS NULL THEN
                    found := parent_org;
                ELSIF found <> parent_org THEN
                    RAISE EXCEPTION '%.% refers to another organization', TG_TABLE_NAME, TG_ARGV[i]
                        USING ERRCODE = '23514';
                END IF;
            END IF;
        END IF;
        i := i + 3;
    END LOOP;
    NEW.organization_id := found;
    RETURN NEW;
END
$fn$;
"""


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("slug", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("is_operator", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sign_in_domain", sa.String(253)),
        sa.Column("admin_emails", postgresql.ARRAY(sa.String(254))),
        sa.Column("brand_name", sa.String(100)),
        sa.Column("logo_key", sa.String(300)),
        sa.Column("logo_content_type", sa.String(50)),
        sa.Column("retention_days", sa.Integer()),
        sa.Column("cloud_allowed_recordings", postgresql.ARRAY(sa.Uuid())),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "retention_days IS NULL OR retention_days > 0", name="retention_positive"
        ),
    )
    op.create_index(
        "uq_organizations_operator",
        "organizations",
        ["is_operator"],
        unique=True,
        postgresql_where=sa.text("is_operator"),
    )
    op.create_index(
        "uq_organizations_sign_in_domain",
        "organizations",
        [sa.text("lower(sign_in_domain)")],
        unique=True,
    )
    eko = str(uuid.uuid4())
    op.execute(
        sa.text(
            "INSERT INTO organizations (id, slug, name, is_operator) "
            "VALUES (CAST(:id AS uuid), 'eko', 'Eko', true)"
        ).bindparams(id=eko)
    )
    op.execute(
        "CREATE FUNCTION smriti_default_org() RETURNS uuid LANGUAGE sql STABLE AS "
        "$$ SELECT id FROM organizations WHERE is_operator $$"
    )

    for table in TABLE_REFS:
        op.add_column(
            table,
            sa.Column(
                "organization_id",
                sa.Uuid(),
                sa.ForeignKey(
                    "organizations.id",
                    ondelete="RESTRICT",
                    name=f"fk_{table}_organization_id",
                ),
                nullable=table in OPTIONAL,
                server_default=sa.text(f"'{eko}'::uuid"),
            ),
        )
        default = sa.text("smriti_default_org()") if table in ROOTS else None
        op.alter_column(table, "organization_id", server_default=default)
        op.create_index(f"ix_{table}_organization_id", table, ["organization_id"])

    op.drop_constraint("glossary_terms_term_key", "glossary_terms", type_="unique")
    op.create_unique_constraint(
        "uq_glossary_terms_org_term", "glossary_terms", ["organization_id", "term"]
    )
    op.drop_constraint("workspaces_name_key", "workspaces", type_="unique")
    op.create_unique_constraint("uq_workspaces_org_name", "workspaces", ["organization_id", "name"])

    op.execute(FILL_FUNCTION)
    for table, refs in TABLE_REFS.items():
        args = ", ".join(f"'{part}'" for ref in refs for part in ref)
        columns = ", ".join(["organization_id", *dict.fromkeys(ref[0] for ref in refs)])
        events = "UPDATE OF organization_id" if not refs else f"INSERT OR UPDATE OF {columns}"
        op.execute(
            f"CREATE TRIGGER smriti_org_{table} BEFORE {events} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION smriti_fill_org({args})"
        )


def downgrade() -> None:
    for table in TABLE_REFS:
        op.execute(f"DROP TRIGGER IF EXISTS smriti_org_{table} ON {table}")
    op.execute("DROP FUNCTION IF EXISTS smriti_fill_org()")
    op.drop_constraint("uq_workspaces_org_name", "workspaces", type_="unique")
    op.create_unique_constraint("workspaces_name_key", "workspaces", ["name"])
    op.drop_constraint("uq_glossary_terms_org_term", "glossary_terms", type_="unique")
    op.create_unique_constraint("glossary_terms_term_key", "glossary_terms", ["term"])
    for table in TABLE_REFS:
        op.drop_index(f"ix_{table}_organization_id", table_name=table)
        op.drop_column(table, "organization_id")
    op.execute("DROP FUNCTION IF EXISTS smriti_default_org()")
    op.drop_index("uq_organizations_sign_in_domain", table_name="organizations")
    op.drop_index("uq_organizations_operator", table_name="organizations")
    op.drop_table("organizations")

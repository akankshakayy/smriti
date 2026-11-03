"""context engine: glossary, people, workspaces with notes and pins

Seeds four Eko terms (admins can edit them).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-03 20:00:00
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_NOTE = "Seeded with Smriti; check the wording with the team."
SEED_TERMS = [
    ("AEPS", ["AePS", "एईपीएस", "ए ई पी एस", "Aadhaar payment"],
     "Aadhaar Enabled Payment System: cash withdrawal, balance enquiry and other "
     "banking with an Aadhaar number and fingerprint (NPCI)."),
    ("CSP", ["सीएसपी", "सी एस पी", "Customer Service Point"],
     "Customer Service Point: a retail outlet that offers banking services as a "
     "bank's business correspondent."),
    ("DMT", ["डीएमटी", "डी एम टी", "money transfer"],
     "Domestic Money Transfer: sending money to a bank account in India from a "
     "retail point."),
    ("RM", ["आरएम", "आर एम", "Relationship Manager"],
     "Relationship Manager: the person responsible for a set of partners or "
     "retailers."),
]  # fmt: skip


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=16)


def upgrade() -> None:
    glossary = op.create_table(
        "glossary_terms",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("term", sa.String(length=100), nullable=False),
        sa.Column("aliases", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expansion", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("term"),
    )
    op.create_table(
        "people",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("aliases", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("role", sa.String(length=200), nullable=True),
        sa.Column("team", sa.String(length=200), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        _timestamp("created_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "workspace_members",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", _enum("workspace_role", "member", "lead"), nullable=False),
        _timestamp("added_at"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "user_id"),
    )
    op.create_index(op.f("ix_workspace_members_user_id"), "workspace_members", ["user_id"])
    op.create_table(
        "pinned_notes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_pinned_notes_workspace_id"), "pinned_notes", ["workspace_id"])
    op.create_table(
        "pinned_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "item_type", _enum("pinned_item_type", "conversation", "document"), nullable=False
        ),
        sa.Column("item_id", sa.String(length=200), nullable=False),
        sa.Column("pinned_by", sa.Uuid(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _timestamp("created_at"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pinned_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "item_type", "item_id", name="uq_pinned_items_item"),
    )
    op.create_index(op.f("ix_pinned_items_workspace_id"), "pinned_items", ["workspace_id"])
    op.create_index("ix_pinned_items_item", "pinned_items", ["item_type", "item_id"])

    op.bulk_insert(
        glossary,
        [
            {"id": uuid.uuid4(), "term": term, "aliases": aliases, "expansion": expansion,
             "notes": SEED_NOTE}
            for term, aliases, expansion in SEED_TERMS
        ],
    )  # fmt: skip


def downgrade() -> None:
    op.drop_table("pinned_items")
    op.drop_table("pinned_notes")
    op.drop_table("workspace_members")
    op.drop_table("workspaces")
    op.drop_table("people")
    op.drop_table("glossary_terms")

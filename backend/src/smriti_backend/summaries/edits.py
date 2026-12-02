"""People's corrections of summary items (plan 14.3).

A summary row and its items stay as the model wrote them (with their evaluator
verdict); each correction is an append-only `summary_item_edits` row and the newest
is the text readers see (summary API, the `get_summary` tool, the context engine).
Citations are unchanged: a correction fixes wording, not evidence.
"""

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Mapped, Session, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped


class SummaryItemEdit(OrgScoped, Base):
    __tablename__ = "summary_item_edits"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("summary_items.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    before_text: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    edited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def edited_texts(db: Session, item_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """{item id: its newest correction} for the items that have one."""
    ids = list(item_ids)
    if not ids:
        return {}
    return dict(
        db.execute(
            select(SummaryItemEdit.item_id, SummaryItemEdit.text)
            .where(SummaryItemEdit.item_id.in_(ids))
            .ext(distinct_on(SummaryItemEdit.item_id))
            .order_by(SummaryItemEdit.item_id, SummaryItemEdit.created_at.desc())
        ).all()
    )

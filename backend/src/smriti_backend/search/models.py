import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Computed, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from smriti_backend.db import Base
from smriti_backend.orgs.models import OrgScoped

# The column's size; EMBEDDING_DIMENSIONS must match it (a new model with another
# size needs a migration).
EMBEDDING_DIMENSIONS = 1024


class SearchChunk(OrgScoped, Base):
    """A retrieval unit: one speaker turn of a meeting's current transcript version
    (cut at about SEARCH_CHUNK_MAX_SECONDS). Rebuilt, all chunks of a meeting at
    once, whenever its transcript version or speaker names change."""

    __tablename__ = "search_chunks"
    __table_args__ = (
        Index("ix_search_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_search_chunks_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
        Index(
            "ix_search_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_search_chunks_meeting_date", "meeting_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The transcript version it was built from (the current one when indexed).
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transcripts.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    source: Mapped[str | None] = mapped_column(String(16))
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    # Who speaks in it: display names where a person set one, else the anonymous label.
    speakers: Mapped[list[str]] = mapped_column(JSONB)
    speaker_labels: Mapped[list[str]] = mapped_column(JSONB)
    # The transcript segments it is made of (what a citation points at).
    segment_ids: Mapped[list[str]] = mapped_column(JSONB)
    text: Mapped[str] = mapped_column(Text)
    # What keyword search matches: the text normalized, plus its cross-script keys
    # (textnorm.romanized), so Devanagari and Roman spellings meet.
    search_text: Mapped[str] = mapped_column(Text)
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', search_text)", persisted=True)
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str | None] = mapped_column(String(200))
    # When the meeting took place (the recording), for date filters.
    meeting_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

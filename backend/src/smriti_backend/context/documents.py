"""The hook for documents (the `/indexer` fills it in later).

The context engine asks a `DocumentSource` for document chunks the user may
read; until the indexer exists, `NoDocuments` has none. An implementation must
enforce the user's permissions in its own query (rule 4) and return chunk ids
the LLM can cite (rule 3).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from sqlalchemy.orm import Session

from smriti_backend.auth.models import User


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    document_id: str
    title: str
    text: str
    score: float | None = None


class DocumentSource(Protocol):
    def chunks(self, db: Session, user: User, document_ids: Sequence[str]) -> list[DocumentChunk]:
        """Chunks of these documents that `user` may read (pinned documents)."""
        ...

    def resolve(self, db: Session, user: User, chunk_ids: Sequence[str]) -> list[DocumentChunk]:
        """These chunks, if `user` may read them (retrieved items)."""
        ...


class NoDocuments:
    """Until the document indexer exists: no documents."""

    def chunks(self, db: Session, user: User, document_ids: Sequence[str]) -> list[DocumentChunk]:
        return []

    def resolve(self, db: Session, user: User, chunk_ids: Sequence[str]) -> list[DocumentChunk]:
        return []


@lru_cache
def get_document_source() -> DocumentSource:
    return NoDocuments()

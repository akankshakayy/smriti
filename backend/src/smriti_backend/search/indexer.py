"""Indexing: a meeting's current transcript version as search chunks (the worker's
`index` stage runs it).

Cuts the current version into speaker turns (`search.chunks`), embeds them
through the embedding gateway (bge-m3 on the server's Ollama, via the tunnel),
and replaces all of the meeting's chunks in one transaction, so a search never
sees half of an old and half of a new index. Runs after diarization and
whenever `search.reindex.request_reindex` asks (a re-transcription, a speaker
renamed). If the meeting got a newer transcript version meanwhile, it writes
nothing: that version's own index job will.
"""

import logging
import uuid

from sqlalchemy import String, delete, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    Transcript,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.llm import ContextItem
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.pii.service import redacted_texts
from smriti_backend.scripts_view.models import Script
from smriti_backend.scripts_view.service import script_texts
from smriti_backend.search.chunks import SegmentRow, build_chunks, search_text
from smriti_backend.search.models import SearchChunk
from smriti_backend.search.reindex import INDEX_STAGE
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.labels import effective_labels

logger = logging.getLogger(__name__)


class IndexInputError(Exception):
    """The meeting cannot be indexed as it stands; retrying will not help."""


def _current_transcript(session: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    return session.scalars(
        select(Transcript.id).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()


def index_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    embeddings: EmbeddingGateway | None,
    settings: Settings,
) -> int | None:
    """Rebuild the meeting's chunks. Returns how many, or None if a newer transcript
    version appeared meanwhile (its own index job will write them)."""
    with sessions() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise IndexInputError(f"conversation {conversation_id} not found")
        transcript_id = _current_transcript(session, conversation_id)
        if transcript_id is None:
            raise IndexInputError(f"conversation {conversation_id} has no transcript")
        segments = session.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
        ).all()
        # The redacted view: PII is never indexed, embedded or shown in results (6.2).
        texts = redacted_texts(session, segments)
        labels = effective_labels(session, segments)  # speakers as corrected (10.14)
        # The Roman view and the English translation are searchable too (10.29).
        views: dict[str, list[str]] = {}
        for script in (Script.ROMAN, Script.ENGLISH):
            for sid, (text, _) in script_texts(session, segments, script, texts).items():
                views.setdefault(str(sid), []).append(text)
        rows = [
            SegmentRow(
                str(s.id),
                s.source.value if s.source else None,
                labels[s.id],
                s.start_ms,
                s.end_ms,
                texts[s.id],
            )
            for s in segments
        ]
        names = {
            n.speaker_label: n.display_name
            for n in session.scalars(
                select(SpeakerName).where(SpeakerName.conversation_id == conversation_id)
            )
        }
        meeting_date = conversation.recording_completed_at or conversation.created_at

    chunks = build_chunks(
        rows,
        names,
        max_ms=round(settings.search_chunk_max_seconds * 1000),
        min_ms=round(settings.search_chunk_min_seconds * 1000),
    )
    # No transaction is held while the server computes the embeddings.
    model = embeddings.model_name if embeddings is not None else None
    vectors: list[list[float] | None] = (
        [None] * len(chunks)  # EMBEDDING_PROVIDER=none: keyword search only
        if embeddings is None
        else embeddings.embed(
            [c.text for c in chunks],
            purpose="search.index",
            conversation_id=conversation_id,
            context=[
                ContextItem("search_chunk", ",".join(c.segment_ids), f"C{c.position}")
                for c in chunks
            ],
        )
        if chunks
        else []
    )

    with sessions.begin() as session:
        session.get(
            Conversation, conversation_id, with_for_update=True
        )  # one index write at a time
        if _current_transcript(session, conversation_id) != transcript_id:
            logger.info(
                "conversation %s: newer transcript version; not indexing the old one",
                conversation_id,
            )
            return None
        removed = session.execute(
            delete(SearchChunk).where(SearchChunk.conversation_id == conversation_id)
        )
        session.add_all(
            SearchChunk(
                conversation_id=conversation_id,
                transcript_id=transcript_id,
                position=c.position,
                source=c.source,
                start_ms=c.start_ms,
                end_ms=c.end_ms,
                speakers=c.speakers,
                speaker_labels=c.speaker_labels,
                segment_ids=c.segment_ids,
                text=c.text,
                search_text=" ".join(
                    [c.search_text]
                    + [search_text(v) for sid in c.segment_ids for v in views.get(sid, [])]
                ),
                embedding=vector,
                embedding_model=model,
                meeting_date=meeting_date,
            )
            for c, vector in zip(chunks, vectors, strict=True)
        )
        record(
            session,
            actor_id=None,  # the pipeline, not a user
            action=AuditAction.CREATE,
            resource_type="search_index",
            resource_id=conversation_id,
            details={
                "transcript_id": str(transcript_id),
                "chunks": len(chunks),
                "replaced": removed.rowcount,
                "embedding_model": model,
            },
        )
    logger.info(
        "conversation %s: %d search chunks (replaced %d)",
        conversation_id,
        len(chunks),
        removed.rowcount,
    )
    return len(chunks)


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Queue `index` for every meeting whose current transcript version is not
    indexed and that has no index job waiting or running."""
    indexed = exists().where(
        SearchChunk.conversation_id == Conversation.id,
        SearchChunk.transcript_id.in_(current_transcript_ids()),
    )
    transcribed = exists().where(Transcript.conversation_id == Conversation.id)
    busy = exists().where(
        Job.stage == INDEX_STAGE,
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Conversation.id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Conversation.id)
                .where(transcribed, ~indexed, ~busy)
                .order_by(Conversation.created_at)
            )
        )
        for conversation_id in ids:
            queue.enqueue(INDEX_STAGE, {"conversation_id": str(conversation_id)}, session=session)
    return ids

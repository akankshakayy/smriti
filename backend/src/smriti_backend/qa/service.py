"""Questions: ask (store + queue), answer (the worker's job), and read back.

Reading an answer re-checks access: if the asker can no longer open every meeting
it cites (or the one it was asked about), it is withheld, not shown in part.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.agent.harness import STOP_MESSAGES, AgentStopped
from smriti_backend.agent.models import StopReason
from smriti_backend.auth.models import User
from smriti_backend.context.assembler import Source, Switches
from smriti_backend.conversations.models import Conversation, SpeakerName, TranscriptSegment
from smriti_backend.guardrails.output import scrub_text
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.llm import AIDisabledError
from smriti_backend.pii.service import redacted_texts
from smriti_backend.qa.agent import QAAgent
from smriti_backend.qa.models import DONE, Question, QuestionSource, QuestionStatus

STAGE = "answer_question"
# Sources a user may switch off for a question (the question and the passages
# found for it are what is being asked, so they stay on).
SWITCHABLE = (Source.GLOSSARY, Source.PEOPLE, Source.NOTES, Source.PINNED, Source.DOCUMENTS)


class QuestionNotFound(Exception):
    pass


def switches_of(stored: dict[str, Any]) -> Switches:
    workspaces = stored.get("workspaces")
    return Switches(
        exclude=frozenset(Source(s) for s in stored.get("exclude", [])),
        workspaces=frozenset(uuid.UUID(w) for w in workspaces) if workspaces is not None else None,
        exclude_ids=frozenset(stored.get("exclude_ids", [])),
        meetings=(
            frozenset(uuid.UUID(c) for c in stored["only_ids"])
            if stored.get("only_ids") is not None
            else None
        ),
    )


def can_open(db: Session, user: User, conversation_ids: set[uuid.UUID]) -> bool:
    if not conversation_ids:
        return True
    stmt = select(Conversation.id).where(Conversation.id.in_(conversation_ids))
    visible = set(db.scalars(restrict_to_accessible(stmt, user, Conversation.id)))
    return visible == conversation_ids


def ask(
    db: Session,
    user: User,
    queue: JobQueue,
    question: str,
    *,
    conversation_id: uuid.UUID | None = None,
    exclude: list[Source] | None = None,
    workspaces: list[uuid.UUID] | None = None,
    exclude_conversations: list[uuid.UUID] | None = None,
    only_conversations: list[uuid.UUID] | None = None,
) -> Question:
    """Store the question and queue its answer, atomically (the caller commits).
    Raises QuestionNotFound if `conversation_id` is not a meeting the user can open."""
    if conversation_id is not None and not can_open(db, user, {conversation_id}):
        raise QuestionNotFound("conversation not found")
    row = Question(
        id=uuid.uuid4(),
        user_id=user.id,
        question=question,
        conversation_id=conversation_id,
        switches={
            "exclude": sorted({s.value for s in exclude or []}),
            "workspaces": [str(w) for w in workspaces] if workspaces is not None else None,
            # Meetings switched off: their passages, pins and transcript stay out.
            "exclude_ids": sorted({str(c) for c in exclude_conversations or []}),
            # "My work" scope: only these meetings, fixed when asked (None: no limit).
            **(
                {"only_ids": sorted({str(c) for c in only_conversations})}
                if only_conversations is not None
                else {}
            ),
        },
        status=QuestionStatus.PENDING,
    )
    db.add(row)
    db.flush()
    row.job_id = queue.enqueue(STAGE, {"question_id": str(row.id)}, session=db)
    return row


def run_question(question_id: uuid.UUID, sessions: sessionmaker[Session], agent: QAAgent) -> None:
    """The worker's job. Idempotent: an answered question is left as it is; a run
    taken over from a dead worker starts again (a new agent run)."""
    with sessions.begin() as db:
        row = db.get(Question, question_id, with_for_update=True)
        if row is None or row.status in DONE:
            return
        row.status = QuestionStatus.RUNNING
        user_id, text = row.user_id, row.question
        conversation_id, switches = row.conversation_id, switches_of(row.switches)
    try:
        result = agent.answer(user_id, text, conversation_id=conversation_id, switches=switches)
    except (AgentStopped, AIDisabledError) as exc:
        with sessions.begin() as db:
            row = db.get(Question, question_id, with_for_update=True)
            if row is not None:
                row.status = QuestionStatus.STOPPED
                row.error = (
                    str(exc)
                    if isinstance(exc, AgentStopped)
                    else STOP_MESSAGES[StopReason.AI_DISABLED]
                )
                row.finished_at = datetime.now(UTC)
        return
    with sessions.begin() as db:
        row = db.get(Question, question_id, with_for_update=True)
        if row is None:
            return  # deleted meanwhile (a meeting it was about is gone)
        row.status = result.status
        row.run_id = result.run_id
        row.claims = [c.to_dict() for c in result.claims]
        row.sources = result.sources
        row.searches = result.searches
        row.dropped = result.dropped
        row.finished_at = datetime.now(UTC)
        existing = set(
            db.scalars(
                select(Conversation.id).where(Conversation.id.in_(result.cited_conversation_ids))
            )
        )
        if existing != result.cited_conversation_ids:
            # A cited meeting was deleted while answering: its text must not outlive it.
            db.delete(row)
            return
        for cid in sorted(existing):
            db.add(QuestionSource(question_id=row.id, conversation_id=cid, kind="cited"))


def get_question(db: Session, user: User, question_id: uuid.UUID) -> Question:
    """Only the asker sees a question (404 otherwise, existence not revealed)."""
    row = db.scalars(
        select(Question).where(Question.id == question_id, Question.user_id == user.id)
    ).first()
    if row is None:
        raise QuestionNotFound("question not found")
    return row


@dataclass(frozen=True)
class QuestionView:
    row: Question
    status: str
    withheld: bool
    claims: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    error: str | None


def current_status(db: Session, row: Question) -> tuple[str, str | None]:
    """The question's status and error; a job that failed for good fails it."""
    if row.status not in DONE and row.job_id is not None:
        job = db.get(Job, row.job_id)
        if job is not None and job.status == JobStatus.FAILED:
            return QuestionStatus.FAILED.value, "the answer could not be produced"
    return row.status.value, row.error


def view(db: Session, user: User, row: Question) -> QuestionView:
    status, error = current_status(db, row)
    cited = set(
        db.scalars(
            select(QuestionSource.conversation_id).where(QuestionSource.question_id == row.id)
        )
    )
    if row.conversation_id is not None:
        cited.add(row.conversation_id)
    if not can_open(db, user, cited):
        return QuestionView(row, status, True, [], [], error)
    segment_ids = [uuid.UUID(s) for claim in row.claims or [] for s in claim.get("segment_ids", [])]
    segments = {
        str(seg.id): (seg, title, name)
        for seg, title, name in db.execute(
            restrict_to_accessible(
                select(TranscriptSegment, Conversation.title, SpeakerName.display_name)
                .join(Conversation, Conversation.id == TranscriptSegment.conversation_id)
                .outerjoin(
                    SpeakerName,
                    (SpeakerName.conversation_id == TranscriptSegment.conversation_id)
                    & (SpeakerName.speaker_label == TranscriptSegment.speaker_label),
                )
                .where(TranscriptSegment.id.in_(segment_ids)),
                user,
                TranscriptSegment.conversation_id,
            )
        )
    }
    texts = redacted_texts(db, [seg for seg, _, _ in segments.values()])
    claims = []
    for claim in row.claims or []:
        citations = []
        for sid in claim.get("segment_ids", []):
            found = segments.get(sid)
            if found is None:
                continue
            seg, title, name = found
            citations.append(
                {
                    "segment_id": sid,
                    "conversation_id": str(seg.conversation_id),
                    "conversation_title": title,
                    "start_ms": seg.start_ms,
                    "end_ms": seg.end_ms,
                    "speaker": name or seg.speaker_label,
                    "source": seg.source.value if seg.source else None,
                    "text": texts[seg.id],
                }
            )
        if not citations:
            continue  # a claim is shown only with evidence the reader can open (6.4)
        claims.append({"text": scrub_text(claim["text"])[0], "citations": citations})
    return QuestionView(row, status, False, claims, row.sources or [], error)

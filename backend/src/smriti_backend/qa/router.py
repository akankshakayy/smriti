"""Ask questions about past meetings; read the cited answers.

POST /questions queues the agent (the worker's `answer_question` job) and returns
202 with the question; GET /questions/{id} is polled while it is pending or
running. Only the asker sees a question. Audited; asking emits `question_asked`
telemetry (asynchronously).
"""

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from smriti_backend.access.break_glass import audit_reads
from smriti_backend.api.deps import AppJobQueue, AppSettings, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.context.assembler import Source
from smriti_backend.home.service import my_meeting_ids
from smriti_backend.killswitch.service import ai_enabled
from smriti_backend.qa.models import Question
from smriti_backend.qa.service import (
    SWITCHABLE,
    QuestionNotFound,
    ask,
    current_status,
    get_question,
    view,
)
from smriti_backend.telemetry import Event, EventType
from smriti_backend.telemetry.router import Telemetry

router = APIRouter(prefix="/questions", tags=["questions"])
LIST_LIMIT = 50


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    # Ask about this one meeting (its transcript goes into the context).
    conversation_id: uuid.UUID | None = None
    # Context sources to leave out: glossary, people, workspace_notes, pinned_meetings, documents.
    exclude_sources: list[Source] = Field(default_factory=list)
    # Only these workspaces' notes and pins (None: all of yours).
    workspace_ids: list[uuid.UUID] | None = None
    # Meetings to leave out of searches and context (plan 14.5).
    exclude_conversation_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    # "mine" (My Smriti, 14.8): only meetings I own, attended as a confirmed speaker, or
    # that my action points come from. Ignored when asking about one meeting.
    scope: Literal["all", "mine"] = "all"


class CitationOut(BaseModel):
    segment_id: uuid.UUID
    conversation_id: uuid.UUID
    conversation_title: str
    start_ms: int
    end_ms: int
    # A display name where an editor set one, else the anonymous label.
    speaker: str | None
    source: str | None
    text: str


class ClaimOut(BaseModel):
    text: str
    citations: list[CitationOut]


class QuestionOut(BaseModel):
    id: uuid.UUID
    question: str
    conversation_id: uuid.UUID | None
    created_at: datetime
    finished_at: datetime | None
    # pending | running | answered | unknown | failed | stopped
    status: str
    # A meeting the answer cites is no longer open to you: nothing is shown.
    withheld: bool
    claims: list[ClaimOut]
    # Every block the answer was built from: ref, layer, source, kind, id, tokens, label.
    sources: list[dict[str, Any]]
    excluded_sources: list[str]
    excluded_conversation_ids: list[str] = []
    # Claims not shown because they cited nothing or their sources did not support them.
    dropped_count: int
    error: str | None
    # "mine": searched only my meetings (My Smriti's Ask box).
    scope: str = "all"


class QuestionListItem(BaseModel):
    id: uuid.UUID
    question: str
    conversation_id: uuid.UUID | None
    created_at: datetime
    status: str


def _out(db: DbSession, user: CurrentUser, row: Question) -> QuestionOut:
    v = view(db, user, row)
    return QuestionOut(
        id=row.id,
        question=row.question,
        conversation_id=row.conversation_id,
        created_at=row.created_at,
        finished_at=row.finished_at,
        status=v.status,
        withheld=v.withheld,
        claims=[ClaimOut.model_validate(c) for c in v.claims],
        sources=v.sources,
        excluded_sources=list(row.switches.get("exclude", [])),
        excluded_conversation_ids=list(row.switches.get("exclude_ids", [])),
        scope="mine" if row.switches.get("only_ids") is not None else "all",
        dropped_count=0 if v.withheld else len(row.dropped or []),
        error=v.error,
    )


@router.post("", response_model=QuestionOut, status_code=status.HTTP_202_ACCEPTED)
def ask_question(
    body: AskIn,
    user: CurrentUser,
    db: DbSession,
    queue: AppJobQueue,
    telemetry: Telemetry,
    settings: AppSettings,
    request: Request,
) -> QuestionOut:
    if not ai_enabled(db):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI features are switched off by an administrator",
        )
    asked = db.scalar(
        select(func.count()).where(
            Question.user_id == user.id,
            Question.created_at > func.now() - text("interval '1 hour'"),
        )
    )
    if (asked or 0) >= settings.agent_runs_per_user_per_hour:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many questions this hour; try again later",
        )
    bad = [s.value for s in body.exclude_sources if s not in SWITCHABLE]
    if bad:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"cannot switch off: {', '.join(bad)}"
        )
    if body.conversation_id is not None and body.conversation_id in body.exclude_conversation_ids:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="the meeting asked about is also switched off",
        )
    try:
        row = ask(
            db,
            user,
            queue,
            body.question.strip(),
            conversation_id=body.conversation_id,
            exclude=body.exclude_sources,
            workspaces=body.workspace_ids,
            exclude_conversations=body.exclude_conversation_ids,
            only_conversations=(
                my_meeting_ids(db, user)
                if body.scope == "mine" and body.conversation_id is None
                else None
            ),
        )
    except QuestionNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation not found") from exc
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="question",
        resource_id=row.id,
        details={
            "conversation_id": str(body.conversation_id) if body.conversation_id else None,
            "excluded_sources": row.switches["exclude"],
            "excluded_conversations": row.switches["exclude_ids"],
            "scope": "mine" if row.switches.get("only_ids") is not None else "all",
        },
        request=request,
    )
    if body.conversation_id is not None:
        audit_reads(db, user, [body.conversation_id], via="question", request=request)
    db.commit()
    telemetry.emit(
        Event(
            EventType.QUESTION_ASKED,
            user.id,
            conversation_id=body.conversation_id,
            resource_type="question",
            resource_id=str(row.id),
            properties={
                "chars": len(row.question),
                "scoped": body.conversation_id is not None,
                "excluded_sources": row.switches["exclude"],
            },
        )
    )
    db.refresh(row)
    return _out(db, user, row)


@router.get("", response_model=list[QuestionListItem])
def my_questions(user: CurrentUser, db: DbSession, request: Request) -> list[QuestionListItem]:
    """Your questions, newest first."""
    rows = db.scalars(
        select(Question)
        .where(Question.user_id == user.id)
        .order_by(Question.created_at.desc())
        .limit(LIST_LIMIT)
    ).all()
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="question",
        details={"list": True, "count": len(rows)},
        request=request,
    )
    db.commit()
    return [
        QuestionListItem(
            id=r.id,
            question=r.question,
            conversation_id=r.conversation_id,
            created_at=r.created_at,
            status=current_status(db, r)[0],
        )
        for r in rows
    ]


@router.get("/{question_id}", response_model=QuestionOut)
def read_question(
    question_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> QuestionOut:
    try:
        row = get_question(db, user, question_id)
    except QuestionNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="question not found") from exc
    out = _out(db, user, row)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="question",
        resource_id=row.id,
        details={
            "status": out.status,
            "withheld": out.withheld,
            "cited_segments": [str(c.segment_id) for claim in out.claims for c in claim.citations],
        },
        request=request,
    )
    read = {c.conversation_id for claim in out.claims for c in claim.citations}
    if row.conversation_id is not None and not out.withheld:
        read.add(row.conversation_id)
    audit_reads(db, user, read, via="question answer", request=request)
    db.commit()
    return out

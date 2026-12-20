"""Deleting a meeting (plan 13.2.5, 21.6): everything derived from it goes.

    delete_meeting(db, conversation, actor)        # owner; the caller commits

Most rows hang off `conversations` with ON DELETE CASCADE (tracks, chunks, every
transcript version, segments, words, PII spans, summaries, action points that
originated in it and their mentions, search chunks with their embeddings, context
summaries, snapshots and telemetry tagged with it, notifications about it). This
module removes what the cascade cannot see, because it only *refers* to the
meeting by id inside JSON or through another row:

- questions whose answer, sources, searches or dropped claims cite it, and the
  agent runs (with their steps' snapshots) behind them or that called a tool on it;
- LLM snapshots whose context manifest names one of its segments, chunks or
  action points (e.g. a later meeting's follow-up check);
- tool approvals, notifications, telemetry, queued jobs and other meetings'
  follow-up records that mention its ids;
- dependencies between other action points that rest on its lines, and pins of it
  in workspaces.

Files in Storage (`conversations/<id>/`) are removed after the commit, with a
`purge_files` job queued in the same transaction in case that fails.

The audit log keeps who deleted which meeting id and when, never content.
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from smriti_backend.actions.models import ActionPoint
from smriti_backend.actions.service import refresh_status
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.governance.models import ApprovalRequest
from smriti_backend.governance.workflow import DecisionError, register
from smriti_backend.jobs import get_job_queue
from smriti_backend.jobs.states import JobStatus
from smriti_backend.storage import get_storage

logger = logging.getLogger(__name__)

KIND = "meeting_deletion"
PURGE_STAGE = "purge_files"

# True when a text (a JSON column cast to text) contains one of :ids as a UUID.
_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def _mentions(expr: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM regexp_matches(lower({expr}), '{_UUID}', 'g') AS m(x) "
        "WHERE m.x[1] = ANY(CAST(:ids AS text[])))"
    )


class MeetingBusyError(Exception):
    """A pipeline stage is running on the meeting right now; try again after it."""


@dataclass
class DeletionResult:
    conversation_id: uuid.UUID
    storage_prefix: str
    counts: dict[str, int] = field(default_factory=dict)


def storage_prefix(conversation_id: uuid.UUID) -> str:
    return f"conversations/{conversation_id}/"


def _meeting_ids(db: Session, cid: uuid.UUID) -> list[str]:
    """Every id that stands for a piece of this meeting."""
    rows = db.execute(
        text(
            """
            SELECT CAST(:cid AS text)
            UNION ALL SELECT id::text FROM transcripts WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM transcript_segments WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM search_chunks WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM action_points WHERE origin_conversation_id = :cid
            UNION ALL SELECT id::text FROM summaries WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM summary_items WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM audio_tracks WHERE conversation_id = :cid
            UNION ALL SELECT id::text FROM context_summaries WHERE conversation_id = :cid
            """
        ),
        {"cid": cid},
    )
    return sorted({r[0] for r in rows})


def _ids(db: Session, sql: str, params: dict[str, Any]) -> list[uuid.UUID]:
    return [r[0] for r in db.execute(text(sql), params)]


def _delete(db: Session, sql: str, params: dict[str, Any]) -> int:
    return db.execute(text(sql), params).rowcount or 0  # type: ignore[attr-defined]


def delete_meeting(
    db: Session,
    conversation: Conversation,
    actor: User,
    *,
    approved_by: User | None = None,
    request_id: uuid.UUID | None = None,
) -> DeletionResult:
    """Delete `conversation` and everything derived from it, in `db`'s transaction
    (the caller commits). Raises MeetingBusyError while a stage is running on it."""
    cid = conversation.id
    db.execute(select(Conversation.id).where(Conversation.id == cid).with_for_update())
    # Lock its queued and running jobs: the worker skips locked rows, so nothing
    # starts on this meeting while it is being deleted.
    running = db.execute(
        text(
            "SELECT status FROM jobs WHERE conversation_id = :cid AND status IN "
            "('pending', 'running') FOR UPDATE"
        ),
        {"cid": cid},
    ).all()
    if any(r[0] == JobStatus.RUNNING.value for r in running):
        raise MeetingBusyError("the meeting is being processed; try again when it finishes")

    ids = _meeting_ids(db, cid)
    p: dict[str, Any] = {"cid": cid, "ids": ids}
    counts: dict[str, int] = {}

    question_ids = _ids(
        db,
        "SELECT id FROM qa_questions WHERE conversation_id = :cid OR "
        + _mentions(
            "coalesce(claims::text, '') || coalesce(sources::text, '') || "
            "coalesce(searches::text, '') || coalesce(dropped::text, '')"
        ),
        p,
    )
    p["questions"] = question_ids
    run_ids = _ids(
        db,
        "SELECT id FROM agent_runs r WHERE r.conversation_id = :cid "
        "OR r.id IN (SELECT run_id FROM qa_questions WHERE id = ANY(CAST(:questions AS uuid[]))) "
        "OR EXISTS (SELECT 1 FROM agent_steps s WHERE s.run_id = r.id AND "
        + _mentions("coalesce(s.arguments::text, '')")
        + ")",
        p,
    )
    p["runs"] = run_ids
    p["snapshots"] = _ids(
        db,
        "SELECT DISTINCT snapshot_id FROM agent_steps "
        "WHERE run_id = ANY(CAST(:runs AS uuid[])) AND snapshot_id IS NOT NULL",
        p,
    )
    # Action points elsewhere that wait on one of this meeting's: re-derive after.
    dependents = _ids(
        db,
        "SELECT DISTINCT d.action_point_id FROM action_point_dependencies d "
        "JOIN action_points b ON b.id = d.blocked_by_id "
        "WHERE b.origin_conversation_id = :cid OR " + _mentions("d.evidence_segment_ids::text"),
        p,
    )

    counts["questions"] = _delete(
        db, "DELETE FROM qa_questions WHERE id = ANY(CAST(:questions AS uuid[]))", p
    )
    # 10.60: voice jobs holding this meeting's speech stop; their temporary embeddings
    # go right after the commit (the cleanup fallback is every minute's purge).
    from smriti_backend.voice_host.service import stop_for_meeting

    voice_folders = stop_for_meeting(db, cid)
    counts["voice_jobs"] = len(voice_folders)
    counts["jobs"] = _delete(
        db,
        "DELETE FROM jobs WHERE status <> 'running' AND (conversation_id = :cid OR "
        + _mentions("payload::text")
        + " OR (stage = 'answer_question' AND payload->>'question_id' = ANY("
        "CAST(:questions AS text[]))))",
        {**p, "questions": [str(q) for q in question_ids]},
    )
    counts["agent_runs"] = _delete(
        db, "DELETE FROM agent_runs WHERE id = ANY(CAST(:runs AS uuid[]))", p
    )
    counts["tool_approvals"] = _delete(
        db,
        "DELETE FROM tool_approvals WHERE "
        + _mentions(
            "coalesce(arguments::text, '') || coalesce(approved_arguments::text, '') || "
            "coalesce(result::text, '')"
        ),
        p,
    )
    # 11.8: the assistant's messages that acted on this meeting (they hold its ids).
    counts["assistant_messages"] = _delete(
        db,
        "DELETE FROM assistant_messages WHERE " + _mentions("coalesce(actions::text, '')"),
        p,
    )
    counts["llm_snapshots"] = _delete(
        db,
        "DELETE FROM llm_snapshots WHERE conversation_id = :cid "
        "OR id = ANY(CAST(:snapshots AS uuid[])) OR " + _mentions("context::text"),
        p,
    )
    counts["notifications"] = _delete(
        db,
        "DELETE FROM notifications WHERE conversation_id = :cid OR " + _mentions("payload::text"),
        p,
    )
    counts["telemetry_events"] = _delete(
        db,
        "DELETE FROM telemetry_events WHERE conversation_id = :cid OR "
        + _mentions("properties::text"),
        p,
    )
    counts["other_follow_ups"] = _delete(
        db,
        "DELETE FROM action_follow_ups WHERE conversation_id <> :cid AND "
        + _mentions("candidates::text || calls::text || dropped::text"),
        p,
    )
    counts["dependencies"] = _delete(
        db,
        "DELETE FROM action_point_dependencies WHERE " + _mentions("evidence_segment_ids::text"),
        p,
    )
    counts["pins"] = _delete(
        db,
        "DELETE FROM pinned_items WHERE item_type = 'conversation' AND item_id = :cid_text",
        {"cid_text": str(cid)},
    )

    db.delete(conversation)
    db.flush()  # the cascade runs here

    for point_id in dependents:
        point = db.get(ActionPoint, point_id)
        if point is not None:
            refresh_status(db, point)

    prefix = storage_prefix(cid)
    get_job_queue().enqueue(PURGE_STAGE, {"prefix": prefix}, session=db)
    _purge_after_commit(db, prefix)
    for voice_folder in voice_folders:
        _purge_after_commit(db, voice_folder)

    # The one lasting trace: who deleted which meeting id, when. No title, no text.
    details: dict[str, Any] = {"meeting_id": str(cid)}
    if approved_by is not None:
        details["approved_by"] = str(approved_by.id)
    if request_id is not None:
        details["approval_request_id"] = str(request_id)
    record(
        db,
        actor_id=actor.id,
        action=AuditAction.DELETE,
        resource_type="conversation",
        resource_id=cid,
        details=details,
    )
    return DeletionResult(cid, prefix, counts)


def _purge_after_commit(db: Session, prefix: str) -> None:
    """Remove the files as soon as the deletion is committed (never before: a
    rolled-back deletion must keep its audio). The queued job is the fallback."""

    def purge(_session: Session) -> None:
        try:
            get_storage().delete_prefix(prefix)
        except Exception:
            logger.exception("could not delete %s now; the purge_files job will retry", prefix)

    def forget(_session: Session) -> None:
        if event.contains(db, "after_commit", purge):
            event.remove(db, "after_commit", purge)

    event.listen(db, "after_commit", purge, once=True)
    event.listen(db, "after_rollback", forget, once=True)


def purge_files(prefix: str) -> int:
    """The purge_files job: delete a deleted meeting's files (idempotent)."""
    if not prefix.startswith("conversations/") or not prefix.endswith("/"):
        raise ValueError(f"not a meeting's storage prefix: {prefix!r}")
    return get_storage().delete_prefix(prefix)


def _apply_request(db: Session, req: ApprovalRequest, checker: User) -> dict[str, object]:
    """Maker-checker: a second person approved the owner's deletion request."""
    maker = db.get(User, req.requested_by)
    conversation = db.get(Conversation, uuid.UUID(req.payload["conversation_id"]))
    if conversation is None:
        raise DecisionError("the meeting no longer exists")
    if maker is None or not maker.is_active or conversation.owner_id != maker.id:
        raise DecisionError("the requester no longer owns the meeting")
    try:
        result = delete_meeting(db, conversation, maker, approved_by=checker, request_id=req.id)
    except MeetingBusyError as exc:
        raise DecisionError(str(exc)) from exc
    return {"deleted": True, "conversation_id": str(result.conversation_id)}


register(KIND, _apply_request)

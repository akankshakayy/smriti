"""Follow-up of open action points in later meetings (plan 10.6), run by the
worker's `follow_up` stage after `extract_actions`.

1. **Candidates:** open action points from other meetings that the meeting's owner
   may see (rule 4), considered when
   - a confirmed assignee attended: the owner, or a confirmed speaker name in this
     meeting; or
   - their topic is found in this meeting (search, keyword + meaning, limited to
     this meeting); or
   - they belong to a workspace this meeting is pinned in.

   At most FOLLOW_UP_MAX_ACTION_POINTS, ranked by how many reasons apply.
2. **Proposals:** `actions.follow_up@1` reads the redacted, escaped transcript and
   proposes status updates (done / in progress / blocked), mentions, and
   dependencies between these action points. Each must quote the cited lines word
   for word; anything else is dropped.
3. **Verification:** `actions.follow_up_verify@1`, a separate evaluator, checks each
   update and dependency against its quote and lines alone.
4. **Storage:**
   - updates become `pending` status proposals: a person confirms or rejects each
     one (`decide`), and nothing changes status before that;
   - every action point the meeting talked about gets an `action_point_mentions` row;
   - verified cross-meeting dependencies are linked;
   - an `action_follow_ups` record keeps the candidates, calls and drops. There is
     one per transcript version (idempotent).
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.assignment import resolve_person
from smriti_backend.actions.extraction import Line, Log, said_in
from smriti_backend.actions.models import (
    ActionFollowUp,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionPointMention,
    ActionStatus,
    AssigneeStatus,
    ProposalState,
    StatusProposal,
)
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.context.models import PinnedItem, PinnedItemType
from smriti_backend.context.transcript import load_transcript
from smriti_backend.conversations.models import Conversation, SpeakerName
from smriti_backend.guardrails.output import OutputSchemaError, check_schema
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.qa.claims import QAOutputError, parse_object, parse_verdicts
from smriti_backend.search.service import Filters, search
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)

FOLLOW_PROMPT = ("actions.follow_up", 1)
VERIFY_PROMPT = ("actions.follow_up_verify", 1)
OPEN = (ActionStatus.OPEN, ActionStatus.IN_PROGRESS, ActionStatus.BLOCKED, ActionStatus.OVERDUE)
STATUSES = {
    s.value for s in (AssigneeStatus.DONE, AssigneeStatus.IN_PROGRESS, AssigneeStatus.BLOCKED)
}


class FollowUpOutputError(Exception):
    """An LLM reply is unusable (worth a retry)."""


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="allow")


class FollowUpReply(_Lenient):
    updates: list[Any] = []
    mentions: list[Any] = []
    dependencies: list[Any] = []


@dataclass
class Tracked:
    """An open action point as the prompt shows it."""

    key: str
    point_id: uuid.UUID
    title: str
    assignees: list[str]
    deadline: str | None
    reasons: list[str] = field(default_factory=list)

    def render(self) -> str:
        who = ", ".join(self.assignees) or "nobody named"
        when = self.deadline or "none"
        return (
            f"<action_point id={quoteattr(self.key)}>Task: {escape(self.title)}. "
            f"Responsible: {escape(who)}. Deadline: {escape(when)}.</action_point>"
        )


@dataclass
class Proposed:
    kind: str  # update | dependency
    key: str
    refs: list[str]
    quote: str
    status: str | None = None
    who: str | None = None
    blocked_by: str | None = None
    snapshot_id: uuid.UUID | None = None


# --- candidates -----------------------------------------------------------------------


def _attendees(db: Session, conversation: Conversation) -> tuple[set[uuid.UUID], set[str]]:
    users = {conversation.owner_id}
    names = set()
    for name in db.scalars(
        select(SpeakerName.display_name).where(SpeakerName.conversation_id == conversation.id)
    ):
        names.add(name.casefold())
        user_id, _ = resolve_person(db, name, conversation.organization_id)
        if user_id:
            users.add(user_id)
    return users, names


def find_candidates(
    db: Session,
    conversation: Conversation,
    owner: User,
    *,
    limit: int,
    embeddings: EmbeddingGateway | None,
    settings: Settings,
) -> list[Tracked]:
    stmt = restrict_action_points(
        select(ActionPoint).where(
            ActionPoint.origin_conversation_id != conversation.id,
            ActionPoint.status.in_(OPEN),
            ActionPoint.closed_at.is_(None),
        ),
        owner,
    ).order_by(ActionPoint.created_at.desc())
    points = list(db.scalars(stmt.limit(50)))
    if not points:
        return []
    users, names = _attendees(db, conversation)
    workspaces = set(
        db.scalars(
            select(PinnedItem.workspace_id).where(
                PinnedItem.item_type == PinnedItemType.CONVERSATION,
                PinnedItem.item_id == str(conversation.id),
            )
        )
    )
    tracked: list[Tracked] = []
    for point in points:
        assignees = list(
            db.scalars(
                select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == point.id)
            )
        )
        reasons = []
        if any(
            a.confirmed and (a.user_id in users or a.display_name.casefold() in names)
            for a in assignees
        ):
            reasons.append("assignee attended")
        if point.workspace_id is not None and point.workspace_id in workspaces:
            reasons.append("same workspace")
        hits = search(
            db,
            owner,
            point.title,
            filters=Filters(conversation_id=conversation.id),
            limit=3,
            candidates=settings.search_candidates,
            rrf_k=settings.search_rrf_k,
            min_similarity=settings.search_vector_min_similarity,
            embeddings=embeddings,
        ).hits
        if hits:
            reasons.append("topic found in this meeting")
        if not reasons:
            continue
        deadline = db.scalars(
            select(ActionPointDeadline).where(
                ActionPointDeadline.action_point_id == point.id,
                ActionPointDeadline.active.is_(True),
            )
        ).first()
        when = None
        if deadline is not None:
            when = deadline.stated_as or (
                deadline.due_date.isoformat() if deadline.due_date else None
            )
        tracked.append(
            Tracked("", point.id, point.title, [a.display_name for a in assignees], when, reasons)
        )
    tracked.sort(key=lambda t: -len(t.reasons))
    tracked = tracked[:limit]
    for i, t in enumerate(tracked, start=1):
        t.key = f"A{i}"
    return tracked


# --- proposals ------------------------------------------------------------------------


def _refs(value: object, known: set[str]) -> list[str]:
    if isinstance(value, str | int) and not isinstance(value, bool):
        value = [value]
    out: list[str] = []
    for ref in value if isinstance(value, list) else []:
        for part in str(ref).replace(",", " ").split():
            key = part.strip().strip("[]").upper()
            key = f"S{key}" if key.isdigit() else key
            if key in known and key not in out:
                out.append(key)
    return out


def _key(value: object, keys: set[str]) -> str | None:
    key = str(value or "").strip().strip("[]").upper()
    return key if key in keys else None


def _parts(lines: list[Line], max_chars: int) -> list[list[Line]]:
    parts: list[list[Line]] = []
    size = 0
    for x in lines:
        cost = len(x.render()) + 1
        if parts and size + cost <= max_chars:
            parts[-1].append(x)
            size += cost
        else:
            parts.append([x])
            size = cost
    return parts


def propose(
    tracked: Sequence[Tracked],
    lines: list[Line],
    gateway: LLMGateway,
    conversation_id: uuid.UUID,
    max_chars: int,
    log: Log,
) -> tuple[list[Proposed], dict[str, list[str]]]:
    """Proposals, and {action point key: cited refs} for every mention."""
    keys = {t.key for t in tracked}
    proposals: list[Proposed] = []
    mentions: dict[str, list[str]] = {}
    block = "\n".join(t.render() for t in tracked)
    for part, chunk in enumerate(_parts(lines, max_chars), start=1):
        known = {x.ref for x in chunk if not x.line.unclear}  # 10.37: never evidence
        completion = gateway.complete_json(
            get_prompt(*FOLLOW_PROMPT).render(
                action_points=block, transcript="\n".join(escape(x.render()) for x in chunk)
            ),
            purpose="actions.follow_up",
            conversation_id=conversation_id,
            context=[ContextItem("action_point", str(t.point_id), t.key) for t in tracked]
            + [ContextItem("transcript_segment", x.line.segment_id, x.ref) for x in chunk],
        )
        log.calls.append(
            {"step": "follow_up", "part": part, "snapshot_id": str(completion.snapshot_id)}
        )
        try:
            data = parse_object(completion.text)
            check_schema(FollowUpReply, data)
        except (QAOutputError, OutputSchemaError) as exc:
            raise FollowUpOutputError(str(exc)) from exc
        by_ref = {x.ref: x for x in chunk}

        def quoted(
            entry: dict[str, Any],
            what: str,
            known: set[str] = known,
            by_ref: dict[str, Line] = by_ref,
        ) -> tuple[list[str], str] | None:
            refs = _refs(entry.get("citations"), known)
            quote = " ".join(str(entry.get("quote") or "").split())
            if not refs or not quote or said_in(quote, [by_ref[r] for r in refs]) is None:
                log.drop(what, "no exact quote from real cited lines", entry=entry)
                return None
            return refs, quote

        for entry in data.get("updates") or []:
            if not isinstance(entry, dict):
                continue
            key, status = _key(entry.get("action_point"), keys), entry.get("status")
            if key is None or status not in STATUSES:
                log.drop("update", "unknown action point or status", entry=entry)
                continue
            found = quoted(entry, "update")
            if found:
                who = entry.get("who") if isinstance(entry.get("who"), str) else None
                proposals.append(Proposed("update", key, found[0], found[1], status, who,
                                          snapshot_id=completion.snapshot_id))  # fmt: skip
                mentions.setdefault(key, []).extend(found[0])
        for entry in data.get("dependencies") or []:
            if not isinstance(entry, dict):
                continue
            key, blocker = (
                _key(entry.get("action_point"), keys),
                _key(entry.get("blocked_by"), keys),
            )
            if key is None or blocker is None or key == blocker:
                log.drop("dependency", "unknown or self dependency", entry=entry)
                continue
            found = quoted(entry, "dependency")
            if found:
                proposals.append(Proposed("dependency", key, found[0], found[1], blocked_by=blocker,
                                          snapshot_id=completion.snapshot_id))  # fmt: skip
        for entry in data.get("mentions") or []:
            if isinstance(entry, dict) and (key := _key(entry.get("action_point"), keys)):
                refs = _refs(entry.get("citations"), known)
                if refs:
                    mentions.setdefault(key, []).extend(refs)
    return proposals, mentions


def verify(
    proposals: list[Proposed],
    tracked: Sequence[Tracked],
    by_ref: dict[str, Line],
    gateway: LLMGateway,
    conversation_id: uuid.UUID,
    log: Log,
) -> tuple[list[Proposed], uuid.UUID | None]:
    if not proposals:
        return [], None
    titles = {t.key: t.title for t in tracked}
    ids = [f"P{i}" for i in range(1, len(proposals) + 1)]
    blocks = []
    for pid, p in zip(ids, proposals, strict=True):
        if p.kind == "update":
            what = f"Action point: {titles[p.key]}. Proposed status: {p.status}"
            what += f" (about {p.who})." if p.who else "."
        else:
            blocker = titles[p.blocked_by or ""]
            what = f"Action point: {titles[p.key]}. Proposed: it is blocked by: {blocker}."
        evidence = "\n".join(
            f"<line ref={quoteattr(r)}>{escape(by_ref[r].render())}</line>" for r in p.refs
        )
        blocks.append(
            f"<proposal id={quoteattr(pid)}>\n<what>{escape(what)}</what>\n"
            f"<quote>{escape(p.quote)}</quote>\n<evidence>\n{evidence}\n</evidence>\n</proposal>"
        )
    completion = gateway.complete_json(
        get_prompt(*VERIFY_PROMPT).render(proposals="\n".join(blocks)),
        purpose="actions.follow_up_verify",
        conversation_id=conversation_id,
    )
    log.calls.append({"step": "verify", "snapshot_id": str(completion.snapshot_id)})
    try:
        verdicts = parse_verdicts(completion.text, ids)
    except QAOutputError as exc:
        raise FollowUpOutputError(str(exc)) from exc
    kept = []
    for pid, p in zip(ids, proposals, strict=True):
        supported, reason = verdicts.get(pid, (False, "no verdict"))
        if supported:
            kept.append(p)
        else:
            log.drop(p.kind, "not supported by its cited lines", action_point=titles[p.key],
                     reason=reason)  # fmt: skip
    return kept, completion.snapshot_id


def _assignee_for(db: Session, point_id: uuid.UUID, who: str | None) -> uuid.UUID | None:
    if not who:
        return None
    folded = who.casefold()
    for a in db.scalars(
        select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == point_id)
    ):
        if folded in {a.display_name.casefold(), (a.speaker_label or "").casefold()}:
            return a.id
    return None


def follow_up(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    settings: Settings,
    embeddings: EmbeddingGateway | None,
) -> int | None:
    """Propose updates for open action points from this meeting. Returns how many
    proposals were stored, or None if this transcript version was already done."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        owner = db.get(User, conversation.owner_id) if conversation else None
        meeting = load_transcript(db, owner, conversation_id) if owner else None
        if conversation is None or owner is None or meeting is None:
            return None
        if db.scalars(
            select(ActionFollowUp.id).where(ActionFollowUp.transcript_id == meeting.transcript_id)
        ).first():
            return None
        tracked = find_candidates(
            db, conversation, owner, limit=settings.follow_up_max_action_points,
            embeddings=embeddings, settings=settings,
        )  # fmt: skip
    lines = [Line(f"S{i}", x) for i, x in enumerate(meeting.lines, start=1)]
    by_ref = {x.ref: x for x in lines}
    log = Log()
    proposals, mentions, verify_snapshot = [], {}, None
    if tracked:
        proposals, mentions = propose(
            tracked, lines, gateway, conversation_id, settings.summary_chunk_chars, log
        )
        proposals, verify_snapshot = verify(
            proposals, tracked, by_ref, gateway, conversation_id, log
        )
    by_key = {t.key: t for t in tracked}

    with sessions.begin() as db:
        if (
            db.get(Conversation, conversation_id) is None
            or db.scalars(
                select(ActionFollowUp.id).where(
                    ActionFollowUp.transcript_id == meeting.transcript_id
                )
            ).first()
        ):
            return None
        stored = deps = 0
        for p in proposals:
            point_id = by_key[p.key].point_id
            segs = [by_ref[r].line.segment_id for r in p.refs]
            if p.kind == "update":
                db.add(
                    StatusProposal(
                        action_point_id=point_id,
                        assignee_id=_assignee_for(db, point_id, p.who),
                        conversation_id=conversation_id,
                        proposed_status=AssigneeStatus(p.status),
                        quote=p.quote,
                        segment_ids=segs,
                        snapshot_id=p.snapshot_id,
                        verify_snapshot_id=verify_snapshot,
                    )
                )
                stored += 1
            else:
                blocker = by_key[p.blocked_by or ""].point_id
                if db.get(ActionPointDependency, (point_id, blocker)) is None:
                    db.add(ActionPointDependency(action_point_id=point_id, blocked_by_id=blocker,
                                                 evidence_segment_ids=segs))  # fmt: skip
                    deps += 1
                mentions.setdefault(p.key, []).extend(p.refs)
        added = 0
        for key, refs in mentions.items():
            point_id = by_key[key].point_id
            exists = db.scalars(
                select(ActionPointMention.id).where(
                    ActionPointMention.action_point_id == point_id,
                    ActionPointMention.conversation_id == conversation_id,
                )
            ).first()
            if exists is None:
                segs = list(dict.fromkeys(by_ref[r].line.segment_id for r in refs))
                db.add(ActionPointMention(action_point_id=point_id, conversation_id=conversation_id,
                                          kind="follow_up", segment_ids=segs))  # fmt: skip
                added += 1
        db.add(
            ActionFollowUp(
                conversation_id=conversation_id, transcript_id=meeting.transcript_id,
                candidates=[{"action_point_id": str(t.point_id), "key": t.key, "reasons": t.reasons}
                            for t in tracked],
                calls=log.calls, dropped=log.dropped, proposals=stored, mentions=added,
                dependencies=deps,
            )
        )  # fmt: skip
        record(db, actor_id=None, action=AuditAction.CREATE, resource_type="action_follow_up",
               resource_id=meeting.transcript_id,
               details={"conversation_id": str(conversation_id), "candidates": len(tracked),
                        "proposals": stored, "mentions": added, "dependencies": deps,
                        "dropped": len(log.dropped)})  # fmt: skip
    logger.info("conversation %s: follow-up of %d action point(s): %d proposal(s)",
                conversation_id, len(tracked), stored)  # fmt: skip
    return stored


# --- a person decides -----------------------------------------------------------------


class DecisionError(Exception):
    pass


def decide(db: Session, proposal: StatusProposal, user: User, confirm: bool) -> ActionPoint:
    """Confirm (apply the status) or reject a pending proposal. The caller has
    checked that `user` may decide, audits and commits."""
    from smriti_backend.actions.service import refresh_status

    if proposal.state != ProposalState.PENDING:
        raise DecisionError(f"already {proposal.state.value}")
    point = db.get(ActionPoint, proposal.action_point_id)
    assert point is not None
    proposal.decided_by, proposal.decided_at = user.id, datetime.now(UTC)
    if not confirm:
        proposal.state = ProposalState.REJECTED
        return point
    status = proposal.proposed_status
    if proposal.assignee_id is not None:
        targets = [db.get(ActionPointAssignee, proposal.assignee_id)]
    else:
        targets = list(
            db.scalars(
                select(ActionPointAssignee).where(
                    ActionPointAssignee.action_point_id == point.id,
                    ActionPointAssignee.confirmed.is_(True),
                )
            )
        )
    targets = [t for t in targets if t is not None]
    if any(not t.confirmed for t in targets):
        raise DecisionError("unconfirmed speaker: confirm the speaker's name first")
    for t in targets:
        t.status = status
    if not targets and status == AssigneeStatus.DONE:
        from smriti_backend.actions.alerts import on_status_change

        old, point.status = point.status, ActionStatus.DONE
        on_status_change(db, point, old, ActionStatus.DONE)
        point.closed_by, point.closed_at = user.id, datetime.now(UTC)
        point.close_reason = f"confirmed from a later meeting: {proposal.quote[:200]}"
    proposal.state = ProposalState.CONFIRMED
    refresh_status(db, point)
    return point


def dry_follow_up(
    tracked: Sequence[Tracked],
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    settings: Settings,
) -> list[Proposed]:
    """Proposals (verified) for given action points in a meeting, without storing
    anything (golden evaluation of follow-up)."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        owner = db.get(User, conversation.owner_id) if conversation else None
        meeting = load_transcript(db, owner, conversation_id) if owner else None
    if meeting is None:
        return []
    lines = [Line(f"S{i}", x) for i, x in enumerate(meeting.lines, start=1)]
    log = Log()
    proposals, _ = propose(
        tracked, lines, gateway, conversation_id, settings.summary_chunk_chars, log
    )
    kept, _ = verify(proposals, tracked, {x.ref: x for x in lines}, gateway, conversation_id, log)
    return kept

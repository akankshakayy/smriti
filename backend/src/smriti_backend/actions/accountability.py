"""Accountability views (plan 10.7): facts and sources, never judgement.

Each fact is a sentence built by code from stored records (no LLM), with links
to where it comes from:

- the status, and each assignee with their own status;
- the deadline with its source: stated (with the words said), set by Smriti
  (accepted or not), or changed by a person (and what it was before);
- how long ago a binding deadline passed;
- the meetings it came up in since;
- confirmed and pending updates, or "no completion evidence";
- what it is blocked by.

The wording describes records ("Due 12 Nov (accepted 6 Nov by Priya). Discussed in
2 meetings since; no completion evidence."). It never says who is to blame and
never judges anyone; tests check for blaming words.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointDependency,
    AssigneeStatus,
    DeadlineSource,
    ProposalState,
)
from smriti_backend.actions.service import Loaded, load
from smriti_backend.actions.status import is_overdue, local_today
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation

STATUS_WORDS = {
    "open": "open", "in_progress": "in progress", "blocked": "blocked", "overdue": "overdue",
    "done": "done", "dropped": "dropped", "pending": "pending",
}  # fmt: skip


@dataclass
class Source:
    conversation_id: uuid.UUID
    conversation_title: str
    segment_ids: list[str] = field(default_factory=list)


@dataclass
class Fact:
    text: str
    sources: list[Source] = field(default_factory=list)


def _day(d: date | None) -> str:
    return f"{d.day} {d.strftime('%b')}" if d else "no date"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _name(db: Session, user_id: uuid.UUID | None) -> str:
    user = db.get(User, user_id) if user_id else None
    return (user.display_name or user.username) if user else "someone"


def facts(db: Session, point: ActionPoint, today: date | None = None) -> list[Fact]:
    today = today or local_today()
    x: Loaded = load(db, point)
    titles: dict[uuid.UUID, str] = {}

    def meeting(cid: uuid.UUID) -> str:
        if cid not in titles:
            c = db.get(Conversation, cid)
            titles[cid] = c.title if c else "a meeting"
        return titles[cid]

    origin = Source(point.origin_conversation_id, meeting(point.origin_conversation_id),
                    point.evidence_segment_ids)  # fmt: skip
    out = [Fact(f"Status: {STATUS_WORDS[x.status.value]}. Raised in “{origin.conversation_title}”.",
                [origin])]  # fmt: skip

    if x.assignees:
        parts = []
        for a in x.assignees:
            label = a.display_name if a.confirmed else f"{a.display_name}, not yet confirmed"
            parts.append(f"{label} ({STATUS_WORDS[a.status.value]})")
        out.append(Fact("Assignees: " + "; ".join(parts) + "."))
    else:
        out.append(Fact("No assignee was named."))

    d = x.deadline
    if d is None:
        out.append(Fact("No deadline."))
    elif d.source == DeadlineSource.STATED:
        if d.due_date is None:
            text = f"Deadline stated as “{d.stated_as}”; no date could be worked out from it."
        else:
            text = f"Due {_day(d.due_date)} (stated in the meeting as “{d.stated_as}”)."
        out.append(Fact(text, [Source(point.origin_conversation_id, origin.conversation_title,
                                      d.evidence_segment_ids)]))  # fmt: skip
    elif d.source == DeadlineSource.SMRITI_SET:
        if d.acceptance == Acceptance.ACCEPTED:
            accepted = _day(d.accepted_at.date() if d.accepted_at else None)
            by = _name(db, d.accepted_by)
            text = f"Due {_day(d.due_date)} (set by Smriti; accepted {accepted} by {by})."
        else:
            text = f"Due {_day(d.due_date)} (set by Smriti; not yet accepted, so not binding)."
        out.append(Fact(text))
    else:
        previous = next((p for p in x.deadlines if not p.active), None)
        was = f"; was {_day(previous.due_date)}" if previous else ""
        out.append(Fact(f"Due {_day(d.due_date)} (changed by {_name(db, d.set_by)} on "
                        f"{_day(d.created_at.date())}{was})."))  # fmt: skip
    if is_overdue(d, today) and x.status.value not in ("done", "dropped"):
        days = (today - d.due_date).days  # type: ignore[union-attr,operator]
        out.append(Fact(f"The binding deadline passed {_plural(days, 'day')} ago."))

    later = [m for m in x.mentions if m.conversation_id != point.origin_conversation_id]
    if later:
        names = ", ".join(f"“{meeting(m.conversation_id)}”" for m in later)
        out.append(Fact(f"Discussed in {_plural(len(later), 'meeting')} since: {names}.",
                        [Source(m.conversation_id, meeting(m.conversation_id), m.segment_ids)
                         for m in later]))  # fmt: skip
    else:
        out.append(Fact("Not discussed in any later meeting."))

    confirmed = [p for p in x.proposals if p.state == ProposalState.CONFIRMED]
    pending = [p for p in x.proposals if p.state == ProposalState.PENDING]
    for p in confirmed:
        when = _day(p.decided_at.date() if p.decided_at else None)
        said = f"“{meeting(p.conversation_id)}”: “{p.quote}”"
        out.append(
            Fact(
                f"Update confirmed by {_name(db, p.decided_by)} on {when}: "
                f"{STATUS_WORDS[p.proposed_status.value]} ({said}).",
                [Source(p.conversation_id, meeting(p.conversation_id), p.segment_ids)],
            )
        )
    if pending:
        out.append(Fact(f"{_plural(len(pending), 'proposed update')} waiting for confirmation.",
                        [Source(p.conversation_id, meeting(p.conversation_id), p.segment_ids)
                         for p in pending]))  # fmt: skip
    done_evidence = (
        x.status.value == "done"
        or any(p.proposed_status == AssigneeStatus.DONE for p in confirmed)
        or (x.assignees and all(a.status == AssigneeStatus.DONE for a in x.assignees))
    )
    if not done_evidence:
        out.append(Fact("No completion evidence yet."))

    for blocker_id in x.blocked_by:
        blocker = db.get(ActionPoint, blocker_id)
        if blocker is not None:
            out.append(
                Fact(f"Blocked by “{blocker.title}” ({STATUS_WORDS[blocker.status.value]}).")
            )
    return out


def assigned_to(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Action points where `user_id` is a confirmed assignee."""
    from smriti_backend.actions.models import ActionPointAssignee

    return list(
        db.scalars(
            select(ActionPointAssignee.action_point_id).where(
                ActionPointAssignee.user_id == user_id, ActionPointAssignee.confirmed.is_(True)
            )
        )
    )


__all__ = ["ActionPointDependency", "Fact", "Source", "assigned_to", "facts"]

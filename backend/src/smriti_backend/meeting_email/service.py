"""Daily meeting e-mail (plan 18.6): permission per meeting, grouping, sending.

    ask_owner(db, conversation_id, settings)      # after the summary is evaluated
    decide(db, conversation, user, send, ids)     # the owner's yes / no (+ recipients)
    set_grouping(db, user, groups)                # how tonight's meetings are combined
    send_for_user(db, user, mailer, settings)     # the evening e-mail(s) of one owner
    run_evening(sessions, mailer, settings)       # every owner with approved meetings

Nothing is sent without the owner's yes for that meeting. With two or more approved
meetings waiting, nothing is sent until the owner says how they are grouped (one
e-mail, one per meeting, or their own groups); approving another meeting asks again.
Each recipient gets their own e-mail with only the meetings chosen for them. The text
is the summary items shown to employees and the meeting's cited action points, read
with the owner's own permissions at sending time and passed through `for_channel`
(every claim cited, PII scrubbed). Only a checked summary is e-mailed: while the newest
version's is not checked, the last checked one goes out and the e-mail says so; with none
the meeting is held and its owner told. While the newest version is still being made, and
for every approval after the sending time, the e-mail waits for that version's checked
summary and goes out within a minute of it, also after midnight (`ensure_ready_sends`,
owner rule 30-Dec). Rows hold ids and states only. Every send is in the
audit log: whose meetings, which ones, when, and each recipient's address and result;
never a title or any text.
"""

import html
import json
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import ActionPoint, DeadlineSource
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import for_channel
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.queue import JobQueue
from smriti_backend.jobs.states import JobStatus
from smriti_backend.meeting_email.mailer import Mailer, MailError, OutgoingEmail
from smriti_backend.meeting_email.models import (
    EmailRecipient,
    EmailSend,
    MeetingEmail,
    MeetingEmailState,
)
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.config import sign_in_domain
from smriti_backend.orgs.models import Organization
from smriti_backend.pii.service import redacted_texts
from smriti_backend.settings import Settings
from smriti_backend.summaries.edits import edited_texts
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    SummaryItemKind,
)
from smriti_backend.summaries.speakers import (
    TO_BE_CONFIRMED,
    mentions_name,
    neutral,
    suggested_only_names,
)

logger = logging.getLogger(__name__)

STAGE = "meeting_email"
ASK_KIND = "meeting_email_ask"
GROUPING_KIND = "meeting_email_grouping"
SENT_KIND = "meeting_email_sent"
PROBLEM_KIND = "meeting_email_problem"
# "unsupported" and never-judged items are not e-mailed.
CHECKED_VERDICTS = ("supported", "partial")
NO_CHECKED_SUMMARY = "summary_not_checked_yet"
SUMMARY_COMING = "summary_not_ready"
# Until these are done, the version readers will see has no complete checked summary.
COMING_STAGES = (
    "transcribe",
    "transcribe_indic",
    "ingest_transcription",
    "diarize",
    "screen",
    "summarize",
    "evaluate_summary",
    "extract_actions",
)
# An approval in the small hours belongs to the evening before.
NIGHT_ENDS = time(5)
EARLIER_SUMMARY = (
    "Please note: this summary is from an earlier version of the meeting. The newest "
    "version's summary has not been checked yet, so names or details may still change."
)


class MeetingEmailError(Exception):
    """A request the rules refuse; `status` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# --- time ------------------------------------------------------------------------


def _zone(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.local_timezone)


def send_time(settings: Settings) -> time:
    hh, mm = settings.meeting_email_time.split(":")
    return time(int(hh), int(mm))


def next_send_at(settings: Settings, now: datetime | None = None) -> datetime:
    """Today's sending time if it is still ahead, else tomorrow's (local time)."""
    local = (now or datetime.now(UTC)).astimezone(_zone(settings))
    at = datetime.combine(local.date(), send_time(settings), _zone(settings))
    return at if local < at else at + timedelta(days=1)


def past_send_time(settings: Settings, now: datetime | None = None) -> bool:
    local = (now or datetime.now(UTC)).astimezone(_zone(settings))
    return local.time() >= send_time(settings)


def is_late(settings: Settings, now: datetime | None = None) -> bool:
    """After the sending time, the night that follows included."""
    local = (now or datetime.now(UTC)).astimezone(_zone(settings))
    return past_send_time(settings, now) or local.time() < NIGHT_ENDS


def being_made(db: Session, conversation_id: uuid.UUID) -> bool:
    """A newer version or its summary is on its way (Run again versions wait for a
    person's choice, so they do not count)."""
    return (
        db.scalars(
            select(Job.id)
            .where(
                Job.conversation_id == conversation_id,
                Job.stage.in_(COMING_STAGES),
                Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
                ~Job.payload.has_key("run_id"),
            )
            .limit(1)
        ).first()
        is not None
    )


def newest_checked(db: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    """The checked summary of the version readers see, once nothing newer is coming."""
    checked = db.scalars(
        select(Summary.id).where(
            Summary.conversation_id == conversation_id,
            Summary.transcript_id.in_(current_transcript_ids()),
            Summary.replaced_at.is_(None),
            Summary.evaluated_at.is_not(None),
        )
    ).first()
    return None if checked is None or being_made(db, conversation_id) else checked


def ensure_ready_sends(
    db: Session, queue: JobQueue, settings: Settings, now: datetime | None = None
) -> int:
    """Every minute: approved meetings whose sending time has passed go out as soon as
    their newest version has a checked summary (the caller commits). One try per summary,
    so a refusing mail server is not asked every minute. Returns the jobs queued."""
    if not settings.meeting_email_enabled or not settings.smtp_configured:
        return 0
    now = now or datetime.now(UTC)
    last_time = next_send_at(settings, now) - timedelta(days=1)
    queued = 0
    for user_id in owners_waiting(db):
        rows = waiting(db, user_id)
        if needs_grouping(rows):
            continue
        fresh = []
        for r in rows:
            decided = r.decided_at
            if decided is None or not (decided <= last_time or is_late(settings, decided)):
                continue  # approved today: it waits for this evening
            summary = newest_checked(db, r.conversation_id)
            if summary is None:
                continue
            tried = select(Job.id).where(
                Job.stage == STAGE, Job.payload["summaries"].has_key(str(summary))
            )
            if db.scalars(tried.limit(1)).first() is None:
                fresh.append(str(summary))
        if fresh:
            queue.enqueue(
                STAGE, {"user_id": str(user_id), "late": True, "summaries": fresh}, session=db
            )
            queued += 1
    return queued


def ensure_evening_job(
    db: Session, queue: JobQueue, settings: Settings, now: datetime | None = None
) -> bool:
    """Queue today's evening job once it is past the sending time (the caller
    commits; called every minute by the worker). True if one was queued. A run that had
    no mail server does not count once there is one: today's approved meetings still go
    out today."""
    if not settings.meeting_email_enabled or not past_send_time(settings, now):
        return False
    day = (now or datetime.now(UTC)).astimezone(_zone(settings)).date().isoformat()
    mail = settings.smtp_configured
    done = select(Job.id).where(Job.stage == STAGE, cast(Job.payload["day"].astext, String) == day)
    if mail:
        done = done.where(Job.payload["mail"].astext == "true")
    if db.scalars(done).first():
        return False
    queue.enqueue(STAGE, {"day": day, "mail": mail}, session=db)
    return True


def send_now_if_late(db: Session, queue: JobQueue, user: User, settings: Settings) -> bool:
    """After an owner's yes (or grouping): once today's sending time has passed, their
    approved meetings go out right away instead of tomorrow (the caller commits). Not
    while two or more still wait for their grouping: choosing it sends them."""
    if not settings.meeting_email_enabled or not is_late(settings):
        return False
    rows = waiting(db, user.id)
    if not rows or needs_grouping(rows):
        return False
    if not any(newest_checked(db, r.conversation_id) for r in rows):
        return False  # `ensure_ready_sends` sends it when its summary is checked
    queue.enqueue(STAGE, {"user_id": str(user.id), "late": True}, session=db)
    return True


# --- recipients ------------------------------------------------------------------


def allowed_domains(db: Session, user: User, settings: Settings) -> frozenset[str]:
    if settings.meeting_email_domains:
        return settings.meeting_email_domains
    org = db.get(Organization, user.organization_id)
    domain = sign_in_domain(org, settings) if org else None
    return frozenset({domain}) if domain else frozenset()


def check_address(db: Session, user: User, settings: Settings, address: str) -> str:
    address = address.strip()
    local, at, domain = address.rpartition("@")
    if not at or not local or "." not in domain or any(c.isspace() for c in address):
        raise MeetingEmailError(422, "That is not an e-mail address.")
    allowed = allowed_domains(db, user, settings)
    if not allowed:
        raise MeetingEmailError(
            422, "No e-mail domain is allowed yet (MEETING_EMAIL_DOMAINS or the sign-in domain)."
        )
    if domain.lower() not in allowed:
        raise MeetingEmailError(
            422, f"Only addresses at {', '.join(sorted(allowed))} can get meeting e-mails."
        )
    return address


def recipients_of(db: Session, user_id: uuid.UUID) -> list[EmailRecipient]:
    return list(
        db.scalars(
            select(EmailRecipient)
            .where(EmailRecipient.user_id == user_id)
            .order_by(EmailRecipient.created_at)
        )
    )


def _active_ids(db: Session, user_id: uuid.UUID) -> list[str]:
    return [str(r.id) for r in recipients_of(db, user_id) if r.active]


# --- asking and deciding -----------------------------------------------------------


def _notify(
    db: Session,
    user_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    conversation_id: uuid.UUID | None = None,
) -> None:
    db.add(
        Notification(user_id=user_id, kind=kind, conversation_id=conversation_id, payload=payload)
    )


def _mark_read(db: Session, user_id: uuid.UUID, kind: str, conversation_id: object = None) -> None:
    stmt = update(Notification).where(
        Notification.user_id == user_id, Notification.kind == kind, Notification.read_at.is_(None)
    )
    if conversation_id is not None:
        stmt = stmt.where(Notification.conversation_id == conversation_id)
    db.execute(stmt.values(read_at=datetime.now(UTC)))


def ask_owner(db: Session, conversation_id: uuid.UUID, settings: Settings) -> bool:
    """Ask the meeting's owner once whether it may go in the daily e-mail (the caller
    commits). True if asked now."""
    if not settings.meeting_email_enabled:
        return False
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        return False
    if db.scalars(
        select(MeetingEmail.id).where(MeetingEmail.conversation_id == conversation_id)
    ).first():
        return False
    db.add(
        MeetingEmail(
            conversation_id=conversation_id,
            user_id=conversation.owner_id,
            state=MeetingEmailState.ASKED,
            recipient_ids=[],
        )
    )
    _notify(db, conversation.owner_id, ASK_KIND, {}, conversation_id)
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="meeting_email",
        resource_id=conversation_id,
        details={"asked": True},
    )
    return True


def waiting(db: Session, user_id: uuid.UUID) -> list[MeetingEmail]:
    """Approved meetings not sent yet, oldest first."""
    return list(
        db.scalars(
            select(MeetingEmail)
            .where(
                MeetingEmail.user_id == user_id,
                MeetingEmail.state == MeetingEmailState.APPROVED,
            )
            .order_by(MeetingEmail.decided_at, MeetingEmail.id)
        )
    )


def needs_grouping(rows: list[MeetingEmail]) -> bool:
    return len(rows) >= 2 and any(r.group_no is None for r in rows)


def _reset_grouping(db: Session, user_id: uuid.UUID) -> None:
    rows = waiting(db, user_id)
    for r in rows:
        r.group_no = None
    _mark_read(db, user_id, GROUPING_KIND)
    if len(rows) >= 2:
        _notify(db, user_id, GROUPING_KIND, {"meetings": len(rows)})


def decide(
    db: Session,
    conversation: Conversation,
    user: User,
    send: bool,
    recipient_ids: list[uuid.UUID] | None,
) -> MeetingEmail:
    """The owner's decision for one meeting (the caller audits and commits)."""
    if conversation.owner_id != user.id:
        raise MeetingEmailError(403, "Only the meeting's owner decides what is e-mailed.")
    row = db.scalars(
        select(MeetingEmail).where(MeetingEmail.conversation_id == conversation.id)
    ).first()
    if row is not None and row.state == MeetingEmailState.SENT:
        raise MeetingEmailError(409, "This meeting was already e-mailed.")
    own = {str(r.id): r for r in recipients_of(db, user.id)}
    if recipient_ids is None:
        chosen = [i for i, r in own.items() if r.active]
    else:
        chosen = [str(i) for i in dict.fromkeys(recipient_ids)]
        if any(i not in own for i in chosen):
            raise MeetingEmailError(422, "Pick recipients from your own list.")
    if send and not chosen:
        raise MeetingEmailError(422, "Add at least one recipient first (Settings > Notifications).")
    if row is None:
        row = MeetingEmail(
            conversation_id=conversation.id, user_id=user.id, state=MeetingEmailState.ASKED
        )
        db.add(row)
    was_waiting = row.state == MeetingEmailState.APPROVED
    row.state = MeetingEmailState.APPROVED if send else MeetingEmailState.DECLINED
    row.recipient_ids = chosen if send else []
    row.decided_at = datetime.now(UTC)
    row.group_no = None
    db.flush()
    _mark_read(db, user.id, ASK_KIND, conversation.id)
    if send or was_waiting:
        # The set of tonight's meetings changed: ask again how to group them.
        _reset_grouping(db, user.id)
    return row


def set_grouping(db: Session, user: User, groups: list[list[uuid.UUID]]) -> list[MeetingEmail]:
    """`groups`: each inner list is one e-mail; together exactly the waiting meetings."""
    rows = waiting(db, user.id)
    by_id = {r.conversation_id: r for r in rows}
    flat = [c for g in groups for c in g]
    if any(not g for g in groups) or len(flat) != len(set(flat)) or set(flat) != set(by_id):
        raise MeetingEmailError(
            422, "Each meeting waiting for tonight must be in exactly one e-mail."
        )
    for n, group in enumerate(groups, start=1):
        for cid in group:
            by_id[cid].group_no = n
    _mark_read(db, user.id, GROUPING_KIND)
    return rows


# --- composing ----------------------------------------------------------------------


@dataclass
class MeetingContent:
    conversation_id: uuid.UUID
    title: str
    when: datetime | None
    # (kind label, text, segment ids)
    items: list[tuple[str, str, list[str]]] = field(default_factory=list)
    uncited_actions: int = 0
    # Items naming a person Smriti only suggested as a speaker: never e-mailed.
    unconfirmed_left_out: int = 0
    owners_to_be_confirmed: int = 0
    # Only a summary the evaluator has checked is ever e-mailed; without one: held.
    summary_checked: bool = False
    # Said under the title when the summary is an earlier version's.
    note: str | None = None


SECTION = {
    SummaryItemKind.POINT: "Summary",
    SummaryItemKind.DECISION: "Decisions",
    SummaryItemKind.COMMITMENT: "Commitments",
}


def _deadline_text(d: Any) -> str:  # noqa: ANN401
    if d is None:
        return "deadline unknown"
    when = d.due_date.isoformat() if d.due_date else (d.stated_as or "date unknown")
    if d.source == DeadlineSource.STATED:
        return f"stated: {d.stated_as or when}"
    if d.source == DeadlineSource.SMRITI_SET:
        state = "accepted" if d.acceptance == "accepted" else "not yet accepted"
        return f"set by Smriti ({state}): {when}"
    return f"set by {d.set_by_name or 'a person'}: {when}"


def load_content(db: Session, owner: User, conversation_id: uuid.UUID) -> MeetingContent | None:
    """What may go out for one meeting, read with the owner's permissions."""
    from smriti_backend.actions.router import action_point_outs

    conversation = db.scalars(
        restrict_to_accessible(
            select(Conversation).where(Conversation.id == conversation_id),
            owner,
            Conversation.id,
        )
    ).first()
    if conversation is None:
        return None
    out = MeetingContent(
        conversation.id,
        conversation.title,
        conversation.recording_completed_at or conversation.created_at,
    )
    checked = select(Summary).where(
        Summary.conversation_id == conversation.id, Summary.evaluated_at.is_not(None)
    )
    summary = db.scalars(
        checked.where(
            Summary.transcript_id.in_(current_transcript_ids()), Summary.replaced_at.is_(None)
        )
    ).first()
    if summary is None:
        summary = db.scalars(
            checked.order_by(Summary.evaluated_at.desc(), Summary.created_at.desc()).limit(1)
        ).first()
        if summary is not None:
            out.note = EARLIER_SUMMARY
    if summary is not None:
        out.summary_checked = True
        items = list(
            db.scalars(
                select(SummaryItem)
                .where(
                    SummaryItem.summary_id == summary.id,
                    SummaryItem.verdict.in_(CHECKED_VERDICTS),
                )
                .order_by(SummaryItem.position)
            )
        )
        cites: dict[uuid.UUID, list[str]] = defaultdict(list)
        for item_id, seg in db.execute(
            select(SummaryCitation.item_id, SummaryCitation.segment_id)
            .where(SummaryCitation.item_id.in_([i.id for i in items]))
            .order_by(SummaryCitation.position)
        ):
            cites[item_id].append(str(seg))
        corrected = edited_texts(db, [i.id for i in items])
        for kind in (SummaryItemKind.POINT, SummaryItemKind.DECISION, SummaryItemKind.COMMITMENT):
            for i in items:
                if i.kind != kind:
                    continue
                text = corrected.get(i.id, i.text)
                if i.verdict == "partial":
                    text += " (check this)"
                out.items.append((SECTION[kind], text, cites[i.id]))
    points = list(
        db.scalars(
            restrict_action_points(
                select(ActionPoint)
                .where(ActionPoint.origin_conversation_id == conversation.id)
                .order_by(ActionPoint.created_at),
                owner,
            )
        )
    )
    for p in action_point_outs(db, owner, points):
        if not p.evidence_segment_ids:
            out.uncited_actions += 1  # added by hand: nothing to cite, so not e-mailed
            continue
        names = [a.display_name for a in p.assignees if a.confirmed]
        if not names or len(names) < len(p.assignees):
            names.append(TO_BE_CONFIRMED)
            out.owners_to_be_confirmed += 1
        who = ", ".join(names)
        state = p.status.value.replace("_", " ")
        text = f"{p.title} (Owner: {who}; {_deadline_text(p.deadline)}; status: {state})"
        out.items.append(("Action points", text, [str(s) for s in p.evidence_segment_ids]))
    return _confirmed_names_only(db, out)


def _confirmed_names_only(db: Session, out: MeetingContent) -> MeetingContent:
    """No speaker nobody confirmed leaves Smriti: "Speaker 3" becomes "a participant", and
    an item naming a person Smriti only suggested is left out unless its cited lines say
    that name (matching may have finished after the summary was checked)."""
    suggested = suggested_only_names(db, out.conversation_id)
    cited = {uuid.UUID(s) for _, _, cites in out.items for s in cites}
    said: dict[str, str] = {}
    if suggested and cited:
        rows = list(
            db.scalars(
                select(TranscriptSegment).where(
                    TranscriptSegment.id.in_(cited),
                    TranscriptSegment.conversation_id == out.conversation_id,
                )
            )
        )
        said = {str(sid): text for sid, text in redacted_texts(db, rows).items()}
    kept = []
    for kind, text, cites in out.items:
        lines = " ".join(said.get(s, "") for s in cites)
        if any(mentions_name(text, n) and not mentions_name(lines, n) for n in suggested):
            out.unconfirmed_left_out += 1
        else:
            kept.append((kind, neutral(text), cites))
    out.items = kept
    return out


def _link(settings: Settings, conversation_id: uuid.UUID, seg: str | None = None) -> str | None:
    if not settings.public_base_url:
        return None
    return f"{settings.public_base_url}/conversations/{conversation_id}" + (
        f"?seg={seg}" if seg else ""
    )


def contact_of(owner: User, settings: Settings) -> str:
    """Whom to ask about an e-mail: the configured contact, else the meeting's owner."""
    return settings.meeting_email_contact or owner.email or f"{owner.display_name} in Smriti"


def footer_text(contact: str) -> str:
    return f"Sent by Smriti, Eko's meeting recorder app. Questions? Contact {contact}."


def compose(
    meetings: list[MeetingContent], to: str, settings: Settings, contact: str
) -> OutgoingEmail:
    """One e-mail with these meetings; every claim cited, PII scrubbed (for_channel)."""
    zone = _zone(settings)
    message = for_channel(
        {
            "kind": "meeting_email",
            "claims": [
                {"text": text, "citations": cites} for m in meetings for _, text, cites in m.items
            ],
            "titles": [m.title for m in meetings],
        }
    )
    claims = iter(message["claims"])
    titles = iter(message["titles"])
    text_parts: list[str] = []
    html_parts: list[str] = []
    for m in meetings:
        title = next(titles)
        when = m.when.astimezone(zone).strftime("%d %b %Y, %H:%M") if m.when else ""
        meeting_link = _link(settings, m.conversation_id)
        text_parts.append(f"{title}\n{when}\n" + (f"{meeting_link}\n" if meeting_link else ""))
        head = html.escape(title)
        if meeting_link:
            head = f'<a href="{html.escape(meeting_link)}">{head}</a>'
        html_parts.append(f'<h2>{head}</h2><p style="color:#555">{html.escape(when)}</p>')
        if m.note:
            text_parts.append(f"{m.note}\n")
            html_parts.append(f"<p><strong>{html.escape(m.note)}</strong></p>")
        section = None
        for kind, _, _ in m.items:
            claim = next(claims)
            if kind != section:
                if section is not None:
                    html_parts.append("</ul>")
                section = kind
                text_parts.append(f"\n{kind}:")
                html_parts.append(f"<h3>{html.escape(kind)}</h3><ul>")
            link = _link(settings, m.conversation_id, claim["citations"][0])
            text_parts.append(f"- {claim['text']}" + (f" [{link}]" if link else ""))
            source = f' <a href="{html.escape(link)}">(where it was said)</a>' if link else ""
            html_parts.append(f"<li>{html.escape(claim['text'])}{source}</li>")
        if section is not None:
            html_parts.append("</ul>")
        if not m.items:
            text_parts.append("No summary or action points yet.")
            html_parts.append("<p>No summary or action points yet.</p>")
        if m.uncited_actions:
            note = f"{m.uncited_actions} action point(s) added by hand are in Smriti."
            text_parts.append(note)
            html_parts.append(f"<p>{html.escape(note)}</p>")
        text_parts.append("")
    footer = (
        f"{footer_text(contact)} You get this because the meeting's owner chose to share it "
        "with you. An owner says "
        '"to be confirmed" and a deadline "unknown" or "set by Smriti" when the meeting did '
        "not make it certain."
    )
    subject = (
        f"Smriti: {next(iter(message['titles']), 'meeting')}"
        if len(meetings) == 1
        else f"Smriti: {len(meetings)} meetings"
    )
    return OutgoingEmail(
        to=to,
        subject=subject,
        text="\n".join(text_parts) + "\n--\n" + footer + "\n",
        html=(
            '<div style="font-family:sans-serif;max-width:680px">'
            + "".join(html_parts)
            + f'<hr><p style="color:#777;font-size:12px">{html.escape(footer)}</p></div>'
        ),
    )


# --- sending ------------------------------------------------------------------------


@dataclass
class SendResult:
    emails: int = 0
    meetings: int = 0
    failed: int = 0
    waiting_for: str | None = None  # grouping | mail_server | summary_not_checked_yet | None


def send_for_user(
    db: Session,
    user: User,
    mailer: Mailer | None,
    settings: Settings,
    only: uuid.UUID | None = None,
    late: bool = False,
) -> SendResult:
    """Send this owner's approved meetings now, as they grouped them (the caller
    commits; each group's result is flushed as it goes). `only`: just this meeting, on
    its own, leaving the others and their grouping for the evening. `late`: only with
    the newest version's checked summary, never an earlier one."""
    result = SendResult()
    # One send at a time per owner: a late approval's job and the evening job may meet,
    # and the second must see what the first already sent.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"meeting_email:{user.id}"))))
    rows = [r for r in waiting(db, user.id) if only is None or r.conversation_id == only]
    if not rows:
        return result
    if only is None and needs_grouping(rows):
        result.waiting_for = "grouping"
        if not db.scalars(
            select(Notification.id).where(
                Notification.user_id == user.id,
                Notification.kind == GROUPING_KIND,
                Notification.read_at.is_(None),
            )
        ).first():
            _notify(db, user.id, GROUPING_KIND, {"meetings": len(rows), "held": True})
        return result
    if mailer is None:
        result.waiting_for = "mail_server"
        _notify(db, user.id, PROBLEM_KIND, {"reason": "mail_server_not_set", "meetings": len(rows)})
        return result
    addresses = {str(r.id): r.address for r in recipients_of(db, user.id) if r.active}
    groups: dict[int, list[MeetingEmail]] = defaultdict(list)
    for r in rows:
        groups[r.group_no or 1].append(r)
    for _, members in sorted(groups.items()):
        if only is None and any(
            newest_checked(db, r.conversation_id) is None
            and (late or being_made(db, r.conversation_id))
            for r in members
        ):
            result.waiting_for = SUMMARY_COMING  # stays approved: `ensure_ready_sends`
            continue
        contents = {r.conversation_id: load_content(db, user, r.conversation_id) for r in members}
        held = [r for r in members if (c := contents[r.conversation_id]) and not c.summary_checked]
        for r in held:  # stays approved: tried again the next evening
            result.waiting_for = NO_CHECKED_SUMMARY
            payload = {"reason": NO_CHECKED_SUMMARY, "meetings": 1}
            _notify(db, user.id, PROBLEM_KIND, payload, r.conversation_id)
        members = [r for r in members if r not in held]
        if not members:
            continue
        per_recipient: dict[str, list[MeetingContent]] = defaultdict(list)
        for r in members:
            content = contents[r.conversation_id]
            if content is None:
                continue  # no longer openable by the owner: never sent
            for rid in r.recipient_ids:
                if rid in addresses:
                    per_recipient[rid].append(content)
        sent, failed, error = 0, 0, None
        deliveries: list[dict[str, Any]] = []
        for rid, meetings in per_recipient.items():
            delivery: dict[str, Any] = {
                "recipient_id": rid,
                "address": addresses[rid],
                "conversation_ids": [str(m.conversation_id) for m in meetings],
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            deliveries.append(delivery)
            try:
                mailer.send(compose(meetings, addresses[rid], settings, contact_of(user, settings)))
                sent += 1
                delivery["status"] = "sent"
            except MailError as exc:
                failed += 1
                error = exc.error_type
                delivery.update(status="failed", error_type=exc.error_type)
                logger.warning("MEETING EMAIL failed: %s", exc.error_type)
        logger.info(
            "MEETING EMAIL DELIVERIES %s",
            json.dumps(
                [
                    {"to": short(d["address"]), "meetings": d["conversation_ids"], "at": d["at"],
                     "status": d["status"], "error_type": d.get("error_type")}
                    for d in deliveries
                ],
                ensure_ascii=False,
            ),
        )  # fmt: skip
        send = EmailSend(
            user_id=user.id,
            meetings=len(members),
            recipients=sent,
            status="sent" if sent else "failed",
            error_type=error or (None if per_recipient else "no_recipients"),
        )
        db.add(send)
        db.flush()
        if sent:
            now = datetime.now(UTC)
            for r in members:
                r.state = MeetingEmailState.SENT
                r.sent_at = now
                r.send_id = send.id
            result.emails += sent
            result.meetings += len(members)
            _notify(
                db,
                user.id,
                SENT_KIND,
                {"meetings": len(members), "recipients": sent, "failed": failed},
                members[0].conversation_id if len(members) == 1 else None,
            )
        else:
            result.failed += 1
            _notify(
                db,
                user.id,
                PROBLEM_KIND,
                {"reason": send.error_type or "failed", "meetings": len(members)},
            )
        record(
            db,
            actor_id=None,
            action=AuditAction.EXPORT,
            resource_type="meeting_email",
            resource_id=send.id,
            outcome=AuditOutcome.SUCCESS if sent else AuditOutcome.FAILED,
            details={
                "owner_id": str(user.id),
                "conversation_ids": [str(r.conversation_id) for r in members],
                "deliveries": deliveries,
                "sent": sent,
                "failed": failed,
                "error_type": send.error_type,
            },
        )
        db.flush()
    return result


def short(address: str) -> str:
    """Enough of an address for its owner to recognise it."""
    local, _, domain = address.partition("@")
    return f"{local[:3]}…{local[-1:]}@{domain}"


def owners_waiting(db: Session) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(MeetingEmail.user_id)
            .where(MeetingEmail.state == MeetingEmailState.APPROVED)
            .distinct()
        )
    )


def run_evening(
    sessions: sessionmaker[Session],
    mailer: Mailer | None,
    settings: Settings,
    only_user: uuid.UUID | None = None,
    late: bool = False,
) -> dict[str, int]:
    """The evening e-mails of every owner (or one), each owner in its own transaction."""
    with sessions() as db:
        users = [only_user] if only_user else owners_waiting(db)
    totals = {"owners": 0, "emails": 0, "meetings": 0, "failed": 0, "held": 0}
    for user_id in users:
        with sessions.begin() as db:
            user = db.get(User, user_id)
            if user is None or not user.is_active:
                continue
            res = send_for_user(db, user, mailer, settings, late=late)
            totals["owners"] += 1
            totals["emails"] += res.emails
            totals["meetings"] += res.meetings
            totals["failed"] += res.failed
            totals["held"] += res.waiting_for is not None
    logger.info("MEETING EMAIL %s", totals)
    return totals

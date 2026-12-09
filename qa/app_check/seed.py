# ruff: noqa: E501  (sample-data tables kept one row per line)
"""Made-up sample data for the app check (14.18 / 14.21): two people and a few meetings
with transcripts in English, Hindi and Hinglish, a summary with citations, action
points with every kind of deadline, a notification. Never real meeting content.

Runs inside the app check's scratch database only (`run.py` sets POSTGRES_DB to
`smriti_qa_scratch` and the scratch role before anything reads the settings), and
refuses any other database. Prints the ids the crawl needs as JSON.
"""

import json
import sys
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    DeadlineSource,
)
from smriti_backend.auth.models import Role, User
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.db import get_sessionmaker
from smriti_backend.notifications.models import Notification
from smriti_backend.settings import get_settings
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    SummaryItemKind,
)

PASSWORD = "qa-sample-password-1"  # a throwaway scratch database only
MEETINGS = [
    (
        "Weekly ops sync",
        MeetingType.IN_ROOM,
        [
            ("Speaker 1", "Good morning everyone, let's start with the onboarding numbers."),
            ("Speaker 2", "Is hafte 120 naye partners onboard hue, target 150 tha."),
            ("Speaker 1", "ठीक है, बाकी 30 अगले हफ्ते तक पूरे करने हैं।"),
            ("Speaker 3", "I will send the partner list to the field team by Friday."),
            ("Speaker 2", "Training videos Hindi mein bhi chahiye, main draft bana deti hoon."),
            ("Speaker 1", "Decision: we move the review call to Thursday 4 pm."),
        ],
    ),
    (
        "Product roadmap review",
        MeetingType.ONLINE,
        [
            ("Me", "Let's go through the roadmap for the next quarter."),
            ("Speaker 1", "Offline mode ko pehle priority dena chahiye."),
            ("Speaker 2", "Agreed. I'll write the spec by next Wednesday."),
            ("Me", "Then the dashboard redesign moves to January."),
        ],
    ),
    ("Hiring catch-up", MeetingType.IN_ROOM, []),  # no transcript yet: an empty state
]


def make_meeting(
    db: Session, owner: User, title: str, kind: MeetingType, lines: list, day: date
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    c = Conversation(
        title=title,
        owner_id=owner.id,
        meeting_type=kind,
        recording_completed_at=datetime(day.year, day.month, day.day, 10, tzinfo=UTC),
    )
    db.add(c)
    db.flush()
    if not lines:
        return c.id, []
    t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
    db.add(t)
    db.flush()
    segs = []
    for i, (label, text) in enumerate(lines):
        s = TranscriptSegment(
            conversation_id=c.id,
            transcript_id=t.id,
            source=TrackSource.SYSTEM
            if kind == MeetingType.ONLINE and label != "Me"
            else TrackSource.MIC,
            speaker_label=label,
            start_ms=i * 12_000,
            end_ms=i * 12_000 + 10_000,
            text=text,
        )
        db.add(s)
        db.flush()
        segs.append(s.id)
    summary = Summary(
        conversation_id=c.id,
        transcript_id=t.id,
        model="sample",
        prompt_version="sample",
        raw_output_key=f"conversations/{c.id}/summaries/sample.json",
    )
    db.add(summary)
    db.flush()
    items = [
        (SummaryItemKind.POINT, "Progress was reviewed against this week's target.", None, None, [0, 1]),
        (SummaryItemKind.DECISION, "The review call moves to Thursday.", None, None, [len(segs) - 1]),
        (SummaryItemKind.COMMITMENT, "Send the partner list to the field team.", None, "Friday", [min(3, len(segs) - 1)]),
        (SummaryItemKind.ACTION_ITEM, "Draft the Hindi training videos.", None, None, [min(4, len(segs) - 1)]),
    ]  # fmt: skip
    for pos, (k, text, who, due, cites) in enumerate(items):
        item = SummaryItem(
            summary_id=summary.id, conversation_id=c.id, kind=k, position=pos, text=text,
            owner=who, due=due, verdict="supported",
        )  # fmt: skip
        db.add(item)
        db.flush()
        db.add_all(
            SummaryCitation(item_id=item.id, segment_id=segs[i], position=n)
            for n, i in enumerate(cites)
        )
    db.add(
        SpeakerName(conversation_id=c.id, speaker_label="Speaker 1", display_name="Asha (sample)")
    )
    return c.id, segs


def main() -> int:
    settings = get_settings()
    # Only the app check's own scratch database, reached as the scratch role.
    if (
        settings.postgres_db != "smriti_qa_scratch"
        or settings.postgres_user != settings.scratch_postgres_user
    ):
        raise SystemExit("seed.py writes only to smriti_qa_scratch as the scratch role")
    sessions = get_sessionmaker()
    today = date.today()
    with sessions.begin() as db:
        member = create_local_user(
            db, username="qa-member", password=PASSWORD, display_name="Meera Sample"
        )
        admin = create_local_user(
            db, username="qa-admin", password=PASSWORD, display_name="Arun Sample", role=Role.ADMIN
        )
        member.email, admin.email = "meera@example.com", "arun@example.com"
        ids: dict[str, object] = {"password": PASSWORD}
        meetings = []
        for n, (title, kind, lines) in enumerate(MEETINGS):
            cid, segs = make_meeting(db, member, title, kind, lines, today - timedelta(days=n))
            meetings.append(str(cid))
            if n == 0:
                first, first_segs = cid, segs
        ids["meetings"] = meetings
        deadlines = [
            (DeadlineSource.STATED, Acceptance.BINDING, today - timedelta(days=2), "by Friday"),
            (DeadlineSource.SMRITI_SET, Acceptance.PENDING, today + timedelta(days=7), None),
            (DeadlineSource.MANUAL, Acceptance.ACCEPTED, today + timedelta(days=3), None),
        ]
        points = []
        for n, (source, acceptance, due, said) in enumerate(deadlines):
            seg = str(first_segs[3 + (n % 2)])
            p = ActionPoint(
                title=["Send the partner list", "Draft Hindi training videos", "Book the review room"][n],
                origin_conversation_id=first, evidence_segment_ids=[seg],
            )  # fmt: skip
            db.add(p)
            db.flush()
            db.add(ActionPointAssignee(
                action_point_id=p.id, user_id=member.id, display_name="Meera Sample",
                confirmed=True, evidence_segment_ids=[seg],
            ))  # fmt: skip
            db.add(ActionPointDeadline(
                action_point_id=p.id, due_date=due, stated_as=said,
                quote="by Friday" if said else None, source=source,
                reason=None if source != DeadlineSource.SMRITI_SET else "No deadline was said; 7 days after the meeting.",
                evidence_segment_ids=[seg] if said else [], acceptance=acceptance, active=True,
                set_by=member.id if source == DeadlineSource.MANUAL else None,
            ))  # fmt: skip
            points.append(str(p.id))
        ids["action_points"] = points
        db.add(
            Notification(
                user_id=member.id, kind="sample", payload={"message": "A sample notification."}
            )
        )
        ids["member_id"], ids["admin_id"] = str(member.id), str(admin.id)
    with sessions() as db:
        assert db.scalar(select(User.id).where(User.username == "qa-admin")) is not None
    print(json.dumps(ids))
    return 0


if __name__ == "__main__":
    sys.exit(main())

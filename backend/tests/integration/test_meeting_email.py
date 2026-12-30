"""Plan 18.6: the daily meeting e-mail. Nothing is sent without the owner's yes for
that meeting; several meetings wait until the owner says how to group them; each
recipient gets only the meetings chosen for them; text is cited and PII-scrubbed.
Synthetic data only."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Transcript, TranscriptSegment
from smriti_backend.jobs import Job, get_job_queue
from smriti_backend.meeting_email import router as email_router
from smriti_backend.meeting_email import service
from smriti_backend.meeting_email.models import EmailSend, MeetingEmail, MeetingEmailState
from smriti_backend.meeting_email.testing import FakeMailer
from smriti_backend.notifications.models import Notification
from smriti_backend.ops.mail_test import send_test_email
from smriti_backend.settings import Settings, get_settings
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem, SummaryItemKind

from .conftest import Actor, MakeActor
from .test_search import meeting

pytestmark = pytest.mark.integration


def _settings(**extra: object) -> Settings:
    base = get_settings().model_dump()
    base.update(
        meeting_email_enabled=True,
        meeting_email_domains=frozenset({"example.org"}),
        public_base_url="https://smriti.example.org",
        smtp_host="smtp.example.org",
        smtp_username="sender@example.org",
        meeting_email_contact="help@example.org",
    )
    base.update(extra)
    return Settings(**base)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    s = _settings()
    monkeypatch.setattr(email_router, "get_settings", lambda: s)
    return s


def summarized(sessions: sessionmaker[Session], owner: Actor, title: str) -> uuid.UUID:
    """A meeting with one shown point, one unsupported point and one action point."""
    cid = meeting(
        sessions,
        owner,
        title,
        20,
        [("Speaker 1", "We agreed to launch on Monday"), ("Speaker 2", "Ravi will send the deck")],
    )
    with sessions.begin() as db:
        segs = list(
            db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.conversation_id == cid)
                .order_by(TranscriptSegment.start_ms)
            )
        )
        transcript = db.get(Transcript, segs[0].transcript_id)
        s = Summary(
            conversation_id=cid,
            transcript_id=transcript.id,
            model="test",
            prompt_version="test",
            raw_output_key="x",
            evaluated_at=datetime.now(UTC),
        )
        db.add(s)
        db.flush()
        for n, (kind, text, verdict) in enumerate(
            [
                (
                    SummaryItemKind.DECISION,
                    f"{title}: launch on Monday, call 9876543210",
                    "supported",
                ),
                (SummaryItemKind.POINT, f"{title}: an invented claim", "unsupported"),
            ]
        ):
            item = SummaryItem(
                summary_id=s.id,
                conversation_id=cid,
                kind=kind,
                position=n,
                text=text,
                verdict=verdict,
            )
            db.add(item)
            db.flush()
            db.add(SummaryCitation(item_id=item.id, segment_id=segs[0].id, position=0))
        point = ActionPoint(
            title=f"{title}: send the deck",
            origin_conversation_id=cid,
            evidence_segment_ids=[str(segs[1].id)],
        )
        db.add(point)
        db.flush()
        db.add(
            ActionPointAssignee(
                action_point_id=point.id,
                display_name="Ravi",
                confirmed=True,
                evidence_segment_ids=[str(segs[1].id)],
            )
        )
    return cid


def add_recipient(client: TestClient, who: Actor, address: str) -> str:
    r = client.post("/me/email-recipients", json={"address": address}, headers=who.headers)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def send(
    sessions: sessionmaker[Session], who: Actor, mailer: FakeMailer | None, s: Settings
) -> service.SendResult:
    with sessions.begin() as db:
        return service.send_for_user(db, db.get(User, who.id), mailer, s)


def test_recipient_list_rules(
    client: TestClient, make_actor: MakeActor, settings: Settings
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    rid = add_recipient(client, alice, "team@example.org")
    other = client.post(
        "/me/email-recipients", json={"address": "x@elsewhere.com"}, headers=alice.headers
    )
    assert other.status_code == 422 and "example.org" in other.json()["detail"]
    dup = client.post(
        "/me/email-recipients", json={"address": "TEAM@example.org"}, headers=alice.headers
    )
    assert dup.status_code == 409
    assert (
        client.patch(
            f"/me/email-recipients/{rid}", json={"active": False}, headers=bob.headers
        ).status_code
        == 404
    )
    assert client.get("/me/email-recipients", headers=bob.headers).json() == []
    off = client.patch(f"/me/email-recipients/{rid}", json={"active": False}, headers=alice.headers)
    assert off.json()["active"] is False
    assert client.delete(f"/me/email-recipients/{rid}", headers=alice.headers).status_code == 204
    assert client.get("/me/email-recipients", headers=alice.headers).json() == []


def test_owner_is_asked_once_and_only_when_enabled(
    sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    alice = make_actor("alice")
    cid = summarized(sessions, alice, "Sync")
    with sessions.begin() as db:
        assert not service.ask_owner(db, cid, _settings(meeting_email_enabled=False))
    with sessions.begin() as db:
        assert service.ask_owner(db, cid, _settings())
        assert not service.ask_owner(db, cid, _settings())
    with sessions() as db:
        row = db.scalars(select(MeetingEmail)).one()
        assert row.state == MeetingEmailState.ASKED and row.user_id == alice.id
        asks = db.scalars(select(Notification).where(Notification.kind == service.ASK_KIND)).all()
        assert [(n.user_id, n.conversation_id) for n in asks] == [(alice.id, cid)]


def test_only_the_owner_decides_and_one_meeting_is_sent_cited_and_scrubbed(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
) -> None:
    alice, bob = make_actor("alice"), make_actor("bob")
    cid = summarized(sessions, alice, "Sync")
    with sessions.begin() as db:
        db.add(ConversationAccess(conversation_id=cid, user_id=bob.id, level=AccessLevel.EDITOR))
    add_recipient(client, alice, "team@example.org")
    add_recipient(client, alice, "lead@example.org")

    denied = client.put(f"/conversations/{cid}/email", json={"send": True}, headers=bob.headers)
    assert denied.status_code == 403
    assert (
        client.get(f"/conversations/{cid}/email", headers=bob.headers).json()["can_decide"] is False
    )

    # Nothing approved yet: nothing is sent.
    mailer = FakeMailer()
    assert send(sessions, alice, mailer, settings).emails == 0 and mailer.sent == []

    ok = client.put(f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers)
    assert ok.status_code == 200 and ok.json()["state"] == "approved"
    assert len(ok.json()["recipient_ids"]) == 2
    overview = client.get("/me/meeting-emails", headers=alice.headers).json()
    assert [m["conversation_id"] for m in overview["tonight"]] == [str(cid)]
    assert overview["needs_grouping"] is False

    result = send(sessions, alice, mailer, settings)
    assert result.emails == 2 and result.meetings == 1
    assert sorted(m.to for m in mailer.sent) == ["lead@example.org", "team@example.org"]
    mail = mailer.sent[0]
    assert "launch on Monday" in mail.text and "send the deck" in mail.text
    assert "invented claim" not in mail.text  # unsupported items are never shown
    assert "9876543210" not in mail.text and "9876543210" not in mail.html  # PII scrubbed
    assert f"https://smriti.example.org/conversations/{cid}?seg=" in mail.text
    assert "Ravi" in mail.text
    for body in (mail.text, mail.html.replace("&#x27;", "'")):  # the footer names a contact
        assert "Eko's meeting recorder app. Questions? Contact help@example.org." in body

    with sessions() as db:
        row = db.scalars(select(MeetingEmail)).one()
        assert row.state == MeetingEmailState.SENT and row.send_id is not None
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "meeting_email", AuditLog.action == AuditAction.EXPORT
            )
        ).one()
        # Every send is logged: whose, which meeting, when, to whom; never the content.
        assert audit.details["owner_id"] == str(alice.id)
        assert audit.details["conversation_ids"] == [str(cid)]
        assert {
            (d["address"], d["status"], tuple(d["conversation_ids"]))
            for d in audit.details["deliveries"]
        } == {
            ("lead@example.org", "sent", (str(cid),)),
            ("team@example.org", "sent", (str(cid),)),
        }
        assert all(datetime.fromisoformat(d["at"]) for d in audit.details["deliveries"])
        for text in ("Sync", "launch", "deck", "Ravi"):
            assert text not in str(audit.details)
    # Sent once: never again, and it cannot be re-approved.
    assert send(sessions, alice, FakeMailer(), settings).emails == 0
    again = client.put(f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers)
    assert again.status_code == 409


def test_several_meetings_wait_for_grouping_and_each_recipient_gets_only_theirs(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
) -> None:
    alice = make_actor("alice")
    a, b, c = (summarized(sessions, alice, t) for t in ("Alpha", "Beta", "Gamma"))
    team = add_recipient(client, alice, "team@example.org")
    lead = add_recipient(client, alice, "lead@example.org")
    h = alice.headers
    client.put(f"/conversations/{a}/email", json={"send": True, "recipient_ids": [team]}, headers=h)
    client.put(f"/conversations/{b}/email", json={"send": True}, headers=h)

    assert client.get("/me/meeting-emails", headers=h).json()["needs_grouping"] is True
    mailer = FakeMailer()
    held = send(sessions, alice, mailer, settings)
    assert held.waiting_for == "grouping" and mailer.sent == []

    bad = client.put("/me/meeting-emails/grouping", json={"groups": [[str(a)]]}, headers=h)
    assert bad.status_code == 422
    one = client.put("/me/meeting-emails/grouping", json={"groups": [[str(a), str(b)]]}, headers=h)
    assert one.status_code == 200 and one.json()["needs_grouping"] is False

    # Approving another meeting asks again ("always ask").
    client.put(f"/conversations/{c}/email", json={"send": True, "recipient_ids": [lead]}, headers=h)
    assert client.get("/me/meeting-emails", headers=h).json()["needs_grouping"] is True
    client.put(
        "/me/meeting-emails/grouping",
        json={"groups": [[str(a), str(b)], [str(c)]]},
        headers=h,
    )
    result = send(sessions, alice, mailer, settings)
    assert result.meetings == 3
    by_to: dict[str, list[str]] = {}
    for m in mailer.sent:
        by_to.setdefault(m.to, []).append(m.text)
    # team: one e-mail with Alpha and Beta; lead: Beta in the first e-mail, Gamma alone.
    assert len(by_to["team@example.org"]) == 1
    assert "Alpha" in by_to["team@example.org"][0] and "Beta" in by_to["team@example.org"][0]
    assert len(by_to["lead@example.org"]) == 2
    assert not any("Alpha" in t for t in by_to["lead@example.org"])
    assert any("Gamma" in t and "Beta" not in t for t in by_to["lead@example.org"])


def test_declined_meetings_and_mail_failures_send_nothing(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
) -> None:
    alice = make_actor("alice")
    a = summarized(sessions, alice, "Alpha")
    add_recipient(client, alice, "team@example.org")
    client.put(f"/conversations/{a}/email", json={"send": False}, headers=alice.headers)
    assert send(sessions, alice, FakeMailer(), settings).emails == 0

    client.put(f"/conversations/{a}/email", json={"send": True}, headers=alice.headers)
    failed = send(sessions, alice, FakeMailer(fail_with="smtp_auth_failed"), settings)
    assert failed.failed == 1 and failed.emails == 0
    with sessions() as db:
        assert db.scalars(select(MeetingEmail)).one().state == MeetingEmailState.APPROVED
        assert db.scalars(select(EmailSend)).one().error_type == "smtp_auth_failed"
        problem = db.scalars(
            select(Notification).where(Notification.kind == service.PROBLEM_KIND)
        ).one()
        assert problem.payload["reason"] == "smtp_auth_failed"
    # No mail server set: it waits.
    assert send(sessions, alice, None, settings).waiting_for == "mail_server"


def test_evening_job_is_queued_once_after_the_sending_time(
    sessions: sessionmaker[Session],
) -> None:
    from smriti_backend.jobs import get_job_queue
    from smriti_backend.jobs.models import Job

    s = _settings(meeting_email_time="21:00", local_timezone="Asia/Kolkata")
    before = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)  # 20:30 IST
    after = datetime(2026, 12, 21, 15, 35, tzinfo=UTC)  # 21:05 IST
    with sessions.begin() as db:
        assert not service.ensure_evening_job(db, get_job_queue(), s, before)
    # No mail server at 21:00: that run does not count once there is one.
    off = _settings(local_timezone="Asia/Kolkata", smtp_host=None)
    with sessions.begin() as db:
        assert service.ensure_evening_job(db, get_job_queue(), off, after)
    with sessions.begin() as db:
        assert not service.ensure_evening_job(db, get_job_queue(), off, after)
    with sessions.begin() as db:
        assert service.ensure_evening_job(db, get_job_queue(), s, after)
    with sessions.begin() as db:
        assert not service.ensure_evening_job(db, get_job_queue(), s, after)
    with sessions() as db:
        jobs = db.scalars(select(Job).where(Job.stage == service.STAGE)).all()
        assert [j.payload for j in jobs] == [
            {"day": "2026-12-21", "mail": False},
            {"day": "2026-12-21", "mail": True},
        ]
    assert service.next_send_at(s, before) == datetime(2026, 12, 21, 15, 30, tzinfo=UTC)


def test_failed_sends_are_logged_with_their_recipients(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
) -> None:
    alice = make_actor("alice")
    cid = summarized(sessions, alice, "Alpha")
    add_recipient(client, alice, "team@example.org")
    client.put(f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers)
    send(sessions, alice, FakeMailer(fail_with="recipient_refused"), settings)
    with sessions() as db:
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.resource_type == "meeting_email", AuditLog.action == AuditAction.EXPORT
            )
        ).one()
        (delivery,) = audit.details["deliveries"]
        assert delivery["address"] == "team@example.org"
        assert (delivery["status"], delivery["error_type"]) == ("failed", "recipient_refused")


def test_the_test_email_goes_once_to_one_allowed_address(
    sessions: sessionmaker[Session],
) -> None:
    s = _settings(ops_test_email="asha@example.org")
    broken = FakeMailer(fail_with="smtp_auth_failed")
    assert send_test_email(sessions, broken, s) == {
        "status": "failed",
        "reason": "smtp_auth_failed",
    }
    mailer = FakeMailer()
    assert send_test_email(sessions, mailer, s) == {"status": "sent"}  # retried after a failure
    assert send_test_email(sessions, mailer, s) == {"status": "already_sent"}
    assert [m.to for m in mailer.sent] == ["asha@example.org"]
    assert "meeting recorder app" in mailer.sent[0].text
    # A new sending account is tested afresh.
    moved = _settings(ops_test_email="asha@example.org", smtp_username="new@example.org")
    assert send_test_email(sessions, mailer, moved) == {"status": "sent"}
    assert send_test_email(sessions, mailer, moved) == {"status": "already_sent"}
    del mailer.sent[1:]
    assert send_test_email(sessions, None, s)["reason"] == "mail_server_not_set"
    for bad in ("asha@example.org, ravi@example.org", "asha@b@example.org", "example.org"):
        assert send_test_email(sessions, mailer, _settings(ops_test_email=bad)) == {
            "status": "refused",
            "reason": "not_one_address",
        }
    assert len(mailer.sent) == 1
    # It holds no meeting content, so it may go outside the meeting e-mail domains.
    outside = _settings(ops_test_email="asha@elsewhere.org")
    assert send_test_email(sessions, mailer, outside) == {"status": "sent"}


def test_an_approval_after_the_sending_time_is_sent_right_away(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from smriti_backend.jobs.models import Job

    def late_jobs() -> list[dict]:
        with sessions() as db:
            jobs = db.scalars(select(Job).where(Job.stage == service.STAGE)).all()
            return [j.payload for j in jobs]

    alice = make_actor("alice")
    a, b, c = (summarized(sessions, alice, t) for t in ("Alpha", "Beta", "Gamma"))
    s = _settings(meeting_email_time="00:00")  # always past it
    monkeypatch.setattr(email_router, "get_settings", lambda: s)
    monkeypatch.setattr(service, "past_send_time", lambda *_: False)
    monkeypatch.setattr(service, "is_late", lambda *_: False)
    add_recipient(client, alice, "team@example.org")
    h = alice.headers

    # Before the sending time: it waits for the evening.
    r = client.put(f"/conversations/{a}/email", json={"send": True}, headers=h).json()
    assert r["sending_now"] is False and late_jobs() == []

    # After it: a no sends nothing; one approved meeting goes at once.
    monkeypatch.setattr(service, "past_send_time", lambda *_: True)
    monkeypatch.setattr(service, "is_late", lambda *_: True)
    r = client.put(f"/conversations/{a}/email", json={"send": False}, headers=h).json()
    assert r["sending_now"] is False and late_jobs() == []
    r = client.put(f"/conversations/{b}/email", json={"send": True}, headers=h).json()
    assert r["sending_now"] is True
    assert late_jobs() == [{"user_id": str(alice.id), "late": True}]

    # A second one while the first still waits: ask for the grouping, which then sends.
    r = client.put(f"/conversations/{c}/email", json={"send": True}, headers=h).json()
    assert r["sending_now"] is False and len(late_jobs()) == 1
    client.put("/me/meeting-emails/grouping", json={"groups": [[str(b), str(c)]]}, headers=h)
    assert len(late_jobs()) == 2

    # Two jobs may run for the same evening: each meeting still goes out once.
    mailer = FakeMailer()
    assert send(sessions, alice, mailer, s).meetings == 2
    assert send(sessions, alice, mailer, s).meetings == 0
    assert len(mailer.sent) == 1 and "Alpha" not in mailer.sent[0].text


def test_a_late_approval_waits_for_the_newest_checked_summary(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
) -> None:
    """Owner rule of 30-Dec: out as soon as the newest version has a checked summary, also
    after midnight; never with an earlier or unchecked one."""
    from smriti_backend.jobs.states import JobStatus

    alice = make_actor("alice")
    cid = summarized(sessions, alice, "Late")
    s = settings
    zone = service._zone(s)
    evening = datetime(2026, 12, 30, 22, 0, tzinfo=zone)
    queue = get_job_queue()
    add_recipient(client, alice, "team@example.org")
    assert (
        client.put(
            f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers
        ).status_code
        == 200
    )

    def ready_jobs(now: datetime) -> int:
        with sessions.begin() as db:
            return service.ensure_ready_sends(db, queue, s, now)

    with sessions.begin() as db:
        db.scalars(select(MeetingEmail)).one().decided_at = evening
        # The meeting is processed again: its checked summary is an earlier version's.
        job_id = queue.enqueue("diarize", {"conversation_id": str(cid)}, session=db)
    mailer = FakeMailer()
    assert ready_jobs(evening) == 0
    service.run_evening(sessions, mailer, s, late=True)
    service.run_evening(sessions, mailer, s)  # the 9 pm run waits too
    assert mailer.sent == []
    with sessions.begin() as db:
        db.get(Job, job_id).status = JobStatus.CANCELLED
        summary = db.scalars(select(Summary)).one()
        checked, summary.evaluated_at = summary.evaluated_at, None
    assert ready_jobs(evening) == 0  # not checked
    service.run_evening(sessions, mailer, s, late=True)
    assert mailer.sent == []

    with sessions.begin() as db:
        db.scalars(select(Summary)).one().evaluated_at = checked
        row = db.scalars(select(MeetingEmail)).one()
        row.decided_at = datetime(2026, 12, 30, 10, 0, tzinfo=zone)
    assert ready_jobs(datetime(2026, 12, 30, 12, 0, tzinfo=zone)) == 0  # waits for 9 pm
    after_midnight = datetime(2026, 12, 31, 0, 40, tzinfo=zone)
    assert ready_jobs(after_midnight) == 1
    assert ready_jobs(after_midnight + timedelta(minutes=1)) == 0  # one try per summary
    service.run_evening(sessions, mailer, s, late=True)
    assert len(mailer.sent) == 1 and "earlier version" not in mailer.sent[0].text
    assert service.short("someone@example.org") == "som…e@example.org"
    assert service.is_late(s, after_midnight) and not service.is_late(
        s, datetime(2026, 12, 31, 9, 0, tzinfo=zone)
    )


def test_one_meeting_is_sent_now_with_no_unconfirmed_speaker(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's one-off (30-Dec): this meeting only, others keep the 9 pm rule."""
    from smriti_backend.ops import one_meeting
    from smriti_backend.speaker_id.models import SpeakerSuggestion

    alice, meera = make_actor("alice"), make_actor("Meera")
    now, other = summarized(sessions, alice, "Now"), summarized(sessions, alice, "Later")
    with sessions.begin() as db:
        seg = db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.conversation_id == now)
        ).first()
        point = db.scalars(
            select(ActionPoint).where(ActionPoint.origin_conversation_id == now)
        ).one()
        db.add(
            ActionPointAssignee(
                action_point_id=point.id,
                display_name="unconfirmed (Speaker 1)",
                speaker_label="Speaker 1",
                evidence_segment_ids=[],
            )
        )
        summary = db.scalars(select(Summary).where(Summary.conversation_id == now)).one()
        for n, text in enumerate(["Speaker 3 explained the plan", "Meera will call them"]):
            item = SummaryItem(
                summary_id=summary.id,
                conversation_id=now,
                kind=SummaryItemKind.POINT,
                position=5 + n,
                text=text,
                verdict="supported",
            )
            db.add(item)
            db.flush()
            db.add(SummaryCitation(item_id=item.id, segment_id=seg.id, position=0))
        db.add(
            SpeakerSuggestion(
                conversation_id=now,
                transcript_id=seg.transcript_id,
                speaker_label="Speaker 1",
                user_id=meera.id,
                score=0.7,
                threshold=0.5,
                seconds=30.0,
                model="test",
            )
        )
        address = db.get(User, alice.id).email = "alice@example.org"
    add_recipient(client, alice, "team@example.org")
    mailer = FakeMailer()
    assert one_meeting.send_one(sessions, mailer, settings, now)["status"] == "not_sent"
    for cid in (now, other):
        r = client.put(f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers)
        assert r.status_code == 200

    # Only from the owner's own address.
    monkeypatch.setattr(settings, "smtp_from", "someone@example.org")
    out = one_meeting.send_one(sessions, mailer, settings, now)
    assert out["reason"] == "sender_is_not_the_owner" and mailer.sent == []
    monkeypatch.setattr(settings, "smtp_from", address)

    # A new version whose summary is still being written: it waits.
    with sessions.begin() as db:
        job = get_job_queue().enqueue("summarize", {"conversation_id": str(now)}, session=db)
    out = one_meeting.send_one(sessions, mailer, settings, now)
    assert out["reason"] == one_meeting.SUMMARY_NOT_READY and mailer.sent == []

    # It keeps waiting until just before the evening sending time, then goes out anyway.
    sent_with: list[bool] = []

    def fake_send(*_: object, wait: bool) -> dict[str, str]:
        sent_with.append(wait)
        return {"status": "not_sent", "reason": one_meeting.SUMMARY_NOT_READY} if wait else {}

    evening = datetime.now(UTC) + timedelta(hours=5)
    with monkeypatch.context() as m:
        m.setattr(settings, "ops_send_meeting_email", str(now))
        m.setattr(one_meeting, "send_one", fake_send)
        m.setattr(one_meeting, "past_send_time", lambda _s: False)
        m.setattr(one_meeting, "next_send_at", lambda _s: evening)
        clock = SimpleNamespace(now=lambda _tz: moments.pop(0))
        moments = [evening - timedelta(hours=1), evening]
        m.setattr(one_meeting, "datetime", clock)
        m.setattr(one_meeting.time, "sleep", lambda _seconds: None)
        one_meeting.run_send(sessions, mailer, settings)
    assert sent_with == [True, False]
    with sessions.begin() as db:
        db.delete(db.get(Job, job))

    out = one_meeting.send_one(sessions, mailer, settings, now)
    assert out["status"] == "sent" and out["summary"] == "newest_version"
    assert out["left_out_unconfirmed_name"] == 1
    assert out["owners_to_be_confirmed"] == 1
    assert [(d["to"], d["status"]) for d in out["deliveries"]] == [("tea…m@example.org", "sent")]
    assert "Now" not in str(out)
    (mail,) = mailer.sent
    for body in (mail.text, mail.html):
        assert "Speaker" not in body and "Meera" not in body and "Later" not in body
        assert "A participant explained the plan" in body
        assert "Owner: Ravi, to be confirmed" in body

    # Never twice; the other meeting still waits for the evening.
    assert one_meeting.send_one(sessions, mailer, settings, now)["reason"] == "sent"
    assert len(mailer.sent) == 1
    with sessions() as db:
        states = {m.conversation_id: m.state for m in db.scalars(select(MeetingEmail))}
    assert states[other] == MeetingEmailState.APPROVED


def test_an_unchecked_summary_is_never_e_mailed(
    client: TestClient,
    sessions: sessionmaker[Session],
    make_actor: MakeActor,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Newest version not checked: the last checked summary with a note, else held."""
    from smriti_backend.ops import one_meeting

    alice = make_actor("alice")
    older, never, tonight = (summarized(sessions, alice, t) for t in ("Older", "Never", "Tonight"))
    with sessions.begin() as db:
        db.get(User, alice.id).email = "alice@example.org"
        for cid in (older, tonight):  # summarized again; the new one is not checked yet
            old = db.scalars(select(Summary).where(Summary.conversation_id == cid)).one()
            old.replaced_at = datetime.now(UTC)
            db.flush()
            new = Summary(
                conversation_id=cid,
                transcript_id=old.transcript_id,
                model="test",
                prompt_version="test",
                raw_output_key="y",
            )
            db.add(new)
            db.flush()
            item = SummaryItem(
                summary_id=new.id,
                conversation_id=cid,
                kind=SummaryItemKind.POINT,
                position=0,
                text="Nobody checked this",
            )
            db.add(item)
            db.flush()
            seg = db.scalars(
                select(TranscriptSegment.id).where(TranscriptSegment.conversation_id == cid)
            ).first()
            db.add(SummaryCitation(item_id=item.id, segment_id=seg, position=0))
        db.scalars(
            select(Summary).where(Summary.conversation_id == never)
        ).one().evaluated_at = None
    monkeypatch.setattr(settings, "smtp_from", "alice@example.org")
    add_recipient(client, alice, "team@example.org")
    for cid in (older, never, tonight):
        r = client.put(f"/conversations/{cid}/email", json={"send": True}, headers=alice.headers)
        assert r.status_code == 200
    mailer = FakeMailer()

    # At the evening limit (wait=False): never checked means not sent.
    out = one_meeting.send_one(sessions, mailer, settings, never, wait=False)
    assert out == {"status": "not_sent", "reason": "summary_not_checked_yet"}
    assert mailer.sent == []
    out = one_meeting.send_one(sessions, mailer, settings, older, wait=False)
    assert out["status"] == "sent" and out["summary"] == "earlier_checked_version"

    # The ordinary evening run keeps the same rule, and tells the owner what it held.
    with sessions.begin() as db:
        for n, row in enumerate(service.waiting(db, alice.id), start=1):
            row.group_no = n
    service.run_evening(sessions, mailer, settings)
    assert len(mailer.sent) == 2
    for mail, title in zip(mailer.sent, ("Older", "Tonight"), strict=True):
        for body in (mail.text, mail.html):
            assert f"{title}: launch on Monday" in body and "Nobody checked this" not in body
            assert "this summary is from an earlier version of the meeting" in body
            assert "Never" not in body
    with sessions() as db:
        states = {m.conversation_id: m.state for m in db.scalars(select(MeetingEmail))}
        told = db.scalars(
            select(Notification).where(
                Notification.kind == "meeting_email_problem",
                Notification.conversation_id == never,
            )
        ).all()
    assert states == {
        older: MeetingEmailState.SENT,
        tonight: MeetingEmailState.SENT,
        never: MeetingEmailState.APPROVED,
    }
    assert [n.payload["reason"] for n in told] == ["summary_not_checked_yet"]


def test_the_true_speaker_count_is_saved_once(
    sessions: sessionmaker[Session], make_actor: MakeActor
) -> None:
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.ops.one_meeting import set_speaker_count

    cid = summarized(sessions, make_actor("alice"), "Sync")
    with sessions.begin() as db:
        c = db.get(Conversation, cid)
        assert set_speaker_count(db, c.organization_id, f"{cid}=11")["saved"] == 11
        db.flush()
        c.expected_speakers = 9  # a person corrects it later
        assert set_speaker_count(db, c.organization_id, f"{cid}=11")["saved"] == 9


def test_blocks_to_label_cover_the_most_people_first() -> None:
    from smriti_backend.ops.speaker_count import pick_blocks

    s = 1000
    said = {
        0: {"P1": 100 * s, "P2": 5 * s},  # P2 says too little here
        1: {"P1": 40 * s, "P2": 40 * s, "P3": 30 * s},
        2: {"P4": 25 * s, "P1": 200 * s},
        3: {"P2": 60 * s},
    }
    assert pick_blocks(said) == [
        {"from_min": 5, "new": 3, "people": 3},
        {"from_min": 10, "new": 1, "people": 2},
    ]

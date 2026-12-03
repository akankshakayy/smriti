"""Plan 6.2.2: the screen stage stores PII spans; the redacted view is served by
default (transcript, search, prompts, Q&A citations); raw text only to the owner
and editors, on request; raw transcripts stay untouched. Synthetic data only."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.audit.models import AuditLog, AuditOutcome
from smriti_backend.auth.models import Role, User
from smriti_backend.context.transcript import load_transcript
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.jobs import Job, PostgresJobQueue
from smriti_backend.pii.detect import verhoeff_check_digit
from smriti_backend.pii.models import PiiScreening, PiiSpan

from .conftest import Actor, MakeActor, index
from .test_search import meeting

pytestmark = pytest.mark.integration

AADHAAR = "23456789012" + verhoeff_check_digit("23456789012")
LINES = [
    ("Speaker 1", "मेरा नंबर डबल नाइन आठ सात छह पाँच चार तीन दो एक है"),
    ("Speaker 2", f"aadhaar {AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]} se KYC hoga"),
    ("Speaker 1", "The DMT launch moves to March"),
]


@pytest.fixture
def world(client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]) -> dict:
    alice, editor, viewer = make_actor("alice"), make_actor("edith"), make_actor("victor")
    root = make_actor("root", Role.ADMIN)
    cid = meeting(sessions, alice, "KYC call", 20, LINES)
    with sessions.begin() as db:
        for user, level in ((editor, AccessLevel.EDITOR), (viewer, AccessLevel.VIEWER)):
            db.add(ConversationAccess(conversation_id=cid, user_id=user.id, level=level))
    return {"alice": alice, "editor": editor, "viewer": viewer, "root": root, "cid": cid}


def screen(sessions: sessionmaker[Session], cid: uuid.UUID) -> PostgresJobQueue:
    from smriti_worker.screen import screen_conversation

    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    screen_conversation(cid, sessions, queue)
    return queue


def segments(client: TestClient, actor: Actor, cid: uuid.UUID, view: str | None = None) -> object:
    params = {"view": view} if view else {}
    return client.get(f"/conversations/{cid}/segments", params=params, headers=actor.headers)


def test_the_screen_stage_stores_spans_and_queues_summarize_and_index(
    world: dict, sessions: sessionmaker[Session]
) -> None:
    screen(sessions, world["cid"])
    with sessions() as db:
        spans = db.scalars(select(PiiSpan).order_by(PiiSpan.kind)).all()
        assert sorted(s.kind for s in spans) == ["aadhaar", "phone"]
        screening = db.scalars(select(PiiScreening)).one()
        assert screening.span_count == 2 and screening.conversation_id == world["cid"]
        stages = sorted(j.stage for j in db.scalars(select(Job)))
        assert stages == ["extract_actions", "index", "romanize", "summarize"]
        # The raw transcript is untouched.
        raw = db.scalars(select(TranscriptSegment.text).order_by(TranscriptSegment.start_ms)).all()
        assert raw == [t for _, t in LINES]
        audit = db.scalars(select(AuditLog).where(AuditLog.resource_type == "pii_screening")).one()
        assert audit.details["span_count"] == 2
    screen(sessions, world["cid"])  # idempotent
    with sessions() as db:
        assert len(db.scalars(select(PiiSpan)).all()) == 2


def test_everyone_gets_the_redacted_view_by_default(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    screen(sessions, world["cid"])
    for who in ("alice", "editor", "viewer"):
        body = segments(client, world[who], world["cid"]).json()  # type: ignore[attr-defined]
        texts = [s["text"] for s in body]
        assert texts == ["मेरा नंबर [PHONE] है", "aadhaar [AADHAAR] se KYC hoga", LINES[2][1]], who
        assert [s["redacted"] for s in body] == [["phone"], ["aadhaar"], []]
        assert AADHAAR[:4] not in str(body)


def test_raw_text_only_for_the_owner_and_editors(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    screen(sessions, world["cid"])
    for who in ("alice", "editor"):
        raw = segments(client, world[who], world["cid"], "raw")
        assert raw.status_code == 200  # type: ignore[attr-defined]
        assert [s["text"] for s in raw.json()] == [t for _, t in LINES]  # type: ignore[attr-defined]
    assert segments(client, world["viewer"], world["cid"], "raw").status_code == 403  # type: ignore[attr-defined]
    # An admin under break-glass reads the redacted view only.
    client.post(
        "/admin/break-glass",
        json={"conversation_id": str(world["cid"]), "reason": "checking a reported KYC issue"},
        headers=world["root"].headers,
    )
    assert segments(client, world["root"], world["cid"]).status_code == 200  # type: ignore[attr-defined]
    assert segments(client, world["root"], world["cid"], "raw").status_code == 403  # type: ignore[attr-defined]
    with sessions() as db:
        entries = db.scalars(
            select(AuditLog).where(AuditLog.resource_type == "transcript").order_by(AuditLog.id)
        ).all()
    denied = [e for e in entries if e.outcome == AuditOutcome.DENIED]
    assert {e.actor_user_id for e in denied} == {world["viewer"].id, world["root"].id}
    assert all(e.details["view"] == "raw" for e in denied)
    assert (
        sum(1 for e in entries if e.details.get("view") == "raw" and e.outcome.value == "success")
        == 2
    )


def test_an_unscreened_version_is_still_redacted(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    body = segments(client, world["alice"], world["cid"]).json()  # type: ignore[attr-defined]
    assert body[0]["text"] == "मेरा नंबर [PHONE] है"
    with sessions() as db:
        assert db.scalars(select(PiiScreening)).all() == []


def test_search_prompts_and_citations_never_carry_pii(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    screen(sessions, world["cid"])
    index(sessions, world["cid"])
    found = client.get("/search", params={"q": "aadhaar KYC"}, headers=world["alice"].headers)
    hits = found.json()["results"]
    assert hits and all(AADHAAR[:4] not in h["text"] for h in hits)
    assert "[AADHAAR]" in " ".join(h["text"] for h in hits)
    by_number = client.get("/search", params={"q": AADHAAR[:4]}, headers=world["alice"].headers)
    assert by_number.json()["results"] == []
    # What the LLM sees (summaries, Q&A, hierarchy) is the redacted view.
    with sessions() as db:
        alice = db.get(User, world["alice"].id)
        meeting_lines = load_transcript(db, alice, world["cid"])
    assert meeting_lines is not None
    assert [line.text for line in meeting_lines.lines][:2] == [
        "मेरा नंबर [PHONE] है",
        "aadhaar [AADHAAR] se KYC hoga",
    ]
    from smriti_backend.pii.service import redacted_texts
    from smriti_worker.summarize import number_lines

    with sessions() as db:
        segs = db.scalars(select(TranscriptSegment)).all()
        lines = number_lines(segs, redacted_texts(db, segs))
    assert all(AADHAAR[:4] not in line.render() for line in lines)


def test_chunks_indexed_before_the_pii_stage_are_redacted_when_read(
    client: TestClient, world: dict, sessions: sessionmaker[Session]
) -> None:
    from sqlalchemy import update

    from smriti_backend.context.assembler import Assembler, Budgets, Retrieved, SessionInput
    from smriti_backend.context.tokens import EstimatingCounter
    from smriti_backend.search.models import SearchChunk

    # As if indexed before 6.2: the chunk holds the raw line.
    with sessions.begin() as db:
        chunk = db.scalars(select(SearchChunk)).first()
        assert chunk is not None
        chunk_id = chunk.id
        db.execute(
            update(SearchChunk)
            .where(SearchChunk.id == chunk_id)
            .values(text=f"KYC aadhaar {AADHAAR} and phone 9876543210", search_text="kyc aadhaar")
        )
    hits = client.get(
        "/search", params={"q": "kyc aadhaar", "mode": "keyword"}, headers=world["alice"].headers
    ).json()["results"]
    assert hits and all(AADHAAR not in str(h) and "9876543210" not in str(h) for h in hits)
    assert any("[AADHAAR]" in h["text"] and "[PHONE]" in h["text"] for h in hits)
    with sessions() as db:
        alice = db.get(User, world["alice"].id)
        context = Assembler(EstimatingCounter(), Budgets(600, 1000, 10000)).assemble(
            db,
            alice,
            SessionInput(question="KYC?", retrieved=[Retrieved("search_chunk", str(chunk_id))]),
        )
    assert AADHAAR not in context.text and "[AADHAAR]" in context.text

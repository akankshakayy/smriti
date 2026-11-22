"""Search: never another user's chunks through either path, re-indexing replaces
old chunks, Devanagari and Roman spellings find each other, and filters work."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import Role, User
from smriti_backend.context.models import (
    GlossaryTerm,
    Person,
    PinnedItem,
    PinnedItemType,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue, get_job_queue
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.llm.gateway import PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.testing import HashingEmbeddingClient
from smriti_backend.search.models import SearchChunk
from smriti_backend.search.service import Filters, Mode, SearchUnavailable, search

from .conftest import Actor, MakeActor, fake_embeddings, index

pytestmark = pytest.mark.integration

Line = tuple[str, str]  # (speaker label, text)


def meeting(
    sessions: sessionmaker[Session], owner: Actor, title: str, day: int, lines: list[Line]
) -> uuid.UUID:
    with sessions.begin() as db:
        c = Conversation(
            title=title,
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime(2026, 10, day, 10, tzinfo=UTC),
        )
        db.add(c)
        db.flush()
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        for i, (label, text) in enumerate(lines):
            db.add(
                TranscriptSegment(
                    conversation_id=c.id,
                    transcript_id=t.id,
                    source=TrackSource.MIC,
                    speaker_label=label,
                    start_ms=i * 10_000,
                    end_ms=i * 10_000 + 9_000,
                    text=text,
                )
            )
        cid = c.id
    index(sessions, cid)
    return cid


@pytest.fixture
def world(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> dict[str, Any]:
    alice, bob, admin = make_actor("alice"), make_actor("bob"), make_actor("root", Role.ADMIN)
    with sessions.begin() as db:
        db.add(GlossaryTerm(term="DMT", aliases=["डीएमटी"], expansion="Domestic Money Transfer"))
        db.add(Person(name="Priya Sharma", aliases=["प्रिया", "Priya"]))
    sync = meeting(
        sessions,
        alice,
        "North sync",
        20,
        [
            ("Speaker 1", "डीएमटी का टारगेट इस हफ्ते पूरा हुआ"),
            ("Speaker 2", "Budget review Friday ko hoga"),
            ("Speaker 1", "कल की मीटिंग में प्रिया ने report दिखाई"),
        ],
    )
    launch = meeting(
        sessions,
        alice,
        "Launch plan",
        28,
        [
            ("Speaker 1", "The DMT launch moves to March"),
            ("Speaker 2", "Office shifting is in June"),
        ],
    )
    secret = meeting(
        sessions,
        bob,
        "Bob private",
        25,
        [
            ("Speaker 1", "Secret budget cut for DMT, डीएमटी बंद"),
        ],
    )
    with sessions.begin() as db:
        ws = Workspace(name="North")
        db.add(ws)
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=alice.id, role=WorkspaceRole.MEMBER))
        for cid in (sync, secret):  # bob's pinned here: still not hers to read
            db.add(
                PinnedItem(
                    workspace_id=ws.id, item_type=PinnedItemType.CONVERSATION, item_id=str(cid)
                )
            )
        person = db.scalars(select(Person)).one().id
        ws_id = ws.id
    return {
        "alice": alice,
        "bob": bob,
        "admin": admin,
        "sync": sync,
        "launch": launch,
        "secret": secret,
        "workspace": ws_id,
        "person": person,
    }


def run(
    sessions: sessionmaker[Session],
    actor: Actor,
    q: str,
    mode: Mode = Mode.HYBRID,
    embeddings: EmbeddingGateway | None = None,
    min_similarity: float = 0.5,
    **filters: Any,  # noqa: ANN401
) -> list[SearchChunk]:
    with sessions() as db:
        user = db.get(User, actor.id)
        results = search(
            db,
            user,
            q,
            mode=mode,
            filters=Filters(**filters),  # type: ignore[arg-type]
            embeddings=embeddings or fake_embeddings(sessions),
            limit=20,
            min_similarity=min_similarity,
        )
        return [h.chunk for h in results.hits]


def meetings_of(chunks: list[SearchChunk]) -> set[uuid.UUID]:
    return {c.conversation_id for c in chunks}


# --- permissions ---------------------------------------------------------------------


@pytest.mark.parametrize("mode", [Mode.KEYWORD, Mode.VECTOR, Mode.HYBRID])
def test_search_never_returns_another_users_chunks(
    sessions: sessionmaker[Session], world: dict[str, Any], mode: Mode
) -> None:
    # Similarity threshold 0: every nearest neighbour comes back, related or not, and
    # still none of bob's chunks reach alice.
    for q in ("DMT budget", "Secret budget cut", "डीएमटी बंद"):
        found = run(sessions, world["alice"], q, mode, min_similarity=0.0)
        assert found and world["secret"] not in meetings_of(found), (mode, q)
        # ... not even through a workspace where bob's meeting is pinned
        in_ws = run(
            sessions, world["alice"], q, mode, workspace_id=world["workspace"], min_similarity=0.0
        )
        assert world["secret"] not in meetings_of(in_ws)
    assert meetings_of(run(sessions, world["bob"], "budget", mode, min_similarity=0.0)) == {
        world["secret"]
    }
    # Admins neither, without break-glass (test_break_glass.py covers the grant).
    admin = run(sessions, world["admin"], "Secret budget cut", mode, min_similarity=0.0)
    assert meetings_of(admin) == set()


def test_the_api_applies_permissions_and_audits(client: TestClient, world: dict[str, Any]) -> None:
    response = client.get("/search", params={"q": "budget"}, headers=world["alice"].headers)
    body = response.json()
    assert response.status_code == 200 and body["mode"] == "hybrid"
    assert {r["conversation_id"] for r in body["results"]} == {str(world["sync"])}
    hit = body["results"][0]
    assert hit["conversation_title"] == "North sync" and hit["speakers"] == ["Speaker 2"]
    assert hit["highlight"] and "[[budget]]" in hit["highlight"].lower()
    assert hit["segment_ids"] and hit["start_ms"] == 10_000
    assert client.get("/search", params={"q": "budget"}).status_code == 401


# --- re-indexing ---------------------------------------------------------------------


def test_re_indexing_replaces_old_chunks(
    client: TestClient, sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    def chunks() -> list[SearchChunk]:
        with sessions() as db:
            return list(
                db.scalars(
                    select(SearchChunk)
                    .where(SearchChunk.conversation_id == world["sync"])
                    .order_by(SearchChunk.position)
                )
            )

    before = chunks()
    queue = PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)
    client.app.dependency_overrides[get_job_queue] = lambda: queue  # type: ignore[attr-defined]

    # A person names a speaker: an index job is queued, once.
    for _ in range(2):
        named = client.put(
            f"/conversations/{world['sync']}/speakers/Speaker 2",
            json={"display_name": "Priya Sharma"},
            headers=world["alice"].headers,
        )
        assert named.status_code == 200, named.text
    with sessions() as db:
        jobs = db.scalars(
            select(Job).where(Job.stage == "index", Job.status == JobStatus.PENDING)
        ).all()
    assert len(jobs) == 1 and jobs[0].conversation_id == world["sync"]
    index(sessions, world["sync"])

    renamed = chunks()
    assert {c.id for c in renamed}.isdisjoint({c.id for c in before})  # replaced, not added
    assert len(renamed) == len(before)
    assert renamed[1].speakers == ["Priya Sharma"] and renamed[1].speaker_labels == ["Speaker 2"]
    assert meetings_of(run(sessions, world["alice"], "budget", speaker="Priya Sharma")) == {
        world["sync"]
    }

    # A new transcript version (a correction or re-transcription): its chunks replace the old.
    with sessions.begin() as db:
        newer = Transcript(conversation_id=world["sync"], kind=TranscriptKind.DIARIZED)
        db.add(newer)
        db.flush()
        db.add(
            TranscriptSegment(
                conversation_id=world["sync"],
                transcript_id=newer.id,
                source=TrackSource.MIC,
                speaker_label="Speaker 1",
                start_ms=0,
                end_ms=5_000,
                text="Corrected text only",
            )
        )
        newer_id = newer.id
    index(sessions, world["sync"])

    final = chunks()
    assert [(c.transcript_id, c.text) for c in final] == [(newer_id, "Corrected text only")]
    assert world["sync"] not in meetings_of(run(sessions, world["alice"], "budget"))


# --- cross-script ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("DMT target", "डीएमटी का टारगेट इस हफ्ते पूरा हुआ"),  # Roman finds Devanagari (glossary alias)
        ("डीएमटी launch", "The DMT launch moves to March"),  # and the other way
        ("meeting", "कल की मीटिंग में प्रिया ने report दिखाई"),  # a word, by its cross-script key
        ("Priya", "कल की मीटिंग में प्रिया ने report दिखाई"),  # a person, by alias
    ],
)
def test_devanagari_and_roman_spellings_find_each_other(
    sessions: sessionmaker[Session], world: dict[str, Any], query: str, expected: str
) -> None:
    found = run(sessions, world["alice"], query, Mode.KEYWORD)
    assert expected in [c.text for c in found]


def test_typos_still_match(sessions: sessionmaker[Session], world: dict[str, Any]) -> None:
    assert "Office shifting is in June" in [
        c.text for c in run(sessions, world["alice"], "shiftng", Mode.KEYWORD)
    ]


# --- filters -------------------------------------------------------------------------


def test_filters(sessions: sessionmaker[Session], world: dict[str, Any]) -> None:
    alice = world["alice"]
    both = {world["sync"], world["launch"]}
    assert meetings_of(run(sessions, alice, "DMT")) == both
    assert meetings_of(run(sessions, alice, "DMT", date_from=datetime(2026, 10, 25).date())) == {
        world["launch"]
    }
    assert meetings_of(run(sessions, alice, "DMT", date_to=datetime(2026, 10, 20).date())) == {
        world["sync"]
    }
    assert meetings_of(run(sessions, alice, "DMT", conversation_id=world["launch"])) == {
        world["launch"]
    }
    assert meetings_of(run(sessions, alice, "DMT", workspace_id=world["workspace"])) == {
        world["sync"]
    }
    assert meetings_of(run(sessions, alice, "DMT", workspace_id=uuid.uuid4())) == set()
    spoken = run(sessions, alice, "June", speaker="Speaker 2")
    assert [c.text for c in spoken] == ["Office shifting is in June"]
    assert run(sessions, alice, "June", speaker="Speaker 1") == []
    about = run(sessions, alice, "report", person_id=world["person"])
    assert [c.text for c in about] == ["कल की मीटिंग में प्रिया ने report दिखाई"]


# --- embeddings ----------------------------------------------------------------------


def test_embeddings_go_through_the_gateway_and_fail_soft(
    sessions: sessionmaker[Session], world: dict[str, Any]
) -> None:
    with sessions() as db:
        purposes = {s.purpose for s in db.scalars(select(LLMSnapshot))}
        sample = db.scalars(
            select(LLMSnapshot).where(LLMSnapshot.purpose == "search.index")
        ).first()
    assert {"search.index"} <= purposes
    assert (
        sample is not None
        and sample.template_name == "(embedding)"
        and sample.params == {"dimensions": 1024}
    )

    class Down(HashingEmbeddingClient):
        def embed(self, texts: list[str]) -> Any:  # noqa: ANN401
            from smriti_backend.llm import LLMError

            raise LLMError("embedding endpoint unreachable")

    down = EmbeddingGateway(Down(), PostgresSnapshotStore(sessions))
    with sessions() as db:
        user = db.get(User, world["alice"].id)
        results = search(db, user, "budget", embeddings=down)  # type: ignore[arg-type]
        assert results.mode == Mode.KEYWORD and "unavailable" in (results.note or "")
        assert results.hits  # keyword still answers
        with pytest.raises(SearchUnavailable):
            search(db, user, "budget", mode=Mode.VECTOR, embeddings=down)  # type: ignore[arg-type]

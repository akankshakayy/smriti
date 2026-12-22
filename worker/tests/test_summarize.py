"""The summarize stage end to end on the database, with a fake LLM."""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import smriti_worker.summarize as summarize_module
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.jobs import Job, JobStatus, PostgresJobQueue
from smriti_backend.llm import LLMError
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.llm.testing import ScriptedChatClient
from smriti_backend.storage import LocalFileStorage
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem, SummaryItemKind
from smriti_worker.summarize import (
    PROMPT_VERSION,
    SummaryInputError,
    enqueue_missing,
    summarize_conversation,
)

pytestmark = pytest.mark.integration

LINES = [
    (0, "Speaker 1", "Chalo, launch ki baat karte hain."),
    (4000, "Speaker 2", "Priya will send the deck by Friday."),
    (9000, "Speaker 1", "Okay, we go with the March launch then."),
]

REPLY = {
    "summary": [{"text": "The team planned the launch.", "citations": ["S1", "S3"]}],
    "decisions": [{"text": "Launch in March.", "citations": ["S3"]}],
    "commitments": [
        {"text": "Send the deck.", "owner": "Priya", "due": "Friday", "citations": ["S2"]}
    ],
    "action_items": [
        {"text": "Book a venue.", "owner": "Rahul", "due": "Monday", "citations": ["S1"]},
        {"text": "Hallucinated task.", "citations": ["S42"]},
    ],
}


class FakeLLM(ScriptedChatClient):
    """Gives the same reply to every call."""

    def __init__(self, reply: object = REPLY) -> None:
        super().__init__([reply] * 10)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def queue(sessions: sessionmaker[Session]) -> PostgresJobQueue:
    return PostgresJobQueue(sessions, default_max_attempts=3, retry_backoff_seconds=0)


def make_conversation(sessions: sessionmaker[Session]) -> uuid.UUID:
    with sessions.begin() as session:
        owner = create_local_user(session, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        conversation = Conversation(
            title="Launch sync",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        session.add(conversation)
        session.flush()
        return conversation.id


def add_version(
    sessions: sessionmaker[Session],
    conversation_id: uuid.UUID,
    kind: TranscriptKind,
    lines: Sequence[tuple[int, str | None, str]] = LINES,
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A transcript version with these lines; returns its id and its segment ids."""
    with sessions.begin() as session:
        raw_id = session.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == conversation_id,
                Transcript.kind == TranscriptKind.RAW_ASR,
            )
        ).first()
        transcript = Transcript(
            conversation_id=conversation_id,
            kind=kind,
            derived_from_id=raw_id,
            model="fake",
            raw_output_key="unused",
        )
        session.add(transcript)
        session.flush()
        segments = [
            TranscriptSegment(
                conversation_id=conversation_id,
                transcript_id=transcript.id,
                source=TrackSource.MIC,
                speaker_label=label if kind == TranscriptKind.DIARIZED else None,
                start_ms=start,
                end_ms=start + 3000,
                text=text,
            )
            for start, label, text in lines
        ]
        session.add_all(segments)
        session.flush()
        return transcript.id, [s.id for s in segments]


def run(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    conversation_id: uuid.UUID,
    llm: FakeLLM | None = None,
) -> uuid.UUID | None:
    return summarize_conversation(
        conversation_id,
        sessions,
        storage,
        LLMGateway(llm or FakeLLM(), PostgresSnapshotStore(sessions)),
        10_000,
        "English",
    )


def test_stores_cited_items_and_drops_the_unsupported(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)
    diarized_id, segment_ids = add_version(sessions, conversation_id, TranscriptKind.DIARIZED)
    llm = FakeLLM()

    summary_id = run(sessions, storage, conversation_id, llm)

    assert summary_id is not None
    # The LLM saw the current (diarized) version, with speaker labels, not UUIDs.
    prompt = llm.calls[0][1]["content"]
    assert "[S2] 00:00:04 Speaker 2, mic: Priya will send the deck by Friday." in prompt
    assert str(segment_ids[0]) not in prompt
    with sessions() as session:
        summary = session.get(Summary, summary_id)
        assert summary is not None
        items = session.scalars(
            select(SummaryItem)
            .where(SummaryItem.summary_id == summary_id)
            .order_by(SummaryItem.position)
        ).all()
        cites = {
            item.id: list(
                session.scalars(
                    select(SummaryCitation.segment_id)
                    .where(SummaryCitation.item_id == item.id)
                    .order_by(SummaryCitation.position)
                )
            )
            for item in items
        }
        audit = session.scalars(
            select(AuditLog).where(AuditLog.resource_id == str(summary_id))
        ).one()
        (snapshot,) = session.scalars(select(LLMSnapshot)).all()

    assert (summary.transcript_id, summary.model, summary.prompt_version) == (
        diarized_id, "fake-llm:test", PROMPT_VERSION,
    )  # fmt: skip
    assert [(i.kind, i.text, i.owner, i.due, cites[i.id]) for i in items] == [
        (SummaryItemKind.POINT, "The team planned the launch.", None, None,
         [segment_ids[0], segment_ids[2]]),
        (SummaryItemKind.DECISION, "Launch in March.", None, None, [segment_ids[2]]),
        (SummaryItemKind.COMMITMENT, "Send the deck.", "Priya", "Friday", [segment_ids[1]]),
        # Owner and date are not in the cited line: unknown, never guessed.
        (SummaryItemKind.ACTION_ITEM, "Book a venue.", None, None, [segment_ids[0]]),
    ]  # fmt: skip
    assert audit.actor_user_id is None
    assert audit.details["dropped_count"] == 3

    stored = json.loads(storage.open(summary.raw_output_key).read())
    assert stored["calls"] == [{"step": "extract", "part": 1, "snapshot_id": str(snapshot.id)}]
    # The snapshot in the database holds the exact prompt, its sources and the reply.
    assert snapshot.messages == llm.calls[0]
    assert (snapshot.conversation_id, snapshot.status) == (conversation_id, SnapshotStatus.OK)
    assert (snapshot.template_name, snapshot.template_version) == ("summary.extract", 8)
    assert [c["id"] for c in snapshot.context] == [str(s) for s in segment_ids]
    assert snapshot.output == llm.replies[0]
    assert stored["refs"]["S2"] == str(segment_ids[1])
    assert {d["why"] for d in stored["dropped"]} == {
        "no valid citation",
        "owner not in the cited lines",
        "due date not in the cited lines",
    }


def test_rerun_is_a_no_op(sessions: sessionmaker[Session], storage: LocalFileStorage) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)
    run(sessions, storage, conversation_id)
    again = FakeLLM()

    assert run(sessions, storage, conversation_id, again) is None
    assert again.calls == []


def test_a_new_current_version_gets_its_own_summary(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    conversation_id = make_conversation(sessions)
    raw_id, _ = add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)
    first = run(sessions, storage, conversation_id)
    diarized_id, _ = add_version(sessions, conversation_id, TranscriptKind.DIARIZED)

    second = run(sessions, storage, conversation_id)

    with sessions() as session:
        assert session.get(Summary, first).transcript_id == raw_id  # type: ignore[union-attr]
        assert session.get(Summary, second).transcript_id == diarized_id  # type: ignore[union-attr]


def test_silent_recording_gets_an_empty_summary_without_an_llm_call(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR, lines=[])
    llm = FakeLLM()

    summary_id = run(sessions, storage, conversation_id, llm)

    assert llm.calls == []
    with sessions() as session:
        assert (
            session.scalars(select(SummaryItem).where(SummaryItem.summary_id == summary_id)).all()
            == []
        )


def test_needs_a_transcript(sessions: sessionmaker[Session], storage: LocalFileStorage) -> None:
    with pytest.raises(SummaryInputError):
        run(sessions, storage, make_conversation(sessions))
    with pytest.raises(SummaryInputError):
        run(sessions, storage, uuid.uuid4())


def test_database_failure_removes_the_output(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(summarize_module, "record", fail)
    with pytest.raises(RuntimeError):
        run(sessions, storage, conversation_id)

    assert list((tmp_path / "storage").glob("**/provenance.json")) == []
    with sessions() as session:
        assert session.scalars(select(Summary)).all() == []


def test_backfill_enqueues_only_what_is_missing(
    sessions: sessionmaker[Session], storage: LocalFileStorage, queue: PostgresJobQueue
) -> None:
    missing = make_conversation(sessions)
    add_version(sessions, missing, TranscriptKind.RAW_ASR)
    done = make_conversation(sessions)
    add_version(sessions, done, TranscriptKind.RAW_ASR)
    run(sessions, storage, done)
    busy = make_conversation(sessions)
    add_version(sessions, busy, TranscriptKind.RAW_ASR)
    queue.enqueue("diarize", {"conversation_id": str(busy)})  # will summarize when done
    make_conversation(sessions)  # not transcribed

    assert enqueue_missing(sessions, queue) == [missing]
    # A second backfill sees the job that is now waiting.
    assert enqueue_missing(sessions, queue) == []
    with sessions() as session:
        jobs = session.scalars(select(Job).where(Job.stage == "summarize")).all()
    assert [(j.payload, j.status) for j in jobs] == [
        ({"conversation_id": str(missing)}, JobStatus.PENDING)
    ]


def test_a_failed_llm_call_is_still_recorded(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)

    class Down(FakeLLM):
        def complete_json(self, messages: list[Message]) -> ChatResult:
            raise LLMError("connection refused")

    with pytest.raises(LLMError):
        run(sessions, storage, conversation_id, Down())

    with sessions() as session:
        (snapshot,) = session.scalars(select(LLMSnapshot)).all()
        assert session.scalars(select(Summary)).all() == []
    assert (snapshot.status, snapshot.error) == (
        SnapshotStatus.ERROR, "LLMError: connection refused",
    )  # fmt: skip


def test_snapshots_are_immutable_and_go_with_their_conversation(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    conversation_id = make_conversation(sessions)
    add_version(sessions, conversation_id, TranscriptKind.RAW_ASR)
    run(sessions, storage, conversation_id)

    with pytest.raises(DBAPIError, match="immutable"), sessions.begin() as session:
        session.execute(update(LLMSnapshot).values(output="edited"))

    with sessions.begin() as session:
        session.execute(delete(Conversation).where(Conversation.id == conversation_id))
    with sessions() as session:
        assert session.scalars(select(LLMSnapshot)).all() == []


# --- 10.67: no anonymous speakers; Summarize again ------------------------------------


def test_anonymous_speakers_never_reach_a_summary_and_confirmed_names_are_shown(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    from smriti_backend.conversations.models import SpeakerName

    cid = make_conversation(sessions)
    add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_version(sessions, cid, TranscriptKind.DIARIZED)
    with sessions.begin() as db:
        db.add(SpeakerName(conversation_id=cid, speaker_label="Speaker 1", display_name="Asha"))
    reply = {
        "summary": [{"text": "Speaker 2 explained the plan.", "citations": ["S2"]}],
        "decisions": [],
        "commitments": [
            {"text": "Send the deck.", "owner": "Speaker 2", "due": "Friday", "citations": ["S2"]},
            {"text": "Confirm March.", "owner": "Asha", "due": None, "citations": ["S3"]},
        ],
        "action_items": [],
    }
    llm = FakeLLM(reply)
    run(sessions, storage, cid, llm)
    prompt = llm.calls[0][-1]["content"]
    assert "Asha, mic: Okay, we go with the March launch" in prompt  # confirmed name shown
    assert "Speaker 2, mic: Priya will send" in prompt  # anonymous: a label, never a name
    with sessions() as db:
        items = {i.text: i for i in db.scalars(select(SummaryItem))}
    assert "A participant explained the plan." in items
    assert items["Send the deck."].owner is None  # an anonymous speaker is never an owner
    assert items["Confirm March."].owner == "Asha"  # the cited line's confirmed speaker


def test_summarize_again_keeps_the_old_summary_and_every_edit(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> None:
    from smriti_backend.summaries.edits import SummaryItemEdit, edited_texts

    cid = make_conversation(sessions)
    add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_version(sessions, cid, TranscriptKind.DIARIZED)
    first = run(sessions, storage, cid)
    with sessions.begin() as db:
        item = db.scalars(
            select(SummaryItem).where(
                SummaryItem.summary_id == first, SummaryItem.text == "Launch in March."
            )
        ).one()
        db.add(SummaryItemEdit(item_id=item.id, conversation_id=cid, before_text=item.text,
                               text="Launch on 3 March.", edited_by=None))  # fmt: skip
    assert run(sessions, storage, cid) is None  # without "again": a no-op
    second = summarize_conversation(
        cid, sessions, storage, LLMGateway(FakeLLM(), PostgresSnapshotStore(sessions)),
        10_000, "English", again=True,
    )  # fmt: skip
    assert second is not None and second != first
    with sessions() as db:
        old, new = db.get(Summary, first), db.get(Summary, second)
        assert old.replaced_at is not None and new.replaced_at is None  # type: ignore[union-attr]
        items = list(db.scalars(select(SummaryItem).where(SummaryItem.summary_id == second)))
        texts = edited_texts(db, [i.id for i in items])
        assert "Launch on 3 March." in texts.values()  # the person's edit is kept
        decisions = [i for i in items if i.text == "Launch in March."]
        assert len(decisions) == 1  # not duplicated by the new run
        assert decisions[0].verdict == "supported"  # carried over, not judged again


def test_prompt_compare_counts_anonymous_speakers_and_stores_numbers_only(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    import smriti_worker.llm_compare as compare
    from smriti_backend.metrics.models import EvalRun
    from smriti_backend.settings import get_settings

    cid = make_conversation(sessions)
    add_version(sessions, cid, TranscriptKind.RAW_ASR)
    add_version(sessions, cid, TranscriptKind.DIARIZED)
    reply = {
        "summary": [{"text": "Speaker 2 explained the plan.", "citations": ["S2"]}],
        "commitments": [{"text": "Send the deck.", "owner": "Speaker 2", "citations": ["S2"]}],
        "verdicts": [{"item": "I1", "verdict": "supported", "reason": "said"}],
    }
    gateway = LLMGateway(FakeLLM(reply), PostgresSnapshotStore(sessions))
    monkeypatch.setattr(compare, "get_gateway", lambda: gateway)
    rows = compare.compare_prompts(cid, sessions, get_settings())
    assert [r["prompt"] for r in rows] == ["summary.extract@6", "summary.extract@8"]
    assert all(r["anonymous_in_text"] == 1 and r["anonymous_owner"] == 1 for r in rows)
    assert compare.EVALUATE_PROMPT == ("summary.evaluate", 3)  # restored after judging
    with sessions() as db:
        runs = db.scalars(select(EvalRun).where(EvalRun.suite == compare.PROMPT_SUITE)).all()
        assert len(runs) == 2
        assert "explained" not in json.dumps([r.totals for r in runs])  # numbers only

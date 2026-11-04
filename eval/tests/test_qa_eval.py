"""The search golden set: scoring, loading, and a run through the real search."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.llm.gateway import PostgresSnapshotStore
from smriti_backend.llm.testing import HashingEmbeddingClient
from smriti_backend.search.indexer import index_conversation
from smriti_backend.settings import Settings
from smriti_eval import qa_eval
from smriti_eval.golden import GoldenError


def test_recall_and_reciprocal_rank() -> None:
    expected = {"a", "b"}
    ranked = [["x"], ["y", "a"], ["z"], ["b"], ["w"], ["q"]]

    s = qa_eval.score(expected, ranked)

    assert s["recall@5"] == 1.0  # a (rank 2) and b (rank 4)
    assert s["rr"] == 0.5  # first relevant at rank 2
    assert qa_eval.score({"a"}, [["x"]] * 6 + [["a"]])["recall@5"] == 0.0
    assert qa_eval.score({"a"}, [["x"]] * 6 + [["a"]])["recall@10"] == 1.0
    assert qa_eval.score({"a"}, [])["rr"] == 0.0


def test_malformed_questions_are_refused(tmp_path: Path) -> None:
    (tmp_path / "q.json").write_text(
        json.dumps({"question": "x", "as_user": "u", "reference_status": "draft"})
    )
    with pytest.raises(GoldenError, match="expected"):
        qa_eval.load_all(tmp_path)


@pytest.mark.integration
def test_run_scores_questions_through_the_real_search(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    with sessions.begin() as db:
        owner = create_local_user(db, username="evaluser", password="x" * 12)
        stranger = create_local_user(db, username="stranger", password="x" * 12)
        c = Conversation(
            title="Synthetic",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        db.add(c)
        db.flush()
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        ids = []
        for i, (label, text) in enumerate(
            [
                ("Speaker 1", "Budget review moves to Friday"),
                ("Speaker 2", "The office shifts in June"),
            ]
        ):
            s = TranscriptSegment(
                conversation_id=c.id,
                transcript_id=t.id,
                source=TrackSource.MIC,
                speaker_label=label,
                start_ms=i * 10_000,
                end_ms=i * 10_000 + 9_000,
                text=text,
            )
            db.add(s)
            db.flush()
            ids.append(str(s.id))
        cid, stranger_name = c.id, stranger.username
    gateway = EmbeddingGateway(HashingEmbeddingClient(), PostgresSnapshotStore(sessions))
    index_conversation(cid, sessions, gateway, Settings())
    questions = [
        qa_eval.Question(
            "budget",
            "When is the budget review?",
            "evaluser",
            "verified",
            [{"segment_id": ids[0]}],
            {},
        ),
        qa_eval.Question(
            "office", "office June", "evaluser", "verified", [{"segment_id": ids[1]}], {}
        ),
        # Permissions apply: someone else asking finds nothing.
        qa_eval.Question(
            "stranger", "office June", stranger_name, "verified", [{"segment_id": ids[1]}], {}
        ),
    ]

    with sessions() as db:
        result, path = qa_eval.run(
            questions,
            db,
            gateway,
            Settings(),
            results_dir=tmp_path,
            now=lambda: datetime(2026, 11, 4, tzinfo=UTC),
        )

    by_id = {q["id"]: q for q in result["questions"]}
    assert by_id["budget"]["rr"] == 1.0 and by_id["office"]["recall@5"] == 1.0
    assert by_id["stranger"]["recall@10"] == 0.0 and by_id["stranger"]["top"] == []
    assert result["totals"]["mrr"] == pytest.approx(2 / 3, abs=1e-3)
    assert result["config"]["embedder"] == "fake-embedding:test"
    assert (
        path.name.startswith("20261104T000000Z-") and json.loads(path.read_text())["suite"] == "qa"
    )
    assert "TOTAL" in qa_eval.format_table(result)

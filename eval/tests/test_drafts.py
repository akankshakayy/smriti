"""Drafting a golden sample from a stored, diarized recording."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.models import AuditAction, AuditLog
from smriti_backend.auth.service import create_local_user
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import LocalFileStorage
from smriti_eval.drafts import DraftError, write_draft
from smriti_eval.golden import check_audio, load_sample

pytestmark = pytest.mark.integration

AUDIO = b"mic audio bytes"


def make_diarized_conversation(
    sessions: sessionmaker[Session], storage: LocalFileStorage
) -> uuid.UUID:
    with sessions.begin() as session:
        owner = create_local_user(session, username=f"u{uuid.uuid4().hex[:8]}", password="x" * 12)
        conversation = Conversation(
            title="Website SEO",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        session.add(conversation)
        session.flush()
        key = f"conversations/{conversation.id}/audio/mic-1.wav"
        storage.save(key, AUDIO)
        session.add(
            AudioTrack(
                conversation_id=conversation.id, source=TrackSource.MIC, storage_key=key,
                content_type="audio/wav", size_bytes=len(AUDIO), sha256="0" * 64,
            )
        )  # fmt: skip
        raw = Transcript(conversation_id=conversation.id, kind=TranscriptKind.RAW_ASR, model="asr")
        session.add(raw)
        session.flush()
        diarized = Transcript(
            conversation_id=conversation.id, kind=TranscriptKind.DIARIZED,
            derived_from_id=raw.id, model="diarizer",
        )  # fmt: skip
        session.add(diarized)
        session.flush()
        for start, end, who, text in [
            (880, 13_080, "Speaker 1", "तो मेरा सजेशन"),
            (13_940, 20_000, "Speaker 1", "गूगल   पे SEO"),
            (21_000, 22_000, "Speaker 2", "पहले"),
        ]:
            session.add(
                TranscriptSegment(
                    conversation_id=conversation.id, transcript_id=diarized.id,
                    source=TrackSource.MIC, speaker_label=who, start_ms=start, end_ms=end,
                    text=text,
                )
            )  # fmt: skip
        return conversation.id


def test_draft_is_a_loadable_sample_marked_draft(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path / "storage")
    conversation_id = make_diarized_conversation(sessions, storage)

    path = write_draft(
        conversation_id, "seo-ai-agents", sessions, storage, root=tmp_path / "golden"
    )

    sample = load_sample(path)
    check_audio(sample)  # the copied audio matches its recorded checksum
    assert sample.status == "draft"
    assert (path / "audio" / "mic.wav").read_bytes() == AUDIO
    assert [(ln.start_ms, ln.text) for ln in sample.lines] == [
        (880, "तो मेरा सजेशन"),
        (13_940, "गूगल पे SEO"),
        (21_000, "पहले"),
    ]
    # Consecutive lines of one speaker become one turn.
    assert [(t.start_ms, t.end_ms, t.speaker) for t in sample.turns] == [
        (880, 20_000, "Speaker 1"),
        (21_000, 22_000, "Speaker 2"),
    ]
    header = (path / "reference_transcript.txt").read_text(encoding="utf-8")
    assert "DRAFT" in header
    assert "(asr + diarizer)" in header  # the text's ASR model, not only the diarizer
    with sessions() as session:
        [entry] = session.scalars(
            select(AuditLog).where(AuditLog.resource_id == str(conversation_id))
        ).all()
    assert entry.action == AuditAction.EXPORT
    assert entry.details["sample"] == "seo-ai-agents"


def test_existing_sample_is_never_overwritten(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path / "storage")
    conversation_id = make_diarized_conversation(sessions, storage)
    corrected = tmp_path / "golden" / "seo"
    corrected.mkdir(parents=True)
    (corrected / "reference_transcript.txt").write_text("hand corrected")

    with pytest.raises(DraftError, match="not overwriting"):
        write_draft(conversation_id, "seo", sessions, storage, root=tmp_path / "golden")

    assert (corrected / "reference_transcript.txt").read_text() == "hand corrected"
    with pytest.raises(DraftError, match="letters"):
        write_draft(conversation_id, "../escape", sessions, storage, root=tmp_path / "golden")

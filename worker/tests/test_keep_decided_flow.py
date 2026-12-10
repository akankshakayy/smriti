"""10.53 and 10.49 in the database (synthetic meeting, fake diarizer): Re-identify keeps
a "Not enrolled" decision and a text correction, the answer key still sees them, and
the speaker separation reference reads people's corrected lines."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.corrections import (
    SegmentCorrection,
    corrected_texts,
    corrected_version,
)
from smriti_backend.conversations.models import (
    Conversation,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import PostgresJobQueue
from smriti_backend.speaker_id.answer_key import Truth, meeting_key
from smriti_backend.speaker_id.labels import naming_states
from smriti_backend.speaker_id.models import (
    SegmentSpeakerOverride,
    SpeakerEdit,
    SpeakerEditKind,
)
from smriti_backend.storage import LocalFileStorage
from smriti_worker.diar_eval import reference_lines
from smriti_worker.diar_score import score
from smriti_worker.diarize import diarize_conversation
from smriti_worker.transcribe import transcribe_conversation

from .test_diarize import FakeTranscriber, make_conversation, queue, storage  # noqa: F401
from .test_speaker_count import RecordingDiarizer

pytestmark = pytest.mark.integration


def _current(db: Session, cid) -> Transcript:  # noqa: ANN001
    return db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == cid, Transcript.id.in_(current_transcript_ids())
        )
    ).one()


def test_reidentify_keeps_not_enrolled_and_corrections_and_the_reference_reads_moves(
    sessions: sessionmaker[Session],
    storage: LocalFileStorage,  # noqa: F811
    queue: PostgresJobQueue,  # noqa: F811
) -> None:
    cid = make_conversation(sessions, storage)
    transcribe_conversation(cid, sessions, storage, FakeTranscriber(), queue)
    first = diarize_conversation(cid, sessions, storage, RecordingDiarizer(), queue)
    assert first is not None
    with sessions.begin() as db:
        owner = db.get(Conversation, cid).owner_id  # type: ignore[union-attr]
        base = db.get(Transcript, first)
        assert base is not None
        lines = list(
            db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == first)
                .order_by(TranscriptSegment.start_ms)
            )
        )
        labels = {s.speaker_label for s in lines}
        assert {"Speaker 1", "Speaker 3"} <= labels
        version = corrected_version(db, base)
        guest = SpeakerEdit(transcript_id=version.id, conversation_id=cid,
                            kind=SpeakerEditKind.NOT_ENROLLED, speaker_label="Speaker 3",
                            details={"display_name": "Guest"}, edited_by=owner)  # fmt: skip
        db.add(guest)
        one = next(s for s in lines if s.speaker_label == "Speaker 1")
        db.add(
            SegmentCorrection(
                transcript_id=version.id,
                segment_id=one.id,
                conversation_id=cid,
                before_text=one.text,
                text="fixed words",
                edited_by=owner,
            )
        )
        # A line of Speaker 1 moved to Speaker 3 by the owner.
        moved = [s for s in lines if s.speaker_label == "Speaker 1"][-1]
        move = SpeakerEdit(transcript_id=version.id, conversation_id=cid,
                           kind=SpeakerEditKind.MOVE, speaker_label="Speaker 1",
                           details={"segment_id": str(moved.id), "to": "Speaker 3"},
                           edited_by=owner)  # fmt: skip
        db.add(move)
        db.flush()
        db.add(SegmentSpeakerOverride(transcript_id=version.id, segment_id=moved.id,
                                      conversation_id=cid, before_label="Speaker 1",
                                      speaker_label="Speaker 3", edit_id=move.id))  # fmt: skip

    # 10.49: the reference is the corrected lines; the moved line counts as corrected.
    with sessions() as db:
        ref, key = reference_lines(db, cid)
        assert key["not_enrolled"] == 1
        assert sum(1 for x in ref if x.moved) == 1
        assert any(x.person == "n:Speaker 3" for x in ref)
        measured = score(ref)
        assert measured["corrected_lines"] == 1

    request = {"num_speakers": 2, "requested_at": datetime.now(UTC).isoformat()}
    again = diarize_conversation(cid, sessions, storage, RecordingDiarizer(), queue,
                                 reidentify=request)  # fmt: skip
    assert again is not None and again != first
    with sessions() as db:
        assert _current(db, cid).id == again
        states = naming_states(db, again)
        assert states.get("Speaker 3") == SpeakerEditKind.NOT_ENROLLED
        new_lines = list(
            db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == again))
        )
        # The moved line is Speaker 3's in the new version too.
        assert any(
            s.speaker_label == "Speaker 3"
            and (s.start_ms, s.end_ms) == (moved.start_ms, moved.end_ms)
            for s in new_lines
        )
        fixed = corrected_texts(db, [s.id for s in new_lines])
        assert "fixed words" in fixed.values()
        key2 = meeting_key(db, cid)
        assert key2 is not None
        assert any(e.label == "Speaker 3" and e.truth == Truth.NOT_ENROLLED for e in key2.entries)
        carried = db.scalars(
            select(SpeakerEdit).where(
                SpeakerEdit.conversation_id == cid,
                SpeakerEdit.speaker_label == "Speaker 3",
                SpeakerEdit.kind == SpeakerEditKind.NOT_ENROLLED,
            )
        ).all()
        assert any(e.details.get("carried_from") == str(guest.id) for e in carried)
        corrected = db.scalars(
            select(Transcript).where(
                Transcript.derived_from_id == again, Transcript.kind == TranscriptKind.CORRECTED
            )
        ).all()
        assert len(corrected) == 1

"""Speaker scores from embeddings computed elsewhere (the Indic worker, 10.17).

The worker sends one embedding per speaker it found on a track. They are compared
here, in memory, with the voiceprints of the meeting's ENROLLED ATTENDEES only, and
only the scores are kept (user ids and numbers, like speaker_suggestions); the
embeddings are never stored or logged. `identify_speakers` turns the scores into
suggestions once the diarized version gives the speakers their labels, with its
usual rules (threshold, rejected people, named or unknown speakers skipped).

An embedding is compared only with voiceprints of the same model and dimension:
the worker uses the same embedding model as enrollment (DIARIZATION_EMBEDDING_MODEL).
"""

import math
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.models import MeetingAttendee, VoiceProfile


def _normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else list(vector)


def enrolled_attendees(db: Session, conversation_id: uuid.UUID) -> list[uuid.UUID]:
    return sorted(
        db.scalars(
            select(VoiceProfile.user_id)
            .join(MeetingAttendee, MeetingAttendee.user_id == VoiceProfile.user_id)
            .where(MeetingAttendee.conversation_id == conversation_id)
        ),
        key=str,
    )


def score_speakers(
    db: Session,
    conversation_id: uuid.UUID,
    speakers: Sequence[dict[str, Any]],
    model: str,
    settings: Settings,
) -> dict[str, Any]:
    """{"attendees": [user ids compared], "speakers": [{source, speaker, seconds,
    scores: [{user_id, score}]}]} for `speakers` = [{source, speaker, seconds,
    embedding}]. Nothing of the embeddings is in the result."""
    attendees = enrolled_attendees(db, conversation_id)
    out: dict[str, Any] = {"model": model, "attendees": [str(a) for a in attendees], "speakers": []}
    if not attendees or not crypto.enabled(settings):
        return out
    profiles = db.execute(
        select(VoiceProfile.user_id, VoiceProfile.embedding_encrypted, VoiceProfile.model).where(
            VoiceProfile.user_id.in_(attendees)
        )
    ).all()
    voices = {
        user_id: crypto.decrypt_vector(blob, user_id, settings)
        for user_id, blob, profile_model in profiles
        if profile_model == model
    }
    for sp in speakers:
        vector = _normalise(sp["embedding"])
        scores = [
            {
                "user_id": str(user),
                "score": round(sum(a * b for a, b in zip(vector, v, strict=True)), 4),
            }
            for user, v in voices.items()
            if len(v) == len(vector)
        ]
        out["speakers"].append(
            {
                "source": sp["source"],
                "speaker": int(sp["speaker"]),
                "seconds": round(float(sp.get("seconds") or 0.0), 1),
                "scores": sorted(scores, key=lambda s: -s["score"]),
            }
        )
    return out

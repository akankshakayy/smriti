"""Speaker scores from embeddings computed elsewhere (the Indic worker, 10.17), and
whom a meeting's speakers are compared with (`candidates`, 10.30).

Candidates: the meeting's ENROLLED ATTENDEES when it has attendees besides its owner
(the owner is always added); otherwise every enrolled, active person of the meeting's
organization, at the stricter SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES. Suggestions are
never names until a person confirms them.

The worker sends one embedding per speaker it found on a track. They are compared
here, in memory, with the candidates' voiceprints only, and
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

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.calibration import current_threshold, scope_offset
from smriti_backend.speaker_id.decision import Rules
from smriti_backend.speaker_id.models import MeetingAttendee, VoiceProfile
from smriti_backend.speaker_id.negatives import learned_bars

ATTENDEES = "attendees"
ORGANIZATION = "organization"


def _normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else list(vector)


def print_column(settings: Settings) -> ColumnElement[bytes]:
    """The voiceprint matching compares with (10.59): the enrollment part (the anchor)
    unless SPEAKER_MATCH_USE_LEARNED; a voiceprint that never learned has no separate
    anchor and is its enrollment."""
    if settings.speaker_match_use_learned:
        return VoiceProfile.embedding_encrypted  # type: ignore[return-value]
    return func.coalesce(VoiceProfile.anchor_encrypted, VoiceProfile.embedding_encrypted)


def enrolled_attendees(db: Session, conversation_id: uuid.UUID) -> list[uuid.UUID]:
    return sorted(
        db.scalars(
            select(VoiceProfile.user_id)
            .join(MeetingAttendee, MeetingAttendee.user_id == VoiceProfile.user_id)
            .where(MeetingAttendee.conversation_id == conversation_id)
        ),
        key=str,
    )


def has_attendees(db: Session, conversation: Conversation) -> bool:
    """Attendees besides the owner (who is always added)."""
    return (
        db.scalar(
            select(MeetingAttendee.id)
            .where(
                MeetingAttendee.conversation_id == conversation.id,
                (MeetingAttendee.user_id.is_(None))
                | (MeetingAttendee.user_id != conversation.owner_id),
            )
            .limit(1)
        )
        is not None
    )


def candidates(db: Session, conversation_id: uuid.UUID) -> tuple[list[uuid.UUID], str]:
    """Whom this meeting's speakers are compared with, and the scope
    (ATTENDEES or ORGANIZATION); see the module docstring."""
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        return [], ATTENDEES
    if has_attendees(db, conversation):
        return enrolled_attendees(db, conversation_id), ATTENDEES
    people = db.scalars(
        select(VoiceProfile.user_id)
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == conversation.organization_id, User.is_active.is_(True))
    )
    return sorted(people, key=str), ORGANIZATION


def threshold_for(scope: str, settings: Settings, base: float | None = None) -> float:
    """`base`: the organization's calibrated threshold (10.38), else the setting; a
    meeting compared with the whole organization keeps the stricter bar's offset."""
    base = settings.speaker_match_threshold if base is None else base
    if scope == ORGANIZATION:
        return min(1.0, base + scope_offset(settings))
    return base


def rules_for(db: Session, conversation_id: uuid.UUID, scope: str, settings: Settings) -> Rules:
    """The bars a suggestion must clear for this meeting (10.36), with what the
    organization learned (10.38): its weekly calibrated threshold, and stricter bars
    for people and pairs that were wrongly suggested before."""
    conversation = db.get(Conversation, conversation_id)
    base, people, pairs = None, {}, {}
    if conversation is not None:
        base = current_threshold(db, conversation.organization_id, settings)
        people, pairs = learned_bars(db, conversation.organization_id, settings)
    return Rules(
        threshold=threshold_for(scope, settings, base),
        margin=settings.speaker_match_margin,
        min_speech=settings.speaker_match_min_speech,
        piece_min_score=settings.speaker_match_piece_min_score,
        consistency=settings.speaker_match_consistency,
        threshold_for=people,
        margin_for=pairs,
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
    attendees, scope = candidates(db, conversation_id)
    out: dict[str, Any] = {
        "model": model,
        "attendees": [str(a) for a in attendees],
        "scope": scope,
        "speakers": [],
    }
    if not attendees or not crypto.enabled(settings):
        return out
    profiles = db.execute(
        select(VoiceProfile.user_id, print_column(settings), VoiceProfile.model).where(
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

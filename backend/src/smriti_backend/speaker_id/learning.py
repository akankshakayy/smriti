"""Learning from every meeting, safely (plan 10.38): how a voiceprint is made of its
parts, versioned, and rolled back.

A voiceprint has two parts, both encrypted like the voiceprint itself:
- the ANCHOR: the person's own enrollment recordings (one, or two devices averaged by
  speech seconds);
- the LEARNED part: the weighted sum of what confirmed meetings added. Each meeting
  counts by its clean speech seconds, capped at VOICE_LEARN_SECONDS_CAP, so a long
  meeting counts no more than a short one with enough speech.

`combine` mixes them: the learned part gets at most 1 - VOICE_ANCHOR_MIN_SHARE, and
never so much that any single meeting is more than VOICE_LEARN_MAX_MEETING_SHARE of
the voiceprint. One wrong confirmation can therefore move a voiceprint only a little,
and the enrollment always holds it in place.

A voiceprint can also be made of meetings alone (10.73, `rebuild`): when the voice
model changes, old voiceprints cannot be compared with it and the recordings are gone,
so the first confirmed speech makes a new one. It has no anchor (`meetings_only`); each
further meeting is averaged in by its weight. The old voiceprint stays as an earlier
version, unused: versions of another model cannot be gone back to.

Every change (enrolled, re-recorded, device added, learned, rolled back) is a
`voice_profile_versions` row with the whole state, so `rollback` can go back to any
earlier version (as a new version: history is never rewritten). A re-recording starts
afresh: its earlier versions and learning log are deleted with it. The caller commits
and audits.
"""

import math
import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.models import (
    VoiceChange,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceProfileVersion,
)


def normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else list(vector)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return float(sum(x * y for x, y in zip(normalise(a), normalise(b), strict=True)))


def _mix(vectors: Sequence[Sequence[float]], weights: Sequence[float]) -> list[float]:
    pairs = list(zip(vectors, weights, strict=True))
    return [sum(v[i] * w for v, w in pairs) for i in range(len(vectors[0]))]


def learned_share(weight: float, max_weight: float, settings: Settings) -> float:
    """The learned part's share of the voiceprint (0 when nothing was learned)."""
    if weight <= 0 or max_weight <= 0:
        return 0.0
    return min(
        1.0 - settings.voice_anchor_min_share,
        settings.voice_learn_max_meeting_share * weight / max_weight,
    )


def combine(
    anchor: Sequence[float],
    learned_sum: Sequence[float] | None,
    weight: float,
    max_weight: float,
    settings: Settings,
) -> list[float]:
    share = learned_share(weight, max_weight, settings) if learned_sum is not None else 0.0
    if share <= 0:
        return normalise(anchor)
    mean = normalise([v / weight for v in learned_sum])  # type: ignore[union-attr]
    return normalise(_mix([normalise(anchor), mean], [1.0 - share, share]))


def meeting_weight(clean_seconds: float, settings: Settings) -> float:
    return min(clean_seconds, settings.voice_learn_seconds_cap)


def anchor_of(profile: VoiceProfile, settings: Settings) -> list[float]:
    blob = profile.anchor_encrypted or profile.embedding_encrypted
    return crypto.decrypt_vector(blob, profile.user_id, settings)


def meetings_only(profile: VoiceProfile) -> bool:
    """Made of confirmed meetings alone, with no enrollment recording in it (10.73)."""
    return profile.anchor_encrypted is None and profile.learned_encrypted is not None


def rebuild(
    db: Session,
    profile: VoiceProfile,
    voice: Sequence[float],
    weight: float,
    model: str,
    settings: Settings,
    actor_id: uuid.UUID | None = None,
) -> VoiceProfileVersion:
    """The voiceprint starts again with another voice model, from one confirmed
    meeting's speech; what it was stays stored as its earlier version."""
    stored = db.scalar(
        select(VoiceProfileVersion.id).where(
            VoiceProfileVersion.user_id == profile.user_id,
            VoiceProfileVersion.version == profile.version,
        )
    )
    if stored is None:  # never written down (older rows): keep it before replacing it
        record_version(db, profile, VoiceChange.ENROLLED, None)
    voice = normalise(voice)
    owner = profile.user_id
    profile.model, profile.dimension = model, len(voice)
    profile.anchor_encrypted = None
    profile.learned_encrypted = crypto.encrypt_vector([weight * v for v in voice], owner, settings)
    profile.learned_weight = profile.learned_max_weight = weight
    profile.embedding_encrypted = crypto.encrypt_vector(voice, owner, settings)
    profile.samples, profile.recordings, profile.enrolled_seconds = 1, 0, 0.0
    return record_version(db, profile, VoiceChange.REBUILT, actor_id)


def learn(
    profile: VoiceProfile, voice: Sequence[float], weight: float, settings: Settings
) -> list[float]:
    """Add one confirmed meeting (`voice`, its weight) to the voiceprint; returns the
    new voiceprint (already stored on `profile`, encrypted)."""
    owner = profile.user_id
    voice = normalise(voice)
    old = (
        crypto.decrypt_vector(profile.learned_encrypted, owner, settings)
        if profile.learned_encrypted is not None
        else [0.0] * len(voice)
    )
    learned_sum = [a + weight * b for a, b in zip(old, voice, strict=True)]
    alone = meetings_only(profile)
    anchor = anchor_of(profile, settings)
    if (
        profile.anchor_encrypted is None and not alone
    ):  # older voiceprints: themselves are the anchor
        profile.anchor_encrypted = profile.embedding_encrypted
    profile.learned_encrypted = crypto.encrypt_vector(learned_sum, owner, settings)
    profile.learned_weight += weight
    profile.learned_max_weight = max(profile.learned_max_weight, weight)
    new = (
        normalise(learned_sum)
        if alone
        else combine(
            anchor, learned_sum, profile.learned_weight, profile.learned_max_weight, settings
        )
    )
    profile.embedding_encrypted = crypto.encrypt_vector(new, owner, settings)
    profile.samples += 1
    return new


def set_anchor(profile: VoiceProfile, anchor: Sequence[float], settings: Settings) -> None:
    """A new anchor (another device added): the voiceprint is mixed again."""
    owner = profile.user_id
    profile.anchor_encrypted = crypto.encrypt_vector(normalise(anchor), owner, settings)
    learned = (
        crypto.decrypt_vector(profile.learned_encrypted, owner, settings)
        if profile.learned_encrypted is not None
        else None
    )
    new = combine(anchor, learned, profile.learned_weight, profile.learned_max_weight, settings)
    profile.embedding_encrypted = crypto.encrypt_vector(new, owner, settings)


def start_afresh(db: Session, profile: VoiceProfile) -> None:
    """A re-recording replaces the voiceprint: what it learned and its versions go."""
    profile.learned_encrypted = None
    profile.learned_weight = profile.learned_max_weight = 0.0
    profile.anchor_encrypted = profile.embedding_encrypted
    for row in db.scalars(
        select(VoiceProfileUpdate).where(VoiceProfileUpdate.user_id == profile.user_id)
    ):
        db.delete(row)
    for row in db.scalars(
        select(VoiceProfileVersion).where(VoiceProfileVersion.user_id == profile.user_id)
    ):
        db.delete(row)
    db.flush()


def record_version(
    db: Session,
    profile: VoiceProfile,
    change: VoiceChange,
    actor_id: uuid.UUID | None = None,
    *,
    restored_version: int | None = None,
    first: bool = False,
) -> VoiceProfileVersion:
    """The profile's state as a new version (`first`: a new voiceprint, version 1)."""
    if not first:
        profile.version = (profile.version or 1) + 1
    else:
        profile.version = 1
    db.flush()  # the profile row exists before its version refers to it
    row = VoiceProfileVersion(
        user_id=profile.user_id,
        version=profile.version,
        change=change.value,
        embedding_encrypted=profile.embedding_encrypted,
        anchor_encrypted=profile.anchor_encrypted,
        learned_encrypted=profile.learned_encrypted,
        learned_weight=profile.learned_weight or 0.0,
        learned_max_weight=profile.learned_max_weight or 0.0,
        model=profile.model,
        dimension=profile.dimension,
        samples=profile.samples,
        recordings=profile.recordings,
        enrolled_seconds=profile.enrolled_seconds,
        restored_version=restored_version,
        actor_id=actor_id,
    )
    db.add(row)
    db.flush()
    return row


class NoSuchVersion(LookupError):
    pass


def rollback(
    db: Session, profile: VoiceProfile, version: int, actor_id: uuid.UUID | None
) -> VoiceProfileVersion:
    """Go back to an earlier version: its state becomes a new, current version."""
    old = db.scalars(
        select(VoiceProfileVersion).where(
            VoiceProfileVersion.user_id == profile.user_id,
            VoiceProfileVersion.version == version,
        )
    ).first()
    if old is None or version == profile.version or old.model != profile.model:
        raise NoSuchVersion(version)
    profile.embedding_encrypted = old.embedding_encrypted
    profile.anchor_encrypted = old.anchor_encrypted
    profile.learned_encrypted = old.learned_encrypted
    profile.learned_weight, profile.learned_max_weight = old.learned_weight, old.learned_max_weight
    profile.model, profile.dimension = old.model, old.dimension
    profile.samples, profile.recordings = old.samples, old.recordings
    profile.enrolled_seconds = old.enrolled_seconds
    return record_version(db, profile, VoiceChange.ROLLED_BACK, actor_id, restored_version=version)

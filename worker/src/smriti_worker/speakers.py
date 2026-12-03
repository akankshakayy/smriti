"""Speaker identification stages (plans 10.12-10.14). On premises only: audio and
voiceprints never leave Eko's machines, and no voiceprint is ever made for someone
who did not enroll.

- identify_speakers (queued by `diarize`, and again when attendees change or someone
  enrolls): for each diarized speaker, ALL of that speaker's speech (up to
  SPEAKER_MATCH_MAX_SECONDS) is embedded and compared with the voiceprints of the
  meeting's ENROLLED ATTENDEES only. The best match at or above
  SPEAKER_MATCH_THRESHOLD becomes a pending suggestion with its score; otherwise the
  speaker stays "unknown". The online mic ("Me"), speakers already named or marked
  unknown, and a person already rejected for that speaker are skipped. A new run
  replaces the open suggestions. Speaker embeddings live only in memory.
- enroll_voice: an enrollment recording (free speech, decrypted from Storage) is
  checked (speech seconds, loudness, clipping, background noise: `voiceprint.judge`)
  and, if accepted, becomes the person's voiceprint (encrypted), made from its
  detected speech only; the recording is deleted either way. The quality verdict and
  its numbers are kept on the enrollment, an event is recorded, and the admins of the
  person's organization are notified of a new enrollment or re-recording. An optional second
  recording on another device is averaged into it (weighted by speech seconds).
- learn_voice: a person confirmed that a speaker is an enrolled user: that speaker's
  speech in this meeting refines the voiceprint (running average). Once per meeting
  and speaker; skipped if the name was changed since.
"""

import json
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.recordings.parts import current_audio
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.enrollment_admin import notify_enrollment, record_event
from smriti_backend.speaker_id.labels import effective_labels
from smriti_backend.speaker_id.matching import candidates, threshold_for
from smriti_backend.speaker_id.models import (
    EnrollmentKind,
    EnrollmentStatus,
    MeetingAttendee,
    SpeakerEdit,
    SpeakerEditKind,
    SpeakerSuggestion,
    SuggestionStatus,
    VoiceEnrollment,
    VoiceEventKind,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceQuality,
)
from smriti_backend.storage import Storage
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.voiceprint import (
    Spans,
    VoiceprintExtractor,
    average,
    cosine,
    decode,
    judge,
    measure,
    speech_spans,
    take,
)

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

MIC_LABEL = "Me"
MATCH_STAGE = "identify_speakers"
# After enrolling, suggestions are refreshed in this many of the person's latest meetings.
REMATCH_AFTER_ENROLL = 10


class SpeakerAudio:
    """The current version's lines and each track's audio, decoded once."""

    def __init__(self, db: Session, storage: Storage, conversation_id: uuid.UUID) -> None:
        self._storage = storage
        # The joined timeline of a recording continued later (10.22).
        self.tracks = {s: a.storage_key for s, a in current_audio(db, conversation_id).items()}
        self._pcm: dict[TrackSource, np.ndarray] = {}

    def pcm(self, source: TrackSource) -> "np.ndarray | None":
        if source not in self._pcm:
            key = self.tracks.get(source)
            if key is None:
                return None
            with self._storage.open(key) as f:
                self._pcm[source] = decode(f)
        return self._pcm[source]

    def speech(
        self, lines: Sequence[TranscriptSegment], max_seconds: float
    ) -> tuple["np.ndarray | None", float]:
        """The lines' audio joined (longest lines first, up to max_seconds)."""
        import numpy as np

        parts = []
        total = 0
        limit = int(max_seconds * SAMPLE_RATE)
        for line in sorted(lines, key=lambda s: s.end_ms - s.start_ms, reverse=True):
            if line.source is None or total >= limit:
                continue
            pcm = self.pcm(line.source)
            if pcm is None:
                continue
            part = pcm[line.start_ms * SAMPLE_RATE // 1000 : line.end_ms * SAMPLE_RATE // 1000]
            part = part[: limit - total]
            parts.append(part)
            total += len(part)
        if not parts:
            return None, 0.0
        return np.concatenate(parts), total / SAMPLE_RATE


def _current(db: Session, conversation_id: uuid.UUID) -> Transcript | None:
    return db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()


def precomputed_matches(storage: Storage, diarization_key: str | None) -> dict | None:
    """Speaker scores a remote provider's result brought (by label), or None."""
    if not diarization_key or not storage.exists(diarization_key):
        return None
    with storage.open(diarization_key) as f:
        return json.loads(f.read()).get("speaker_matches")


def suggestions_from_scores(
    given: dict,
    wanted: Sequence[str],
    rejected: set[tuple[str, uuid.UUID]],
    settings: Settings,
    threshold: float | None = None,
) -> list[tuple[str, uuid.UUID, float, float]]:
    """The same rule as from audio: the best enrolled attendee not rejected for the
    label, at or above the threshold, with enough speech."""
    found = []
    labels = given.get("labels") or {}
    for label in wanted:
        entry = labels.get(label)
        if not entry or float(entry.get("seconds") or 0) < settings.speaker_match_min_seconds:
            continue
        scores = [
            (float(s["score"]), uuid.UUID(s["user_id"]))
            for s in entry.get("scores") or []
            if (label, uuid.UUID(s["user_id"])) not in rejected
        ]
        if not scores:
            continue
        score, user = max(scores)
        if score >= (settings.speaker_match_threshold if threshold is None else threshold):
            found.append((label, user, score, float(entry.get("seconds") or 0)))
    return found


def identify_speakers(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: VoiceprintExtractor,
) -> int:
    """Suggestions for this meeting's speakers; returns how many were made."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        base = _current(db, conversation_id)
        if conversation is None or base is None or base.kind != TranscriptKind.DIARIZED:
            return 0
        segments = list(
            db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
        )
        labels = effective_labels(db, segments)
        named = set(
            db.scalars(
                select(SpeakerName.speaker_label).where(
                    SpeakerName.conversation_id == conversation_id
                )
            )
        )
        last_edit: dict[str, SpeakerEditKind] = {}
        for label, kind in db.execute(
            select(SpeakerEdit.speaker_label, SpeakerEdit.kind)
            .where(SpeakerEdit.conversation_id == conversation_id)
            .order_by(SpeakerEdit.created_at)
        ):
            last_edit[label] = kind
        rejected = {
            (s.speaker_label, s.user_id)
            for s in db.scalars(
                select(SpeakerSuggestion).where(
                    SpeakerSuggestion.conversation_id == conversation_id,
                    SpeakerSuggestion.status == SuggestionStatus.REJECTED,
                )
            )
        }
        # Only people who enrolled (rule: consent): the meeting's attendees, or with
        # no attendees besides the owner everyone enrolled in its organization (10.30).
        people, scope = candidates(db, conversation_id)
        enrolled = list(
            db.execute(
                select(VoiceProfile.user_id, VoiceProfile.embedding_encrypted).where(
                    VoiceProfile.user_id.in_(people)
                )
            )
        )
        threshold = threshold_for(scope, settings)
        wanted = sorted(
            {
                lb
                for lb in labels.values()
                if lb
                and lb != MIC_LABEL  # the person recording, never matched
                and lb not in named
                and last_edit.get(lb) != SpeakerEditKind.UNKNOWN
            }
        )
        audio = SpeakerAudio(db, storage, conversation_id)
        transcript_id = base.id
        base_output_key = base.raw_output_key
    voices: dict[uuid.UUID, list[float]] = {}
    found: list[tuple[str, uuid.UUID, float, float]] = []
    model_name = extractor.model_name
    given = precomputed_matches(storage, base_output_key)
    if given is not None and sorted(given.get("attendees") or []) == sorted(
        str(user_id) for user_id, _ in enrolled
    ):
        # The Indic worker embedded each speaker and the app scored them against the
        # same enrolled attendees when the result arrived (10.17): no audio needed.
        model_name = str(given.get("model") or model_name)
        found = suggestions_from_scores(given, wanted, rejected, settings, threshold)
        voices = {user_id: [] for user_id, _ in enrolled}
    elif enrolled and crypto.enabled(settings):
        voices = {
            user_id: crypto.decrypt_vector(blob, user_id, settings) for user_id, blob in enrolled
        }
    for label in wanted if voices and given is None else []:
        lines = [s for s in segments if labels[s.id] == label]
        pcm, seconds = audio.speech(lines, settings.speaker_match_max_seconds)
        if pcm is None or seconds < settings.speaker_match_min_seconds:
            continue  # too little speech: unknown
        voice = extractor.embed(pcm)
        if voice is None:
            continue
        scores = [
            (cosine(voice, print_), user)
            for user, print_ in voices.items()
            if (label, user) not in rejected
        ]
        if not scores:
            continue
        score, user = max(scores)
        if score >= threshold:
            found.append((label, user, score, seconds))
    with sessions.begin() as db:
        for old in db.scalars(
            select(SpeakerSuggestion).where(
                SpeakerSuggestion.conversation_id == conversation_id,
                SpeakerSuggestion.status == SuggestionStatus.PENDING,
            )
        ):
            old.status = SuggestionStatus.SUPERSEDED
        for label, user, score, seconds in found:
            db.add(
                SpeakerSuggestion(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    speaker_label=label,
                    user_id=user,
                    score=score,
                    threshold=threshold,
                    seconds=round(seconds, 1),
                    model=model_name,
                    status=SuggestionStatus.PENDING,
                )
            )
        record(
            db,
            actor_id=None,
            action=AuditAction.CREATE,
            resource_type="speaker_suggestions",
            resource_id=conversation_id,
            details={
                "speakers": len(wanted),
                "enrolled_attendees": len(voices),
                "scope": scope,
                "suggested": len(found),
                "threshold": threshold,
            },
        )
    logger.info(
        "conversation %s: %d of %d speakers suggested (compared with %d enrolled, %s, "
        "threshold %.2f)",
        conversation_id, len(found), len(wanted), len(voices), scope, threshold,
    )  # fmt: skip
    return len(found)


def enroll_voice(
    enrollment_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: VoiceprintExtractor,
    queue: object | None = None,
    detect: "Callable[[np.ndarray], Spans]" = speech_spans,
) -> EnrollmentStatus:
    with sessions() as db:
        row = db.get(VoiceEnrollment, enrollment_id)
        if row is None or row.status != EnrollmentStatus.PENDING or not row.storage_key:
            return row.status if row else EnrollmentStatus.FAILED
        user_id, key = row.user_id, row.storage_key
        consent_version, consent_at = row.consent_version, row.consent_at
        adding = row.kind == EnrollmentKind.ADD.value
    error: str | None = None
    vector: list[float] | None = None
    seconds = 0.0
    quality = VoiceQuality.UNREADABLE.value
    metrics: dict[str, float | None] | None = None
    try:
        with storage.open(key) as f:
            pcm = decode(crypto.decrypt(f.read(), user_id, settings))
        pcm = pcm[: int(settings.voice_enroll_max_seconds * SAMPLE_RATE)]
        spans = detect(pcm)
        metrics = measure(pcm, spans)
        seconds = float(metrics["speech_seconds"] or 0)
        quality, error = judge(metrics, settings)
        if error is None:
            vector = extractor.embed(take(pcm, spans))
            if vector is None:
                quality, error = (
                    VoiceQuality.UNREADABLE.value,
                    "No voice was heard in the recording.",
                )
    except Exception as exc:  # noqa: BLE001 - recorded for the person, then re-raised below
        if isinstance(exc, crypto.VoiceprintsDisabled):
            raise
        error = f"The recording could not be read ({type(exc).__name__}). Please record again."
    with sessions.begin() as db:
        row = db.get(VoiceEnrollment, enrollment_id)
        if row is None:
            return EnrollmentStatus.FAILED
        profile = db.get(VoiceProfile, user_id) if vector is not None else None
        if vector is not None and adding and profile is None:
            vector, error = None, "Your voiceprint was deleted; make a first recording again."
        if (
            vector is not None
            and adding
            and profile is not None
            and (profile.model != extractor.model_name or profile.dimension != len(vector))
        ):
            vector, error = None, "Your voiceprint was made with another model; record again."
        existed = db.get(VoiceProfile, user_id) is not None
        if vector is not None and adding and profile is not None:
            # Another device: averaged with the voiceprint, weighted by speech seconds.
            old = crypto.decrypt_vector(profile.embedding_encrypted, user_id, settings)
            merged = average([old, vector], [profile.enrolled_seconds, seconds])
            profile.embedding_encrypted = crypto.encrypt_vector(merged, user_id, settings)
            profile.samples += 1
            profile.recordings += 1
            profile.enrolled_seconds += seconds
        elif vector is not None:
            blob = crypto.encrypt_vector(vector, user_id, settings)
            if profile is None:
                db.add(
                    VoiceProfile(
                        user_id=user_id,
                        embedding_encrypted=blob,
                        model=extractor.model_name,
                        dimension=len(vector),
                        samples=1,
                        recordings=1,
                        enrolled_seconds=seconds,
                        consent_version=consent_version,
                        consent_at=consent_at,
                    )
                )
            else:  # re-recorded: the new recording replaces the voiceprint
                profile.embedding_encrypted, profile.model = blob, extractor.model_name
                profile.dimension, profile.samples = len(vector), 1
                profile.enrolled_seconds, profile.recordings = seconds, 1
                profile.consent_version, profile.consent_at = consent_version, consent_at
                for update in db.scalars(
                    select(VoiceProfileUpdate).where(VoiceProfileUpdate.user_id == user_id)
                ):
                    db.delete(update)
        row.status = EnrollmentStatus.DONE if vector is not None else EnrollmentStatus.FAILED
        row.error, row.seconds = error, round(seconds, 1)
        if vector is None and quality == VoiceQuality.ACCEPTED.value:
            quality = VoiceQuality.UNREADABLE.value  # accepted, but no voiceprint came of it
        row.quality, row.quality_metrics = quality, metrics
        if vector is None:
            event = VoiceEventKind.NEEDS_RE_RECORDING
        elif adding:
            event = VoiceEventKind.DEVICE_ADDED
        else:
            event = VoiceEventKind.RE_RECORDED if existed else VoiceEventKind.ENROLLED
        record_event(db, user_id, event, quality=quality)
        if vector is not None:
            person = db.get(User, user_id)
            if person is not None:
                notify_enrollment(db, person, event, quality)
        row.storage_key, row.finished_at = None, datetime.now(UTC)
        record(
            db,
            actor_id=None,
            action=AuditAction.CREATE if vector is not None else AuditAction.EDIT,
            resource_type="voice_profile",
            resource_id=user_id,
            details={
                "enrollment_id": str(enrollment_id),
                "status": row.status.value,
                "kind": row.kind,
                "speech_seconds": round(seconds, 1),
                "quality": quality,
                "recording_deleted": True,
            },
        )
        if vector is not None and queue is not None:
            meetings = db.scalars(
                select(MeetingAttendee.conversation_id)
                .where(MeetingAttendee.user_id == user_id)
                .order_by(MeetingAttendee.created_at.desc())
                .limit(REMATCH_AFTER_ENROLL)
            ).all()
            for cid in meetings:
                queue.enqueue(MATCH_STAGE, {"conversation_id": str(cid)}, session=db)  # type: ignore[attr-defined]
        status = row.status
    storage.delete(key)  # the recording is never kept
    return status


def learn_voice(
    conversation_id: uuid.UUID,
    label: str,
    user_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: VoiceprintExtractor,
) -> bool:
    """Refine an ENROLLED person's voiceprint from a meeting where people confirmed
    they were `label`. Returns whether it was updated."""
    with sessions() as db:
        profile = db.get(VoiceProfile, user_id)
        named = db.get(SpeakerName, (conversation_id, label))
        if profile is None or named is None or named.user_id != user_id:
            return False  # not enrolled (never create one), or the name changed since
        done = db.scalars(
            select(VoiceProfileUpdate).where(
                VoiceProfileUpdate.user_id == user_id,
                VoiceProfileUpdate.conversation_id == conversation_id,
                VoiceProfileUpdate.speaker_label == label,
            )
        ).first()
        base = _current(db, conversation_id)
        if done is not None or base is None:
            return False
        segments = list(
            db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
        )
        labels = effective_labels(db, segments)
        lines = [s for s in segments if labels[s.id] == label]
        audio = SpeakerAudio(db, storage, conversation_id)
    pcm, seconds = audio.speech(lines, settings.speaker_match_max_seconds)
    if pcm is None or seconds < settings.speaker_match_min_seconds:
        return False
    voice = extractor.embed(pcm)
    if voice is None:
        return False
    with sessions.begin() as db:
        profile = db.get(VoiceProfile, user_id, with_for_update=True)
        if profile is None:
            return False  # deleted meanwhile
        old = crypto.decrypt_vector(profile.embedding_encrypted, user_id, settings)
        new = average([old, voice], [float(profile.samples), 1.0])
        profile.embedding_encrypted = crypto.encrypt_vector(new, user_id, settings)
        profile.samples += 1
        db.add(
            VoiceProfileUpdate(
                user_id=user_id,
                conversation_id=conversation_id,
                speaker_label=label,
                seconds=round(seconds, 1),
            )
        )
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type="voice_profile",
            resource_id=user_id,
            details={
                "learned_from": str(conversation_id),
                "seconds": round(seconds, 1),
                "samples": profile.samples,
            },
        )
    return True

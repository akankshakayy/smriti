"""Speaker identification stages (plans 10.12-10.14). On premises only: audio and
voiceprints never leave Eko's machines, and no voiceprint is ever made for someone
who did not enroll.

- identify_speakers (queued by `diarize`, and again when attendees change or someone
  enrolls): each diarized speaker's CLEAN speech (no low-audio lines, no lines
  overlapping another speaker on the same track) is embedded, all of it (up to
  SPEAKER_MATCH_MAX_SECONDS) and in sub-segments, and compared with the voiceprints of
  the meeting's ENROLLED ATTENDEES only. A name is suggested only when clear
  (`speaker_id.decision`, 10.36: threshold, margin over the second best, enough clean
  speech, consistent sub-segments); otherwise the speaker stays "unknown" with the
  reason. Every speaker looked at gets a `speaker_match_results` row. The online mic
  ("Me"), speakers already named or marked unknown, and a person already rejected for
  that speaker are skipped. A new run replaces the open suggestions. Speaker
  embeddings live only in memory. Always from the meeting's audio (the Indic worker's
  per-speaker scores cannot leave out faint or overlapping lines).
- enroll_voice: an enrollment recording (free speech, decrypted from Storage) is
  checked (speech seconds, loudness, clipping, background noise: `voiceprint.judge`)
  and, if accepted, becomes the person's voiceprint (encrypted), made from its
  detected speech only; the recording is deleted either way. The quality verdict and
  its numbers are kept on the enrollment, an event is recorded, and the admins of the
  person's organization are notified of a new enrollment or re-recording. An optional second
  recording on another device is averaged into it (weighted by speech seconds).
- learn_voice: a person (owner or editor) confirmed that a speaker is an enrolled
  user: that speaker's CLEAN speech in this meeting refines the voiceprint, weighted
  so one meeting cannot dominate, with the enrollment as the anchor; speech far from
  the voiceprint is left out (10.38). Every change is a new voiceprint version (rollback
  by the person). Once per meeting and speaker; skipped if the name was changed since.
"""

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
from smriti_backend.conversations.clarity import UnclearReason, unclear_lines
from smriti_backend.conversations.levels import levels_for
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
from smriti_backend.speaker_id import crypto, learning
from smriti_backend.speaker_id.confirm import ask_owner
from smriti_backend.speaker_id.decision import (
    Decision,
    Outcome,
    Reason,
    Rules,
    Speech,
    decide,
    overlapping,
    sort_speech,
    too_little,
)
from smriti_backend.speaker_id.enrollment_admin import notify_enrollment, record_event
from smriti_backend.speaker_id.labels import effective_labels, naming_states
from smriti_backend.speaker_id.matching import ATTENDEES, candidates, print_column, rules_for
from smriti_backend.speaker_id.models import (
    EnrollmentKind,
    EnrollmentStatus,
    LearnSkip,
    MeetingAttendee,
    SpeakerEditKind,
    SpeakerMatchResult,
    SpeakerSuggestion,
    SuggestionStatus,
    VoiceChange,
    VoiceEnrollment,
    VoiceEventKind,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceQuality,
)
from smriti_backend.speaker_versions.promotion import joint_default
from smriti_backend.storage import Storage
from smriti_worker import score_norm
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.loudness import level_dbfs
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

    def pieces(
        self, lines: Sequence[TranscriptSegment], piece_seconds: float, max_pieces: int
    ) -> list[tuple["np.ndarray", float]]:
        """The lines' speech in time order, cut into sub-segments of `piece_seconds`
        (a shorter tail is dropped unless it is at least half a piece), at most
        `max_pieces`, spread evenly over the speech (10.36)."""
        import numpy as np

        parts = []
        for line in sorted(lines, key=lambda s: s.start_ms):
            pcm = self.pcm(line.source) if line.source is not None else None
            if pcm is not None:
                parts.append(
                    pcm[line.start_ms * SAMPLE_RATE // 1000 : line.end_ms * SAMPLE_RATE // 1000]
                )
        if not parts:
            return []
        joined = np.concatenate(parts)
        size = max(1, int(piece_seconds * SAMPLE_RATE))
        cuts = [joined[i : i + size] for i in range(0, len(joined), size)]
        cuts = [c for c in cuts if len(c) >= size // 2]
        if len(cuts) > max_pieces:
            step = len(cuts) / max_pieces
            cuts = [cuts[int(i * step)] for i in range(max_pieces)]
        return [(c, len(c) / SAMPLE_RATE) for c in cuts]


def _current(db: Session, conversation_id: uuid.UUID) -> Transcript | None:
    return db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()


def _speaker_lines(
    db: Session, conversation_id: uuid.UUID
) -> tuple[Transcript | None, list[TranscriptSegment], dict[uuid.UUID, str | None]]:
    base = _current(db, conversation_id)
    if base is None:
        return None, [], {}
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
    )
    return base, segments, effective_labels(db, segments)


def clean_speech_by_label(
    db: Session,
    segments: Sequence[TranscriptSegment],
    labels: dict[uuid.UUID, str | None],
    audio: "SpeakerAudio",
    settings: Settings,
) -> dict[str, Speech]:
    """Each speaker's lines sorted into clean speech and what was left out (10.36):
    low-audio lines (stored levels, else measured here), lines overlapping another
    speaker on the same track, lines the recognizer was unsure of (10.37)."""
    stored = levels_for(db, [s.id for s in segments])
    per_ms = SAMPLE_RATE // 1000

    def level_of(line: TranscriptSegment) -> float | None:
        if line.id in stored:
            return stored[line.id]
        pcm = audio.pcm(line.source) if line.source is not None else None
        if pcm is None:
            return None
        return level_dbfs(pcm[line.start_ms * per_ms : line.end_ms * per_ms])

    overlaps = overlapping(segments, labels, lambda s: s.source)
    # Lines the recognizer was unsure of (10.37); low-audio ones count as faint above.
    unsure = {
        line_id
        for line_id, why in unclear_lines(db, segments, settings).items()
        if why == UnclearReason.LOW_CONFIDENCE
    }
    by_label: dict[str, list[TranscriptSegment]] = {}
    for s in segments:
        if labels.get(s.id):
            by_label.setdefault(labels[s.id], []).append(s)  # type: ignore[index]
    return {
        label: sort_speech(
            lines,
            overlaps=overlaps,
            level_of=level_of,
            low_audio_dbfs=settings.low_audio_dbfs,
            unclear=unsure,
        )
        for label, lines in by_label.items()
    }


def _scores(voice: list[float] | None, voices: dict[uuid.UUID, list[float]]) -> dict:
    if voice is None:
        return {}
    return {user: cosine(voice, print_) for user, print_ in voices.items()}


def joint_decisions(
    decisions: dict[str, tuple[Decision, Speech]],
    scored: dict[str, tuple[dict, list]],
    rules: Rules,
) -> dict[str, tuple[Decision, Speech]]:
    """10.66, once joint naming is the production default: the speakers that had enough
    clean speech are named together (one person per speaker, unknown allowed). The
    current speakers are people's own labels, so nothing is split or merged here."""
    from smriti_backend.speaker_id.joint import PieceScore, Voice, decide_meeting

    voices = []
    for label, (whole, pieces) in scored.items():
        parts, at = [], 0
        for seconds, piece in pieces:
            parts.append(PieceScore("piece", at, at + int(seconds * 1000), piece))
            at += int(seconds * 1000)
        voices.append(Voice(label, [], parts, whole=dict(whole)))
    _, named, _ = decide_meeting(voices, rules, separate=False)
    out = dict(decisions)
    for n in named:
        heard = decisions[n.label][1]
        out[n.label] = (
            Decision(
                Outcome.SUGGESTED if n.user else Outcome.UNKNOWN,
                None if n.user else Reason(n.reason or "not_enrolled"),
                best_user=n.best_user,
                best_score=n.best_score,
                second_user=n.second_user,
                second_score=n.second_score,
                consistency=n.consistency,
                threshold=n.threshold,
                margin=n.margin,
            ),
            heard,
        )
    return out


# Marked unknown, a person with no voiceprint (10.43), or two people mixed (10.74).
NEVER_MATCHED = (
    SpeakerEditKind.UNKNOWN,
    SpeakerEditKind.NOT_ENROLLED,
    SpeakerEditKind.MIXED,
)


def identify_speakers(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: VoiceprintExtractor,
) -> int:
    """Suggestions for this meeting's speakers, only when clear (10.36); every speaker
    looked at gets a `speaker_match_results` row (suggested, or unknown with the
    reason). Returns how many were suggested."""
    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        base, segments, labels = _speaker_lines(db, conversation_id)
        if conversation is None or base is None or base.kind != TranscriptKind.DIARIZED:
            return 0
        named = set(
            db.scalars(
                select(SpeakerName.speaker_label).where(
                    SpeakerName.conversation_id == conversation_id
                )
            )
        )
        # Marked unknown, or a person with no voiceprint (10.43): not matched again.
        last_edit = naming_states(db, base.id)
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
                select(VoiceProfile.user_id, print_column(settings)).where(
                    VoiceProfile.user_id.in_(people),
                    VoiceProfile.model == extractor.model_name,
                )
            )
        )
        rules = rules_for(db, conversation_id, scope, settings)
        wanted = sorted(
            {
                lb
                for lb in labels.values()
                if lb
                and lb != MIC_LABEL  # the person recording, never matched
                and lb not in named
                and last_edit.get(lb) not in NEVER_MATCHED
            }
        )
        audio = SpeakerAudio(db, storage, conversation_id)
        speech = clean_speech_by_label(db, segments, labels, audio, settings)
        transcript_id = base.id
        cohort: list = []
        if settings.speaker_match_score_norm == "asnorm" and enrolled and wanted:
            # 10.45: other meetings' not-enrolled voices, in memory for this run only.
            cohort = score_norm.meeting_cohort(db, storage, settings, conversation, extractor.embed)
    voices: dict[uuid.UUID, list[float]] = {}
    if enrolled and crypto.enabled(settings):
        voices = {
            user_id: crypto.decrypt_vector(blob, user_id, settings) for user_id, blob in enrolled
        }
    score = _scores
    norm = "none"
    if settings.speaker_match_score_norm == "asnorm" and voices:
        import numpy as np

        public = score_norm.public_cohort(settings, extractor.model_name)
        parts = ([public] if public is not None else []) + ([np.stack(cohort)] if cohort else [])
        if parts:
            normalizer = score_norm.Normalizer(
                voices, np.vstack(parts), settings.speaker_match_norm_top_k
            )
            score = normalizer.scores
            rules = score_norm.normalized_rules(rules, settings)
            norm = f"asnorm:{sum(len(p) for p in parts)}"
        else:
            logger.warning("no voice cohort yet (run the voice eval): plain scores")
        del cohort  # never kept
    decisions: dict[str, tuple[Decision, Speech]] = {}
    scored: dict[str, tuple[dict, list]] = {}  # 10.66: label -> (whole, pieces) scores
    for label in wanted:
        heard = speech.get(label) or Speech()
        mine = {u: v for u, v in voices.items() if (label, u) not in rejected}
        if not mine or too_little(heard, rules) is not None:
            decisions[label] = (decide(mine and {u: 0.0 for u in mine}, [], heard, rules), heard)
            continue
        pcm, _ = audio.speech(heard.clean, settings.speaker_match_max_seconds)
        whole = score(extractor.embed(pcm) if pcm is not None else None, mine)
        pieces = [
            (seconds, score(extractor.embed(piece), mine))
            for piece, seconds in audio.pieces(
                heard.clean, settings.speaker_match_piece_seconds, settings.speaker_match_max_pieces
            )
        ]
        decisions[label] = (decide(whole, pieces, heard, rules), heard)
        scored[label] = (whole, pieces)
    if scored and conversation is not None:
        with sessions() as db:
            allowed, _ = joint_default(db, conversation.organization_id, settings)
        if allowed:
            decisions = joint_decisions(decisions, scored, rules)
    found = [(lb, d) for lb, (d, _) in decisions.items() if d.outcome == Outcome.SUGGESTED]
    run_id = uuid.uuid4()
    with sessions.begin() as db:
        for old in db.scalars(
            select(SpeakerSuggestion).where(
                SpeakerSuggestion.conversation_id == conversation_id,
                SpeakerSuggestion.status == SuggestionStatus.PENDING,
            )
        ):
            old.status = SuggestionStatus.SUPERSEDED
        for label, (d, heard) in decisions.items():
            db.add(
                SpeakerMatchResult(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    run_id=run_id,
                    speaker_label=label,
                    outcome=d.outcome.value,
                    reason=d.reason.value if d.reason else None,
                    best_user_id=d.best_user,
                    best_score=d.best_score,
                    second_user_id=d.second_user,
                    second_score=d.second_score,
                    threshold=d.threshold if d.threshold is not None else rules.threshold,
                    margin=d.margin if d.margin is not None else rules.margin,
                    consistency=d.consistency,
                    total_seconds=round(heard.total_seconds, 1),
                    clean_seconds=round(heard.clean_seconds, 1),
                    faint_seconds=round(heard.faint_seconds, 1),
                    overlap_seconds=round(heard.overlap_seconds, 1),
                    unclear_seconds=round(heard.unclear_seconds, 1),
                    candidates=len(voices),
                    scope=scope,
                    model=extractor.model_name,
                )
            )
        for label, d in found:
            assert d.best_user is not None and d.best_score is not None
            db.add(
                SpeakerSuggestion(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    speaker_label=label,
                    user_id=d.best_user,
                    score=d.best_score,
                    threshold=d.threshold or rules.threshold,
                    seconds=round(decisions[label][1].clean_seconds, 1),
                    model=extractor.model_name,
                    status=SuggestionStatus.PENDING,
                )
            )
        reasons: dict[str, int] = {}
        for d, _ in decisions.values():
            if d.reason is not None:
                reasons[d.reason.value] = reasons.get(d.reason.value, 0) + 1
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
                "unknown": reasons,
                "threshold": rules.threshold,
                "margin": rules.margin,
                "min_speech": rules.min_speech,
                "score_norm": norm,
            },
        )
        db.flush()
        if (meeting := db.get(Conversation, conversation_id)) is not None:
            ask_owner(db, meeting, transcript_id)  # 10.74: confirm speakers
    logger.info(
        "conversation %s: %d of %d speakers suggested, unknown %s (compared with %d "
        "enrolled, %s, threshold %.2f, margin %.2f)",
        conversation_id, len(found), len(wanted), reasons, len(voices), scope,
        rules.threshold, rules.margin,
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
        # One recording, measured whole; past VOICE_ENROLL_MAX_SECONDS trimmed, never split.
        received = len(pcm) / SAMPLE_RATE
        pcm = pcm[: int(settings.voice_enroll_max_seconds * SAMPLE_RATE)]
        spans = detect(pcm)
        metrics = measure(pcm, spans)
        metrics["recording_seconds"] = round(received, 1)
        metrics["used_seconds"] = round(len(pcm) / SAMPLE_RATE, 1)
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
            # Another device: averaged into the enrollment anchor by speech seconds;
            # what meetings taught is kept (10.38).
            if learning.meetings_only(profile):  # 10.73: the first recording in it
                merged = vector
            else:
                old = learning.anchor_of(profile, settings)
                merged = average([old, vector], [profile.enrolled_seconds, seconds])
            learning.set_anchor(profile, merged, settings)
            profile.samples += 1
            profile.recordings += 1
            profile.enrolled_seconds += seconds
            learning.record_version(db, profile, VoiceChange.DEVICE_ADDED)
        elif vector is not None:
            blob = crypto.encrypt_vector(vector, user_id, settings)
            if profile is None:
                profile = VoiceProfile(
                    user_id=user_id,
                    embedding_encrypted=blob,
                    anchor_encrypted=blob,
                    learned_weight=0.0,
                    learned_max_weight=0.0,
                    model=extractor.model_name,
                    dimension=len(vector),
                    samples=1,
                    recordings=1,
                    enrolled_seconds=seconds,
                    consent_version=consent_version,
                    consent_at=consent_at,
                )
                db.add(profile)
                learning.record_version(db, profile, VoiceChange.ENROLLED, first=True)
            else:  # re-recorded: the new recording replaces the voiceprint and its history
                profile.embedding_encrypted, profile.model = blob, extractor.model_name
                profile.dimension, profile.samples = len(vector), 1
                profile.enrolled_seconds, profile.recordings = seconds, 1
                profile.consent_version, profile.consent_at = consent_version, consent_at
                learning.start_afresh(db, profile)
                learning.record_version(db, profile, VoiceChange.RE_RECORDED)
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


def _skip(
    db: Session,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    label: str,
    seconds: float,
    reason: LearnSkip,
    taught_by: uuid.UUID | None,
    score: float | None = None,
    *,
    model: str,
) -> None:
    db.add(
        VoiceProfileUpdate(
            model=model,
            user_id=user_id,
            conversation_id=conversation_id,
            speaker_label=label,
            seconds=round(seconds, 1),
            applied=False,
            reason=reason.value,
            score=round(score, 4) if score is not None else None,
            taught_by=taught_by,
        )
    )
    record(
        db,
        actor_id=None,
        action=AuditAction.READ,
        resource_type="voice_profile",
        resource_id=user_id,
        details={
            "learned_from": str(conversation_id),
            "applied": False,
            "reason": reason.value,
            "clean_seconds": round(seconds, 1),
            "score": round(score, 4) if score is not None else None,
            "taught_by": str(taught_by) if taught_by else None,
        },
    )


KEY_LABEL = "answer key"  # how learning from an answer key is written down (10.56)
MAX_HELD_OUT = 12  # held-out pieces per speaker


def _held_out_ok(
    prints: dict[uuid.UUID, list[float]],
    changed: dict[uuid.UUID, list[float]],
    trials: list[tuple[str, list[float]]],
    settings: Settings,
    threshold: float,
) -> tuple[bool, dict, dict]:
    """Would the changed voiceprints name more held-out speech wrongly? (10.73; the
    same rule as learning from an answer key.)"""
    from smriti_worker.key_eval import not_worse, rates

    def measure_with(voices: dict[uuid.UUID, list[float]]) -> dict:
        scored = [(p, {u: cosine(v, x) for u, x in voices.items()}) for p, v in trials]
        return rates(scored, threshold, settings.speaker_match_margin)

    before, after = measure_with(prints), measure_with({**prints, **changed})
    return not_worse(before, after), before, after


def learn_voice(
    conversation_id: uuid.UUID,
    label: str,
    user_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: VoiceprintExtractor,
    taught_by: uuid.UUID | None = None,
) -> bool:
    """Refine an ENROLLED person's voiceprint from a meeting where people confirmed
    they were `label` (10.38): only its clean speech counts (no low-audio, overlapping
    or unclear lines; at least SPEAKER_MATCH_MIN_SPEECH), weighted by its seconds up
    to VOICE_LEARN_SECONDS_CAP, with the enrollment as the anchor
    (`speaker_id.learning`); speech far from the voiceprint (below
    VOICE_LEARN_MIN_SCORE) is not learned from.

    Held-out check (10.73): the voiceprint made from the first half of that speech is
    tried on the second half, and on the second half of everyone else decided in this
    meeting; if wrong names rise there, nothing is learned.

    A voiceprint of another voice model cannot be compared: the first confirmed speech
    (at least twice the minimum) makes a new one, with the old one kept as an earlier
    version. Every change is a new voiceprint version. Once per meeting, speaker and
    voice model (a skip counts); not when the meeting's answer key already taught this
    person. Returns whether it learned."""
    import numpy as np

    model = extractor.model_name
    with sessions() as db:
        profile = db.get(VoiceProfile, user_id)
        named = db.get(SpeakerName, (conversation_id, label))
        conversation = db.get(Conversation, conversation_id)
        if profile is None or conversation is None or named is None or named.user_id != user_id:
            return False  # not enrolled (never create one), or the name changed since
        done = [
            u
            for u in db.scalars(
                select(VoiceProfileUpdate).where(
                    VoiceProfileUpdate.user_id == user_id,
                    VoiceProfileUpdate.conversation_id == conversation_id,
                    VoiceProfileUpdate.model == model,
                )
            )
            if u.speaker_label == label or (u.applied and u.speaker_label.startswith(KEY_LABEL))
        ]
        base, segments, labels = _speaker_lines(db, conversation_id)
        if done or base is None:
            return False
        audio = SpeakerAudio(db, storage, conversation_id)
        speech = clean_speech_by_label(db, segments, labels, audio, settings)
        heard = speech.get(label) or Speech()
        fresh = profile.model != model
        # Everyone decided in this meeting: a user, or someone without a voiceprint.
        truth: dict[str, str] = {
            lb: "n:"
            for lb, kind in naming_states(db, base.id).items()
            if kind == SpeakerEditKind.NOT_ENROLLED
        }
        for n in db.scalars(
            select(SpeakerName).where(SpeakerName.conversation_id == conversation_id)
        ):
            truth[n.speaker_label] = f"u:{n.user_id}" if n.user_id else "n:"
        prints = {
            user: crypto.decrypt_vector(blob, user, settings)
            for user, blob in db.execute(
                select(VoiceProfile.user_id, print_column(settings))
                .join(User, User.id == VoiceProfile.user_id)
                .where(
                    VoiceProfile.organization_id == conversation.organization_id,
                    User.is_active.is_(True),
                    VoiceProfile.model == model,
                )
            )
        }
        threshold = rules_for(db, conversation_id, ATTENDEES, settings).threshold
    seconds = heard.clean_seconds
    needed = settings.speaker_match_min_speech * (2 if fresh else 1)
    reason: LearnSkip | None = None
    voice: list[float] | None = None
    first: list[float] | None = None
    own: list[list[float]] = []
    trials: list[tuple[str, list[float]]] = []
    if seconds < needed:
        reason = LearnSkip.NOT_ENOUGH_SPEECH
    else:
        for lb, who in truth.items():
            other = speech.get(lb) or Speech()
            size = settings.speaker_match_piece_seconds
            if other.clean_seconds >= 40:
                size = max(size, 10.0)
            cuts = [p for p, _ in audio.pieces(other.clean, size, 1000)]
            half = (len(cuts) + 1) // 2
            if lb == label and cuts:
                cap = int(settings.speaker_match_max_seconds * SAMPLE_RATE)
                first = extractor.embed(np.concatenate(cuts[:half])[:cap])
            for cut in cuts[half : half + MAX_HELD_OUT]:
                v = extractor.embed(cut)
                if v is not None:
                    trials.append((who, v))
                    if lb == label:
                        own.append(v)
        pcm, _ = audio.speech(heard.clean, settings.speaker_match_max_seconds)
        voice = extractor.embed(pcm) if pcm is not None else None
        if voice is None or first is None or not own:
            reason = LearnSkip.NOT_ENOUGH_SPEECH
    before_rates: dict = {}
    after_rates: dict = {}
    with sessions.begin() as db:
        profile = db.get(VoiceProfile, user_id, with_for_update=True)
        if profile is None:
            return False  # deleted meanwhile
        if reason is not None or voice is None or first is None:
            _skip(db, user_id, conversation_id, label, seconds,
                  reason or LearnSkip.NOT_ENOUGH_SPEECH, taught_by, model=model)  # fmt: skip
            return False
        weight = learning.meeting_weight(seconds, settings)
        if fresh:  # nothing to compare with: the speech must agree with itself
            score = sum(learning.cosine(first, v) for v in own) / len(own)
            candidate = learning.normalise(first)
        else:
            from smriti_worker.key_eval import candidate_print

            before = crypto.decrypt_vector(profile.embedding_encrypted, user_id, settings)
            score = learning.cosine(before, voice)
            candidate = list(candidate_print(profile, first, weight, settings))
        if score < settings.voice_learn_min_score:
            _skip(db, user_id, conversation_id, label, seconds, LearnSkip.TOO_DIFFERENT,
                  taught_by, score, model=model)  # fmt: skip
            return False
        ok, before_rates, after_rates = _held_out_ok(
            prints, {user_id: candidate}, trials, settings, threshold
        )
        if not ok:
            _skip(db, user_id, conversation_id, label, seconds, LearnSkip.HELD_OUT_WORSE,
                  taught_by, score, model=model)  # fmt: skip
            return False
        if fresh:
            version = learning.rebuild(db, profile, voice, weight, model, settings, taught_by)
        else:
            learning.learn(profile, voice, weight, settings)
            version = learning.record_version(db, profile, VoiceChange.LEARNED, taught_by)
        db.add(
            VoiceProfileUpdate(
                user_id=user_id,
                conversation_id=conversation_id,
                speaker_label=label,
                model=model,
                seconds=round(seconds, 1),
                applied=True,
                weight=round(weight, 1),
                score=round(score, 4),
                version=version.version,
                taught_by=taught_by,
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
                "applied": True,
                "clean_seconds": round(seconds, 1),
                "weight": round(weight, 1),
                "score": round(score, 4),
                "learned_share": round(
                    learning.learned_share(
                        profile.learned_weight, profile.learned_max_weight, settings
                    ),
                    4,
                ),
                "samples": profile.samples,
                "version": version.version,
                "rebuilt": fresh,
                "held_out_before": before_rates,
                "held_out_after": after_rates,
                "taught_by": str(taught_by) if taught_by else None,
            },
        )
    return True

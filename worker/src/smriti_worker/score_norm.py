"""Open-set score normalization for voice matching (plan 10.45), used by
`identify_speakers` when SPEAKER_MATCH_SCORE_NORM=asnorm.

A cosine score says how close a voice is to an enrolled person, but some voices are
close to many people. AS-norm compares the score with how the same voice (and the same
voiceprint) score against a COHORT of other voices: a non-enrolled voice that merely
resembles an enrolled person resembles the cohort too, and its normalized score drops.

The cohort holds no one's stored voiceprint:
- public voices (LibriSpeech, CC BY 4.0), one embedding per public speaker, cached by
  the voice eval (`voice_eval.public_cohort`) in VOICE_EVAL_DIR;
- the speakers people marked "Not enrolled" (or named without a voiceprint) in up to
  SPEAKER_MATCH_COHORT_MEETINGS other recent meetings of the organization, embedded
  from those meetings' audio for this run only, in memory, and never stored or linked.
Without any cohort the run falls back to plain cosine scores (logged).
"""

import logging
import uuid
from collections.abc import Callable

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import Conversation
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.answer_key import Truth, meeting_key
from smriti_backend.speaker_id.decision import Rules
from smriti_backend.speaker_id.models import SpeakerEdit, SpeakerEditKind
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

COHORT_SECONDS = 30.0


def _unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def public_cohort(settings: Settings, model_name: str) -> np.ndarray | None:
    stem = model_name.split(":")[-1]
    path = settings.voice_eval_dir / "cohort" / f"librispeech-{stem}.npy"
    return np.load(path) if path.is_file() else None


def meeting_cohort(
    db: Session,
    storage: Storage,
    settings: Settings,
    conversation: Conversation,
    embed: Callable[[np.ndarray], list[float] | None],
) -> list[np.ndarray]:
    """Not-enrolled speakers of other recent meetings of the organization (memory only)."""
    from smriti_worker.speakers import SpeakerAudio

    if settings.speaker_match_cohort_meetings <= 0:
        return []
    others = db.scalars(
        select(Conversation.id)
        .where(
            Conversation.organization_id == conversation.organization_id,
            Conversation.id != conversation.id,
            Conversation.id.in_(
                select(SpeakerEdit.conversation_id).where(
                    SpeakerEdit.kind == SpeakerEditKind.NOT_ENROLLED
                )
            ),
        )
        .order_by(Conversation.created_at.desc())
        .limit(settings.speaker_match_cohort_meetings)
    ).all()
    out: list[np.ndarray] = []
    for cid in others:
        key = meeting_key(db, cid)
        if key is None:
            continue
        wanted = {e.label for e in key.entries if e.truth == Truth.NOT_ENROLLED}
        if not wanted:
            continue
        audio = SpeakerAudio(db, storage, cid)
        from smriti_backend.conversations.models import TranscriptSegment
        from smriti_backend.speaker_id.labels import effective_labels

        segments = list(
            db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == key.base_id)
            )
        )
        labels = effective_labels(db, segments)
        for label in sorted(wanted):
            lines = [s for s in segments if labels.get(s.id) == label]
            pcm, _ = audio.speech(lines, COHORT_SECONDS)
            v = embed(pcm) if pcm is not None else None
            if v is not None:
                out.append(_unit(np.asarray(v, dtype=np.float64)))
    return out


class Normalizer:
    """AS-norm over the top-k cohort scores of both the voice and the voiceprint."""

    def __init__(self, voices: dict[uuid.UUID, list[float]], cohort: np.ndarray, k: int) -> None:
        self.cohort = cohort
        self.k = min(k, len(cohort))
        self.stats = {u: self._stats(np.asarray(v, dtype=np.float64)) for u, v in voices.items()}
        self.voices = voices

    def _stats(self, v: np.ndarray) -> tuple[float, float]:
        s = np.sort(self.cohort @ _unit(v))[::-1][: self.k]
        return float(s.mean()), float(s.std() or 1e-6)

    def scores(self, voice: list[float] | None, users: dict[uuid.UUID, list[float]]) -> dict:
        if voice is None:
            return {}
        v = _unit(np.asarray(voice, dtype=np.float64))
        mt, st = self._stats(v)
        out = {}
        for u, p in users.items():
            raw = float(v @ _unit(np.asarray(p, dtype=np.float64)))
            me, se = self.stats[u]
            out[u] = 0.5 * ((raw - me) / se + (raw - mt) / st)
        return out


def normalized_rules(rules: Rules, settings: Settings) -> Rules:
    """The bars on the normalized scale (learned per-person bars are on the raw scale and
    do not apply)."""
    t = settings.speaker_match_norm_threshold
    return Rules(
        threshold=t,
        margin=settings.speaker_match_norm_margin,
        min_speech=rules.min_speech,
        piece_min_score=t - 1.0,
        consistency=rules.consistency,
    )

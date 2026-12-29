"""Offline open-set voice matching eval (plans 10.43-10.46). On premises only; numbers
only leave this module (no names, titles, text or embeddings).

Ground truth: the answer key (`speaker_id.answer_key`): every speaker label people
labelled as an enrolled person or as "Not enrolled", in every meeting of the
organization that has any. Meetings are open-set: any number of people, any of them
may not be enrolled; attendee lists and counts are hints only.

1. MATCHING (10.43) on what production sees: the stored diarization's clusters (the
   diarized labels, before people's moves and merges). A cluster's truth is the person
   holding most of its labelled speech. Each cluster is matched like
   `identify_speakers` (clean speech, whole + sub-segments, `decision.decide`, the
   organization's rules) against every enrolled person of the organization: correct
   name / WRONG name (to another enrolled person, or to a not-enrolled speaker) /
   "could be A or B" / unknown. Plus the speaker-count error of the stored diarization,
   clusters holding two people and people split across clusters.
2. SPEAKER COUNT (10.44): the clustering threshold swept on each labelled track, for the
   live path (agglomerating per-line embeddings, LIVE_CLUSTER_THRESHOLD) and the batch
   diarizer (sherpa-onnx, DIARIZATION_CLUSTER_THRESHOLD), with no count hint.
3. OPEN-SET SCORING (10.45): adaptive symmetric score normalization (AS-norm) against a
   cohort of public voices (LibriSpeech, CC BY 4.0, embeddings cached on the server) and
   the not-enrolled speakers of the OTHER labelled meetings (embedded in memory for this
   run only, never stored). Thresholds are calibrated on 20-second trials for a
   wrong-name rate (wrong names / names given) at or below VOICE_TARGET_WRONG_RATE, and
   the coverage that leaves is reported; the speaker-level result is then re-measured.
4. MODELS (10.46): open speaker-embedding models from sherpa-onnx's release (pinned by
   sha256), each with the same protocol: prints from 40 s of each enrolled person's
   labelled speech, trials from the rest (leave-one-meeting-out when a person is in
   several meetings); wrong-name rate, coverage, equal error rate, CPU speed (real-time
   factor), peak memory and load time measured in a child process.

Run: stage `voice_eval` (queued by the start-up action OPS_VOICE_EVAL or by
`python -m smriti_worker voice-eval`); results are logged as `VOICE EVAL <section>
{...}` and stored as an `eval_runs` row (suite voice_matching, numbers only).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import tarfile
import time
import urllib.request
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import Conversation, SpeakerName, TrackSource, Transcript
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.answer_key import MeetingKey, Truth, meeting_key
from smriti_backend.speaker_id.decision import Outcome, Reason, Rules, Speech, decide
from smriti_backend.speaker_id.matching import rules_for
from smriti_backend.speaker_id.models import SpeakerEdit, VoiceProfile
from smriti_backend.storage import Storage
from smriti_worker.asr import SAMPLE_RATE

logger = logging.getLogger(__name__)

STAGE = "voice_eval"
SUITE = "voice_matching"
TRIAL_SECONDS = 20.0
PRINT_SECONDS = 40.0
MIN_PERSON_SECONDS = 5.0  # a person or cluster counts with at least this much speech
MIXED_SHARE = 0.2  # a second person with this share of a cluster: two people in it
LINE_MIN_SECONDS = 1.5  # shorter lines are not embedded on their own (as live.py)

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
# Open speaker-embedding models (name -> sha256 of the release asset, licence).
CANDIDATES: dict[str, tuple[str, str]] = {
    "wespeaker_en_voxceleb_resnet34_LM": (
        "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b",
        "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)",
    ),
    "wespeaker_en_voxceleb_resnet152_LM": (
        "4ff3f07cad88fb4697ecf3358ab5634f7217e8398b24bd6da43bf48dd3567423",
        "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)",
    ),
    "wespeaker_en_voxceleb_resnet221_LM": (
        "e6a9d43b06333420cf01b36c98b0c9b07ed3b07ed401c2eb164c1dd5577b3803",
        "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)",
    ),
    "wespeaker_en_voxceleb_resnet293_LM": (
        "2aabeca5e19cc249b2cffe709953ca7302e7eb6477b9e2ce81ab919be7e9ddcd",
        "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)",
    ),
    "wespeaker_en_voxceleb_CAM++_LM": (
        "0be5daa2973ccf935ff75016ac908e78a2b8bba6b0d92a4d51474a6f4e767704",
        "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)",
    ),
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k": (
        "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5",
        "Apache-2.0 code; weights' licence not stated (ModelScope)",
    ),
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced": (
        "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
        "Apache-2.0 code; weights' licence not stated (ModelScope)",
    ),
    "3dspeaker_speech_eres2net_sv_en_voxceleb_16k": (
        "c4947caf150b8502fdd75bbe4089b971ab1ec42e90ee3ba547faca2cde44d9ee",
        "Apache-2.0 code; weights' licence not stated (ModelScope)",
    ),
    "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common": (
        "eda0bf86422a9725a3523d5a1d3d75dedf340664e0ba65cfc1c7b2a78b6cf0b5",
        "Apache-2.0 code; weights' licence not stated (ModelScope)",
    ),
    "3dspeaker_speech_eres2net_large_sv_zh-cn_3dspeaker_16k": (
        "5d2456a101e8d9e785027c8af5ece72ccdef0bd8c1946388cb4391a6b62b2a2a",
        "Apache-2.0 code; weights' licence not stated (ModelScope)",
    ),
}
# Public cohort voices (LibriSpeech, OpenSLR 12, CC BY 4.0): archive -> sha256.
LIBRISPEECH = "https://www.openslr.org/resources/12/"
COHORT_ARCHIVES = {
    "dev-clean.tar.gz": "76f87d090650617fca0cac8f88b9416e0ebf80350acb97b343a85fa903728ab3",
    "test-clean.tar.gz": "39fde525e59672dc6d1551919b1478f724438a95aa55f874b576be21967e6c23",
}
COHORT_SECONDS = 30.0  # speech per public speaker


# --- files ----------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, target: Path, sha256: str) -> Path:
    """Download once into the cache, checked by sha256 (a mismatch is deleted)."""
    if target.is_file() and _sha256(target) == sha256:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=120) as r, part.open("wb") as f:  # noqa: S310
                while block := r.read(1 << 20):
                    f.write(block)
            break
        except OSError:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
    if _sha256(part) != sha256:
        part.unlink(missing_ok=True)
        raise ValueError(f"checksum mismatch for {target.name}")
    part.rename(target)
    return target


def model_path(name: str, settings: Settings) -> Path:
    if name == settings.diarization_embedding_model.stem:
        return settings.diarization_embedding_model
    sha, _ = CANDIDATES[name]
    return fetch(f"{RELEASE}{name}.onnx", settings.voice_eval_dir / "models" / f"{name}.onnx", sha)


# --- embeddings -------------------------------------------------------------------------


class Embedder:
    """A sherpa-onnx speaker-embedding model; embeds int16 16 kHz audio in 10 s pieces
    averaged by length (as `voiceprint.VoiceprintExtractor`)."""

    def __init__(self, path: Path, threads: int) -> None:
        import sherpa_onnx

        self.name = path.stem
        self._engine = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(path), num_threads=threads, provider="cpu"
            )
        )
        self.seconds_in = 0.0
        self.seconds_spent = 0.0

    def embed(self, pcm: np.ndarray | None) -> np.ndarray | None:
        if pcm is None or len(pcm) < SAMPLE_RATE * 0.5:
            return None
        audio = pcm.astype("float32") / 32768.0
        step = 10 * SAMPLE_RATE
        pieces = [audio[i : i + step] for i in range(0, len(audio), step)]
        kept = [p for p in pieces if len(p) >= LINE_MIN_SECONDS * SAMPLE_RATE] or pieces[:1]
        started = time.perf_counter()
        vectors, weights = [], []
        for p in kept:
            stream = self._engine.create_stream()
            stream.accept_waveform(SAMPLE_RATE, p)
            stream.input_finished()
            vectors.append(np.asarray(self._engine.compute(stream), dtype=np.float64))
            weights.append(len(p))
        self.seconds_spent += time.perf_counter() - started
        self.seconds_in += len(audio) / SAMPLE_RATE
        v = np.average(np.stack(vectors), axis=0, weights=weights)
        return unit(v)


def unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1, n)


# --- the labelled data -------------------------------------------------------------------


@dataclass
class Line:
    id: uuid.UUID
    start_ms: int
    end_ms: int
    source: TrackSource | None
    cluster: str | None  # the diarized label (what matching first saw)
    person: str | None  # from the answer key
    clean: bool

    @property
    def seconds(self) -> float:
        return (self.end_ms - self.start_ms) / 1000


@dataclass
class Meeting:
    index: int
    conversation_id: uuid.UUID
    key: MeetingKey
    lines: list[Line]
    audio: dict[TrackSource, np.ndarray]
    provider: str | None
    rules: Rules
    excluded_users: set[uuid.UUID] = field(default_factory=set)

    def pcm(self, lines: Sequence[Line], max_seconds: float | None = None) -> np.ndarray | None:
        parts, total = [], 0
        limit = int(max_seconds * SAMPLE_RATE) if max_seconds else None
        for line in sorted(lines, key=lambda x: x.start_ms):
            track = self.audio.get(line.source) if line.source is not None else None
            if track is None:
                continue
            part = track[line.start_ms * SAMPLE_RATE // 1000 : line.end_ms * SAMPLE_RATE // 1000]
            if limit is not None:
                part = part[: max(0, limit - total)]
            if len(part):
                parts.append(part)
                total += len(part)
            if limit is not None and total >= limit:
                break
        return np.concatenate(parts) if parts else None


class _NoAudio:
    tracks: dict[TrackSource, str] = {}

    def pcm(self, _source: TrackSource) -> None:
        return None


def load_meeting(
    sessions: sessionmaker[Session],
    storage: Storage | None,
    settings: Settings,
    cid: uuid.UUID,
    index: int = 0,
    with_audio: bool = True,
) -> Meeting | None:
    """One meeting as `load_meetings` gives it; None when nobody in it is labelled."""
    from smriti_backend.conversations.models import TranscriptSegment
    from smriti_backend.speaker_id.matching import ORGANIZATION
    from smriti_worker.speakers import SpeakerAudio, clean_speech_by_label

    with sessions() as db:
        key = meeting_key(db, cid)
        if key is None or not any(
            e.truth in (Truth.ENROLLED, Truth.NOT_ENROLLED) for e in key.entries
        ):
            return None
        base = db.get(Transcript, key.base_id)
        segments = list(
            db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.transcript_id == key.base_id)
            )
        )
        # Clean speech judged per diarized cluster, as matching first saw it.
        diarized = {s.id: s.speaker_label for s in segments}
        # No storage (10.60, planning for the host): no audio is ever loaded; lines
        # without a stored level are not judged faint.
        audio = SpeakerAudio(db, storage, cid) if storage is not None else _NoAudio()
        speech = clean_speech_by_label(db, segments, diarized, audio, settings)  # type: ignore[arg-type]
        clean_ids = {line.id for sp in speech.values() for line in sp.clean}
        lines = [
            Line(
                s.id,
                s.start_ms,
                s.end_ms,
                s.source,
                s.speaker_label,
                key.person_of_line.get(s.id),
                s.id in clean_ids,
            )
            for s in segments
        ]
        tracks = (
            {src: audio.pcm(src) for src in audio.tracks}
            if with_audio and storage is not None
            else {}
        )
        del audio
        return Meeting(
            index=index,
            conversation_id=cid,
            key=key,
            lines=lines,
            audio={k: v for k, v in tracks.items() if v is not None},
            provider=base.provider if base else None,
            rules=rules_for(db, cid, ORGANIZATION, settings),
        )


def load_meetings(
    sessions: sessionmaker[Session],
    storage: Storage | None,
    settings: Settings,
    org: uuid.UUID,
    with_audio: bool = True,
) -> list[Meeting]:
    """Every meeting of the organization with any labelled speaker (enrolled or not
    enrolled), with its current lines, clean-speech flags and audio (with_audio=False:
    no audio kept, so a caller can load one meeting's audio at a time)."""
    out: list[Meeting] = []
    with sessions() as db:
        ids = list(
            db.scalars(
                select(Conversation.id)
                .where(
                    Conversation.organization_id == org,
                    Conversation.id.in_(
                        select(SpeakerEdit.conversation_id).union(
                            select(SpeakerName.conversation_id)
                        )
                    ),
                )
                .order_by(Conversation.created_at)
            )
        )
    for cid in ids:
        m = load_meeting(sessions, storage, settings, cid, len(out), with_audio)
        if m is not None:
            out.append(m)
    return out


def enrolled_prints(
    sessions: sessionmaker[Session], settings: Settings, org: uuid.UUID, model: str
) -> dict[uuid.UUID, np.ndarray]:
    """The real voiceprints (current model) of the organization's enrolled people."""
    from smriti_backend.auth.models import User
    from smriti_backend.speaker_id.matching import print_column

    if not crypto.enabled(settings):
        return {}
    with sessions() as db:
        rows = db.execute(
            select(VoiceProfile.user_id, print_column(settings))
            .join(User, User.id == VoiceProfile.user_id)
            .where(
                User.organization_id == org,
                User.is_active.is_(True),
                VoiceProfile.model == model,
            )
        ).all()
    return {u: unit(np.asarray(crypto.decrypt_vector(b, u, settings))) for u, b in rows}


# --- clusters and trials ---------------------------------------------------------------------


@dataclass
class Cluster:
    meeting: int
    label: str
    truth: str | None  # "u:<id>" / "n:<label>" (the majority person) or None
    purity: float
    speech: Speech
    whole: np.ndarray | None = None
    pieces: list[tuple[float, np.ndarray]] = field(default_factory=list)

    @property
    def enrolled_truth(self) -> uuid.UUID | None:
        return uuid.UUID(self.truth[2:]) if self.truth and self.truth.startswith("u:") else None


def person_shares(lines: Iterable[Line]) -> Counter[str]:
    shares: Counter[str] = Counter()
    for line in lines:
        if line.person:
            shares[line.person] += line.seconds
    return shares


def clusters_of(m: Meeting) -> list[Cluster]:
    by: dict[str, list[Line]] = defaultdict(list)
    for line in m.lines:
        if line.cluster and line.cluster != "Me":
            by[line.cluster].append(line)
    out = []
    for label, lines in sorted(by.items()):
        shares = person_shares(lines)
        keyed = sum(shares.values())
        if keyed < MIN_PERSON_SECONDS:
            continue
        truth, held = shares.most_common(1)[0]
        speech = Speech(clean=[x for x in lines if x.clean])
        speech.total_seconds = sum(x.seconds for x in lines)
        out.append(Cluster(m.index, label, truth, round(held / keyed, 3), speech))
    return out


def embed_clusters(m: Meeting, clusters: list[Cluster], e: Embedder, settings: Settings) -> None:
    for c in clusters:
        clean = c.speech.clean
        c.whole = e.embed(m.pcm(clean, settings.speaker_match_max_seconds))
        joined = m.pcm(clean)
        c.pieces = []
        if joined is None:
            continue
        size = int(settings.speaker_match_piece_seconds * SAMPLE_RATE)
        cuts = [joined[i : i + size] for i in range(0, len(joined), size)]
        cuts = [x for x in cuts if len(x) >= size // 2]
        if len(cuts) > settings.speaker_match_max_pieces:
            step = len(cuts) / settings.speaker_match_max_pieces
            cuts = [cuts[int(i * step)] for i in range(settings.speaker_match_max_pieces)]
        for cut in cuts:
            v = e.embed(cut)
            if v is not None:
                c.pieces.append((len(cut) / SAMPLE_RATE, v))


@dataclass
class Trial:
    meeting: int
    person: str
    vector: np.ndarray


def person_lines(m: Meeting) -> dict[str, list[Line]]:
    by: dict[str, list[Line]] = defaultdict(list)
    for line in m.lines:
        if line.person and line.clean:
            by[line.person].append(line)
    return by


def windows(m: Meeting, lines: Sequence[Line], seconds: float) -> list[np.ndarray]:
    joined = m.pcm(lines)
    if joined is None:
        return []
    size = int(seconds * SAMPLE_RATE)
    return [joined[i : i + size] for i in range(0, len(joined) - size // 2, size)]


# --- scoring -------------------------------------------------------------------------------


class Scorer:
    """Raw cosine, or AS-norm against a cohort (top-k adaptive, symmetric)."""

    def __init__(
        self, prints: dict[uuid.UUID, np.ndarray], cohort: np.ndarray | None, top_k: int
    ) -> None:
        self.users = list(prints)
        self.matrix = np.stack([prints[u] for u in self.users]) if prints else np.zeros((0, 1))
        self.cohort = cohort if cohort is not None and len(cohort) else None
        self.k = top_k
        if self.cohort is not None and self.users:
            self.enrol_stats = [self._stats(v) for v in self.matrix]

    def _stats(self, v: np.ndarray) -> tuple[float, float]:
        assert self.cohort is not None
        s = np.sort(self.cohort @ v)[::-1][: self.k]
        return float(s.mean()), float(s.std() or 1e-6)

    def scores(self, v: np.ndarray | None, allowed: Callable[[uuid.UUID], bool]) -> dict:
        if v is None or not self.users:
            return {}
        raw = self.matrix @ v
        if self.cohort is None:
            return {u: float(s) for u, s in zip(self.users, raw, strict=True) if allowed(u)}
        mt, st = self._stats(v)
        out = {}
        for u, s, (me, se) in zip(self.users, raw, self.enrol_stats, strict=True):
            if allowed(u):
                out[u] = 0.5 * ((float(s) - me) / se + (float(s) - mt) / st)
        return out


@dataclass(frozen=True)
class Setting:
    threshold: float
    margin: float
    piece_min: float
    consistency: float
    min_speech: float


def judge(cluster: Cluster, scorer: Scorer, s: Setting, rules: Rules | None = None) -> str:
    """One cluster's outcome: correct / wrong / wrong_not_enrolled / ambiguous / unknown."""
    allowed = lambda u: True  # noqa: E731 - every enrolled person (open set)
    whole = scorer.scores(cluster.whole, allowed)
    pieces = [(sec, scorer.scores(v, allowed)) for sec, v in cluster.pieces]
    r = Rules(
        threshold=s.threshold,
        margin=s.margin,
        min_speech=s.min_speech,
        piece_min_score=s.piece_min,
        consistency=s.consistency,
        threshold_for=rules.threshold_for if rules else {},
        margin_for=rules.margin_for if rules else {},
    )
    d = decide(whole, pieces, cluster.speech, r)
    if d.outcome == Outcome.SUGGESTED:
        truth = cluster.enrolled_truth
        if truth is None:
            return "wrong_not_enrolled"
        return "correct" if d.best_user == truth else "wrong"
    return "ambiguous" if d.reason == Reason.AMBIGUOUS else "unknown"


def tally(outcomes: Sequence[str], clusters: Sequence[Cluster]) -> dict[str, Any]:
    c = Counter(outcomes)
    named = c["correct"] + c["wrong"] + c["wrong_not_enrolled"]
    wrong = c["wrong"] + c["wrong_not_enrolled"]
    enrolled = sum(1 for x in clusters if x.enrolled_truth is not None)
    return {
        "speakers": len(outcomes),
        "enrolled_speakers": enrolled,
        "not_enrolled_speakers": len(outcomes) - enrolled,
        "correct": c["correct"],
        "wrong_names": wrong,
        "wrong_to_enrolled": c["wrong"],
        "wrong_to_not_enrolled": c["wrong_not_enrolled"],
        "could_be_a_or_b": c["ambiguous"],
        "unknown": c["unknown"],
        "wrong_name_rate": round(wrong / named, 4) if named else None,
        "wrong_per_speaker": round(wrong / len(outcomes), 4) if outcomes else None,
        "coverage": round(c["correct"] / enrolled, 4) if enrolled else None,
        # 95% upper bound on the wrong-name rate when none were wrong (rule of three).
        "wrong_rate_upper_95": round(min(1.0, 3 / named), 4) if named and not wrong else None,
    }


Scored = list[tuple[str, dict[uuid.UUID, float]]]


def score_trials(trials: Sequence[Trial], scorer: Scorer) -> Scored:
    """Each trial's scores against every enrolled person, computed once."""
    return [(t.person, scorer.scores(t.vector, lambda u: True)) for t in trials]


def trial_rates(scored: Scored, threshold: float, margin: float) -> tuple[int, int, int, int]:
    """(named, wrong, correct, enrolled trials): a trial is named when its best score
    clears the threshold and leads the second by the margin."""
    named = wrong = correct = enrolled = 0
    for person, sc in scored:
        truth = uuid.UUID(person[2:]) if person.startswith("u:") else None
        enrolled += truth is not None
        if not sc:
            continue
        ranked = sorted(sc.items(), key=lambda kv: -kv[1])
        best, top = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -math.inf
        if top >= threshold and top - second >= margin:
            named += 1
            if best == truth:
                correct += 1
            else:
                wrong += 1
    return named, wrong, correct, enrolled


def calibrate(
    scored: Scored, thresholds: Sequence[float], margins: Sequence[float], target: float
) -> dict[str, Any] | None:
    """The (threshold, margin) with the highest trial coverage whose wrong-name rate is
    at or below `target` (ties: the stricter threshold)."""
    best: dict[str, Any] | None = None
    for m in margins:
        for th in thresholds:
            named, wrong, correct, enrolled = trial_rates(scored, th, m)
            if not named or wrong / named > target:
                continue
            cov = correct / enrolled if enrolled else 0.0
            if (
                best is None
                or cov > best["coverage"]
                or (cov == best["coverage"] and th > best["threshold"])
            ):
                best = {
                    "threshold": round(th, 3),
                    "margin": round(m, 3),
                    "trials": len(scored),
                    "named": named,
                    "wrong": wrong,
                    "wrong_name_rate": round(wrong / named, 4),
                    "coverage": round(cov, 4),
                }
    return best


def equal_error_rate(scored: Scored) -> float | None:
    """Verification EER over (trial, enrolled person) pairs: target = the same person."""
    target, other = [], []
    for person, sc in scored:
        for u, s in sc.items():
            (target if person == f"u:{u}" else other).append(s)
    if not target or not other:
        return None
    tg, ot = np.sort(np.asarray(target)), np.sort(np.asarray(other))
    best = 1.0
    for th in np.unique(np.concatenate([tg, ot])):
        frr = np.searchsorted(tg, th) / len(tg)
        far = 1 - np.searchsorted(ot, th) / len(ot)
        best = min(best, max(frr, far))
    return round(float(best), 4)


# --- the cohort ------------------------------------------------------------------------------


def public_cohort(settings: Settings, e: Embedder) -> np.ndarray:
    """One embedding per LibriSpeech speaker (dev-clean + test-clean: 80 public voices),
    cached per model. Public data only: these are not anyone at the organization."""
    cache = settings.voice_eval_dir / "cohort" / f"librispeech-{e.name}.npy"
    if cache.is_file():
        return np.load(cache)
    from faster_whisper.audio import decode_audio

    vectors = []
    for archive, sha in COHORT_ARCHIVES.items():
        try:
            path = fetch(LIBRISPEECH + archive, settings.voice_eval_dir / "cohort" / archive, sha)
        except (OSError, ValueError) as exc:
            logger.warning("public cohort: %s skipped (%s)", archive, type(exc).__name__)
            continue
        by_speaker: dict[str, list[tarfile.TarInfo]] = defaultdict(list)
        with tarfile.open(path) as tar:
            members = [m for m in tar.getmembers() if m.name.endswith(".flac")]
            for m in members:
                by_speaker[m.name.split("/")[-3]].append(m)
            for speaker in sorted(by_speaker):
                audio, total = [], 0.0
                for m in sorted(by_speaker[speaker], key=lambda x: x.name):
                    f = tar.extractfile(m)
                    if f is None:
                        continue
                    samples = decode_audio(f, sampling_rate=SAMPLE_RATE)
                    audio.append((samples * 32767).astype(np.int16))
                    total += len(samples) / SAMPLE_RATE
                    if total >= COHORT_SECONDS:
                        break
                v = e.embed(np.concatenate(audio)) if audio else None
                if v is not None:
                    vectors.append(v)
    if not vectors:
        return np.zeros((0, 1))
    out = np.stack(vectors)
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.save(cache, out)
    return out


# --- speaker count (10.44) ---------------------------------------------------------------------


def cluster_stats(assign: Sequence[tuple[str | None, str, float]]) -> dict[str, int]:
    """From (person, cluster, seconds) pieces: estimated count, people, clusters holding
    two people, people split across clusters."""
    per_cluster: dict[str, Counter[str]] = defaultdict(Counter)
    totals: Counter[str] = Counter()
    for person, cluster, seconds in assign:
        totals[cluster] += seconds
        if person:
            per_cluster[cluster][person] += seconds
    per_person: dict[str, Counter[str]] = defaultdict(Counter)
    for cluster, shares in per_cluster.items():
        for person, sec in shares.items():
            per_person[person][cluster] += sec
    clusters = sum(1 for sec in totals.values() if sec >= MIN_PERSON_SECONDS)
    people = sum(1 for p in per_person.values() if sum(p.values()) >= MIN_PERSON_SECONDS)
    mixed = 0
    for shares in per_cluster.values():
        keyed = sum(shares.values())
        ranked = shares.most_common(2)
        if (
            len(ranked) == 2
            and ranked[1][1] >= MIN_PERSON_SECONDS
            and ranked[1][1] / keyed >= (MIXED_SHARE)
        ):
            mixed += 1
    split = 0
    for shares in per_person.values():
        held = sum(shares.values())
        ranked = shares.most_common(2)
        if (
            len(ranked) == 2
            and ranked[1][1] >= MIN_PERSON_SECONDS
            and ranked[1][1] / held >= (MIXED_SHARE)
        ):
            split += 1
    return {"clusters": clusters, "people": people, "mixed_clusters": mixed, "split_people": split}


def _overlap_person(lines: Sequence[Line], start_ms: int, end_ms: int) -> str | None:
    best, held = None, 0
    for line in lines:
        o = min(end_ms, line.end_ms) - max(start_ms, line.start_ms)
        if o > held and line.person:
            best, held = line.person, o
    return best


def summarize_counts(rows: Sequence[dict[str, int]]) -> dict[str, Any]:
    if not rows:
        return {"tracks": 0}
    errors = [r["clusters"] - r["people"] for r in rows]
    rel = [abs(r["clusters"] - r["people"]) / r["people"] for r in rows if r["people"]]
    return {
        "tracks": len(rows),
        "people": [r["people"] for r in rows],
        "clusters": [r["clusters"] for r in rows],
        "count_error": errors,
        "mean_abs_relative_error": round(sum(rel) / len(rel), 3) if rel else None,
        "mixed_clusters": sum(r["mixed_clusters"] for r in rows),
        "split_people": sum(r["split_people"] for r in rows),
    }


def best_count(sweep: dict[str, Any]) -> str | None:
    """Lowest mean relative count error; ties: fewer clusters holding two people."""
    ok = [(k, v) for k, v in sweep.items() if v.get("mean_abs_relative_error") is not None]
    if not ok:
        return None
    return min(ok, key=lambda kv: (kv[1]["mean_abs_relative_error"], kv[1]["mixed_clusters"]))[0]


# --- the whole eval: planned here, embedded on the R730 host, scored here (10.60) -------------


def _log(section: str, data: dict[str, Any]) -> None:
    logger.info("VOICE EVAL %s %s", section, json.dumps(data, sort_keys=True, default=str,
                                                     separators=(",", ":")))  # fmt: skip


LIVE_GRID = [round(x, 2) for x in np.arange(0.2, 0.85, 0.05)]
BATCH_GRID = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]


def _spans(lines: Sequence[Line], index: dict[TrackSource, int]) -> list[list[int]]:
    return [
        [index[x.source], x.start_ms, x.end_ms]
        for x in sorted(lines, key=lambda x: x.start_ms)
        if x.source in index
    ]


def plan(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    *,
    models: bool = True,
    batch: bool = True,
    queue: Any = None,  # noqa: ANN401 - JobQueue
) -> dict[str, Any]:
    """Every clip the host must embed (times only; no audio or model here), queued as
    a `voice_embed` job for the R730 runner."""
    from smriti_backend.jobs import get_job_queue
    from smriti_backend.orgs.models import Organization
    from smriti_backend.voice_host import service
    from smriti_worker.voice_clips import pieces as cut_pieces
    from smriti_worker.voice_clips import take
    from smriti_worker.voice_clips import windows as cut_windows
    from smriti_worker.voice_diag import track_index

    if not service.enabled(settings):
        return {"status": "VOICE_EMBED_KEY not set"}
    with sessions() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
    meetings = load_meetings(sessions, None, settings, org, with_audio=False)
    keys = [m.key.counts() for m in meetings]
    answer_key = {
        "meetings": len(meetings),
        "fully_labelled": sum(1 for k in keys if k["labelled"]),
        "per_meeting": keys,
        "providers": dict(Counter(m.provider or "none" for m in meetings)),
    }
    _log("ANSWER KEY", answer_key)
    if not meetings:
        return {"status": "no labelled meetings"}
    tracks: list[dict[str, Any]] = []
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    private: dict[str, Any] = {"answer_key": answer_key, "clusters": {}, "trials": {},
                               "lines": {}, "proto_prints": {}, "proto_trials": {},
                               "sweeps": {}, "stored_counts": []}  # fmt: skip
    trial_ms = int(TRIAL_SECONDS * 1000)
    piece_ms = int(settings.speaker_match_piece_seconds * 1000)
    first: dict[str, tuple[int, list[Line]]] = {}
    for m in meetings:
        with sessions() as db:
            index = track_index(db, tracks, m.index, m.conversation_id)
        # 1. matching on the stored clusters: the whole clean speech and sub-segments.
        for c in clusters_of(m):
            key = f"c{len(private['clusters'])}"
            clean = _spans(c.speech.clean, index)
            groups["clusters"].append(
                {"k": key, "s": take(clean, int(settings.speaker_match_max_seconds * 1000))}
            )
            cuts = cut_pieces(clean, piece_ms, settings.speaker_match_max_pieces)
            for j, cut in enumerate(cuts):
                groups["clusters"].append({"k": f"{key}/{j}", "s": cut})
            private["clusters"][key] = {
                "meeting": m.index, "label": c.label, "truth": c.truth, "purity": c.purity,
                "total_seconds": c.speech.total_seconds,
                "clean": [[x.start_ms, x.end_ms] for x in c.speech.clean],
                "pieces": [sum(e - s for _t, s, e in cut) / 1000 for cut in cuts],
            }  # fmt: skip
        if m.key.labelled:
            private["stored_counts"].append(
                cluster_stats([(x.person, x.cluster or "", x.seconds) for x in m.lines
                               if x.cluster and x.cluster != "Me"])
            )  # fmt: skip
        # 3. open-set trials from person-pure clean speech.
        for person, lines in person_lines(m).items():
            for w in cut_windows(_spans(lines, index), trial_ms, trial_ms // 2):
                key = f"w{len(private['trials'])}"
                groups["trials"].append({"k": key, "s": w})
                private["trials"][key] = [m.index, person]
            if person.startswith("u:") and person not in first:
                first[person] = (m.index, lines)
        # 2. speaker count: one embedding per line (live path); the batch diarizer on
        # the host per track.
        if m.key.labelled:
            for source, ti in index.items():
                lines = [x for x in m.lines if x.source == source and x.cluster != "Me"]
                for x in lines:
                    if x.seconds >= LINE_MIN_SECONDS:
                        key = f"l{len(private['lines'])}"
                        groups["lines"].append({"k": key, "s": [[ti, x.start_ms, x.end_ms]]})
                        private["lines"][key] = [ti, x.person, x.seconds]
                if batch and lines:
                    private["sweeps"][str(ti)] = [[x.start_ms, x.end_ms, x.person]
                                                  for x in lines]  # fmt: skip
    # 4. models: prints from PRINT_SECONDS of each enrolled person's labelled speech
    # (the first meeting they are in), trials from the rest.
    held: dict[str, tuple[int, set[uuid.UUID]]] = {}
    for person, (mi, lines) in first.items():
        taken, total = [], 0.0
        for line in lines:
            if total >= PRINT_SECONDS:
                break
            taken.append(line)
            total += line.seconds
        index = {TrackSource(t["source"]): i for i, t in enumerate(tracks) if t["meeting"] == mi}
        key = f"p{len(private['proto_prints'])}"
        groups["proto"].append({"k": key, "s": _spans(taken, index)})
        private["proto_prints"][key] = person
        held[person] = (mi, {x.id for x in taken})
    for m in meetings:
        index = {TrackSource(t["source"]): i for i, t in enumerate(tracks)
                 if t["meeting"] == m.index}  # fmt: skip
        for person, lines in person_lines(m).items():
            mi, used = held.get(person, (-1, set()))
            rest = [x for x in lines if not (m.index == mi and x.id in used)]
            for w in cut_windows(_spans(rest, index), trial_ms, trial_ms // 2):
                key = f"q{len(private['proto_trials'])}"
                groups["proto"].append({"k": key, "s": w})
                private["proto_trials"][key] = [m.index, person]
    current = settings.diarization_embedding_model.stem
    host_models = [{"name": current, "pres": ["none"],
                    "groups": ["clusters", "trials", "lines", "proto"]}]  # fmt: skip
    if models:
        host_models += [{"name": n, "pres": ["none"], "groups": ["proto"]}
                        for n in CANDIDATES if n != current]  # fmt: skip
    host = {
        "tracks": [{"id": t["id"], "sha256": t["sha256"]} for t in tracks],
        "models": host_models,
        "groups": dict(groups),
        "cohort": True,
        "sweeps": [{"track": int(t), "thresholds": BATCH_GRID} for t in private["sweeps"]],
    }
    private |= {"track_keys": {t["id"]: t["key"] for t in tracks},
                "run_at": datetime.now(UTC).isoformat()}  # fmt: skip
    with sessions.begin() as db:
        job_id = service.enqueue(
            db, purpose=STAGE, organization_id=org,
            conversation_ids=[m.conversation_id for m in meetings], host=host,
            private=private, queue=queue or get_job_queue(),
        )  # fmt: skip
    _log("QUEUED", {"tracks": len(tracks), "models": len(host_models),
                    **{g: len(v) for g, v in groups.items()}})  # fmt: skip
    return {"status": "queued for the R730 host", "job_id": str(job_id)}


def _cluster(key: str, row: dict[str, Any], parts: Any, model: str) -> Cluster:  # noqa: ANN401
    speech = Speech(clean=[Line(uuid.uuid4(), s, e, None, None, None, True)
                           for s, e in row["clean"]])  # fmt: skip
    speech.total_seconds = row["total_seconds"]
    c = Cluster(row["meeting"], row["label"], row["truth"], row["purity"], speech)
    c.whole = parts.get(model, "none", key)
    c.pieces = [
        (sec, v)
        for j, sec in enumerate(row["pieces"])
        if (v := parts.get(model, "none", f"{key}/{j}")) is not None
    ]
    return c


def protocol(parts: Any, model: str, private: dict[str, Any], settings: Settings  # noqa: ANN401
             ) -> dict[str, Any]:  # fmt: skip
    prints = {
        uuid.UUID(person[2:]): v
        for key, person in private["proto_prints"].items()
        if (v := parts.get(model, "none", key)) is not None
    }
    trials = [
        Trial(int(mi), person, v)
        for key, (mi, person) in private["proto_trials"].items()
        if (v := parts.get(model, "none", key)) is not None
    ]
    scored = score_trials(trials, Scorer(prints, None, 0))
    grid = [round(x, 2) for x in np.arange(0.2, 0.95, 0.01)]
    return {
        "enrolled_people": len(prints),
        "trials": len(trials),
        "impostor_trials": sum(1 for t in trials if t.person.startswith("n:")),
        "eer": equal_error_rate(scored),
        "at_target": calibrate(
            scored, grid, [0.0, 0.05, 0.1, 0.15], settings.voice_target_wrong_rate
        ),  # fmt: skip
    }


def score(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    payload: dict[str, Any],
    parts: Any,  # noqa: ANN401 - voice_clips.Parts
) -> dict[str, Any]:
    """The host's embeddings (in memory only) turned into the eval's numbers."""
    from smriti_backend.orgs.models import Organization
    from smriti_backend.speaker_id.matching import ORGANIZATION
    from smriti_worker.live import _agglomerate

    private = payload["private"]
    result: dict[str, Any] = {"run_at": private.get("run_at"),
                              "answer_key": private["answer_key"]}  # fmt: skip
    current = settings.diarization_embedding_model.stem
    with sessions() as db:
        org = db.scalars(select(Organization.id).where(Organization.is_operator.is_(True))).one()
    prints = enrolled_prints(sessions, settings, org, f"sherpa-onnx:{current}")
    _keep_cohort(settings, current, parts.cohort.get(current))

    # 1. matching as production does it, on the stored diarization's clusters.
    clusters = [_cluster(k, row, parts, current) for k, row in private["clusters"].items()]
    rules: dict[int, Rules] = {}
    meeting_ids = payload.get("conversation_ids") or []
    with sessions() as db:
        for i, cid in enumerate(meeting_ids):
            rules[i] = rules_for(db, uuid.UUID(cid), ORGANIZATION, settings)
    raw = Scorer(prints, None, 0)
    threshold = next(iter(rules.values())).threshold if rules else settings.speaker_match_threshold
    prod = Setting(threshold=threshold, margin=settings.speaker_match_margin,
                   piece_min=settings.speaker_match_piece_min_score,
                   consistency=settings.speaker_match_consistency,
                   min_speech=settings.speaker_match_min_speech)  # fmt: skip
    baseline = [judge(c, raw, prod, rules.get(c.meeting)) for c in clusters]
    result["matching_now"] = {
        **tally(baseline, clusters),
        "enrolled_prints": len(prints),
        "threshold": prod.threshold,
        "margin": prod.margin,
        "cluster_purity_median": float(np.median([c.purity for c in clusters]))
        if clusters
        else None,
    }
    result["stored_diarization"] = summarize_counts(private["stored_counts"])
    _log(
        "MATCHING NOW",
        {**result["matching_now"], "stored_diarization": result["stored_diarization"]},
    )

    # 3. open-set scoring: raw, and AS-norm against the PUBLIC cohort only (10.60:
    # guests' voices are never compared across meetings).
    trials = [
        Trial(int(mi), person, v)
        for key, (mi, person) in private["trials"].items()
        if (v := parts.get(current, "none", key)) is not None
    ]
    public = parts.cohort.get(current)
    target = settings.voice_target_wrong_rate
    raw_grid = [round(x, 2) for x in np.arange(0.3, 0.95, 0.01)]
    norm_grid = [round(x, 2) for x in np.arange(0.0, 8.0, 0.1)]
    variants: dict[str, Any] = {}
    raw_scored = score_trials(trials, raw)
    cal_raw = calibrate(raw_scored, raw_grid, [0.05, 0.1, 0.15, 0.2], target)
    variants["raw"] = {"trials": cal_raw, "eer": equal_error_rate(raw_scored)}
    if cal_raw:
        s = Setting(cal_raw["threshold"], cal_raw["margin"], cal_raw["threshold"] - 0.1,
                    prod.consistency, prod.min_speech)  # fmt: skip
        variants["raw"]["speakers"] = tally(
            [judge(c, raw, s, rules.get(c.meeting)) for c in clusters], clusters
        )
    for k in (10, 50):
        outcomes, cal_rows, per_meeting_cal = [], [], {}
        if public is not None and len(public) and public.shape[1] > 1:
            scorer = Scorer(prints, public, min(k, len(public)))
            for mi in sorted({c.meeting for c in clusters}):
                # Calibrated on the other meetings' trials (all of them with one meeting).
                others = [t for t in trials if t.meeting != mi] or trials
                cal = calibrate(score_trials(others, scorer), norm_grid, [0.0, 0.25, 0.5, 1.0],
                                target)  # fmt: skip
                per_meeting_cal[mi] = cal
                if cal:
                    cal_rows.append(cal)
                    s = Setting(cal["threshold"], cal["margin"], cal["threshold"] - 1.0,
                                prod.consistency, prod.min_speech)  # fmt: skip
                    outcomes += [judge(c, scorer, s, None) for c in clusters if c.meeting == mi]
        variants[f"asnorm_top{k}"] = {
            "calibrations": cal_rows,
            "speakers": tally(outcomes, [c for c in clusters if per_meeting_cal.get(c.meeting)]),
            "cohort_public": 0 if public is None else int(len(public)),
        }
    result["open_set"] = {"target_wrong_rate": target, "trials": len(trials),
                          "variants": variants, "cohort": "public only",
                          "in_sample": len(meeting_ids) == 1}  # fmt: skip
    _log("OPEN SET", result["open_set"])

    # 2. speaker count without a hint.
    per_track: dict[str, list[tuple[str | None, float, np.ndarray]]] = defaultdict(list)
    for key, (ti, person, seconds) in private["lines"].items():
        v = parts.get(current, "none", key)
        if v is not None:
            per_track[str(ti)].append((person, float(seconds), v))
    live: dict[str, Any] = {}
    for th in LIVE_GRID:
        rows = []
        for kept in per_track.values():
            if len(kept) < 2:
                continue
            labels = _agglomerate([list(v) for _p, _s, v in kept], [s for _p, s, _v in kept],
                                  th, None)  # fmt: skip
            rows.append(cluster_stats([(p, str(lb), s) for (p, s, _v), lb
                                       in zip(kept, labels, strict=True)]))  # fmt: skip
        live[f"{th:.2f}"] = summarize_counts(rows)
    result["count_live"] = live
    result["count_live_best"] = best_count(live)
    _log("COUNT LIVE", {"best": result["count_live_best"], "now": settings.live_cluster_threshold,
                        "sweep": live})  # fmt: skip
    sweep = parts.features.get(("sweep", "none"), {})
    if private["sweeps"]:
        batch: dict[str, Any] = {}
        for th in BATCH_GRID:
            rows = []
            for ti, lines in private["sweeps"].items():
                turns = sweep.get(f"{ti}@{th:.2f}")
                if turns is None:
                    continue
                ls = [Line(uuid.uuid4(), s, e, None, None, p, True) for s, e, p in lines]
                rows.append(cluster_stats([(_overlap_person(ls, s, e), str(spk), (e - s) / 1000)
                                           for s, e, spk in turns]))  # fmt: skip
            batch[f"{th:.2f}"] = summarize_counts(rows)
        result["count_batch"] = batch
        result["count_batch_best"] = best_count(batch)
        _log("COUNT BATCH", {"best": result["count_batch_best"],
                             "now": settings.diarization_cluster_threshold,
                             "sweep": batch})  # fmt: skip

    # 4. models: the same protocol for each, with the host's speed and peak memory.
    result["models"] = []
    for name in parts.models():
        if name == "sweep":
            continue
        row = {"model": name, "where": "r730",
               "licence": CANDIDATES.get(name, ("", "see licenses/models.toml"))[1]}  # fmt: skip
        metrics = parts.metrics.get(name) or {}
        row |= {k: v for k, v in metrics.items() if isinstance(v, int | float)}
        row["peak_memory_mb"] = metrics.get("peak_mb")
        row |= protocol(parts, name, private, settings)
        result["models"].append(row)
        _log("MODEL", row)
    store(sessions, result)
    return result


def _keep_cohort(settings: Settings, stem: str, cohort: np.ndarray | None) -> None:
    """The production model's public cohort (LibriSpeech voices: no one at the
    organization) cached for live matching's score normalization (`score_norm`)."""
    if cohort is None or not len(cohort) or cohort.shape[1] < 2:
        return
    path = settings.voice_eval_dir / "cohort" / f"librispeech-{stem}.npy"
    try:
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            np.save(path, cohort)
    except OSError:
        logger.warning("voice eval: the public cohort could not be cached")


def _flat(prefix: str, data: object, out: dict[str, float]) -> None:
    if isinstance(data, bool | int | float):
        out[prefix] = float(data)
    elif isinstance(data, dict):
        for k, v in data.items():
            _flat(f"{prefix}.{k}" if prefix else str(k), v, out)


def store(sessions: sessionmaker[Session], result: dict[str, Any]) -> None:
    from smriti_backend.metrics.evals import import_result

    totals: dict[str, float] = {}
    for section in ("matching_now", "stored_diarization", "open_set"):
        _flat(section, result.get(section), totals)
    data = {
        "suite": SUITE,
        "run_at": result["run_at"],
        "model": "voice matching (open set)",
        "sample_count": result["answer_key"]["meetings"],
        "totals": totals,
        "samples": [],
    }
    try:
        with sessions.begin() as db:
            import_result(db, data, source_file=None)
    except Exception:  # noqa: BLE001 - the log lines hold every number anyway
        logger.exception("voice eval: storing the eval run failed")


def handle(payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage,
           settings: Settings) -> None:  # fmt: skip
    """The `voice_eval` stage (app worker, light): plan and queue the host's work."""
    plan(sessions, storage, settings, models=bool(payload.get("models", True)),
         batch=bool(payload.get("batch", True)))  # fmt: skip
